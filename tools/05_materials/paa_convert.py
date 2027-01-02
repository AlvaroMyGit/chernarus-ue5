"""Convert referenced PAA files to validated PNGs with a resumable cache."""

from __future__ import annotations

import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal, Optional, Sequence

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from material_common import (
    canonical_path,
    command_prefix,
    safe_output_path,
    sha256_file,
    source_png_path,
)

TOOL_VERSION = "1.0.0"
OutputMap = Literal["bc", "n", "orm", "other"]
_OUTPUT_PRIORITY = {"bc": 0, "n": 1, "orm": 2, "other": 3}


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StatusCounts(ContractModel):
    ok: int = Field(ge=0)
    failed: int = Field(ge=0)
    missing: int = Field(ge=0)


class TextureEntry(ContractModel):
    source: str
    status: Literal["ok", "failed", "missing"]
    message: Optional[str]
    png: Optional[str]
    source_size: Optional[int] = Field(default=None, ge=0)
    source_sha256: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    tool_version: str = Field(min_length=1)
    output_map: OutputMap
    output_maps: list[OutputMap]

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        return canonical_path(value, suffix=".paa")

    @field_validator("png")
    @classmethod
    def _png(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = canonical_path(value)
        if not normalized.startswith("source_png/") or not normalized.endswith(".png"):
            raise ValueError("texture PNG must be a safe source_png path")
        return normalized

    @field_validator("output_maps")
    @classmethod
    def _output_maps(cls, values: list[OutputMap]) -> list[OutputMap]:
        if not values:
            raise ValueError("output_maps cannot be empty")
        return sorted(set(values), key=lambda value: _OUTPUT_PRIORITY[value])

    @model_validator(mode="after")
    def _status_consistency(self):
        if self.output_map not in self.output_maps:
            raise ValueError("output_map must occur in output_maps")
        if self.status == "ok":
            if self.message is not None or self.png is None:
                raise ValueError("ok texture entries need a PNG and no message")
            if self.source_size is None or self.source_sha256 is None:
                raise ValueError("ok texture entries need source fingerprints")
            if self.png != source_png_path(self.source):
                raise ValueError("texture PNG path does not match its source")
        else:
            if not self.message or self.png is not None:
                raise ValueError("failed/missing textures need a message and no PNG")
        if self.status == "missing" and (
            self.source_size is not None or self.source_sha256 is not None
        ):
            raise ValueError("missing textures cannot have source fingerprints")
        return self


class TexturesManifest(ContractModel):
    schema_version: Literal[1] = 1
    counts: StatusCounts
    textures: list[TextureEntry]

    @model_validator(mode="after")
    def _counts_and_identity(self):
        expected = StatusCounts(
            ok=sum(entry.status == "ok" for entry in self.textures),
            failed=sum(entry.status == "failed" for entry in self.textures),
            missing=sum(entry.status == "missing" for entry in self.textures),
        )
        if self.counts != expected:
            raise ValueError("texture status counts do not match its entries")
        sources = [entry.source for entry in self.textures]
        if len(sources) != len(set(sources)):
            raise ValueError("texture manifest contains duplicate sources")
        return self


def output_map_pair(values: Sequence[OutputMap]) -> tuple[OutputMap, list[OutputMap]]:
    """Return a stable primary map and the complete set of maps fed by a source."""

    normalized = sorted(set(values) or {"other"}, key=lambda value: _OUTPUT_PRIORITY[value])
    return normalized[0], normalized


def valid_png(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            if image.format != "PNG":
                return False
            image.verify()
        return True
    except Exception:
        return False


def _png_file(out_dir: Path, relative: Optional[str]) -> Optional[Path]:
    if relative is None:
        return None
    try:
        path = safe_output_path(out_dir, relative)
    except ValueError:
        return None
    if not path.is_file() or path.is_symlink() or not valid_png(path):
        return None
    return path


def _entry(
    job: dict,
    status: Literal["ok", "failed", "missing"],
    message: Optional[str],
    *,
    png: Optional[str] = None,
    source_size: Optional[int] = None,
    source_sha256: Optional[str] = None,
) -> TextureEntry:
    primary, maps = output_map_pair(job["output_maps"])
    return TextureEntry(
        source=job["game_path"],
        status=status,
        message=message,
        png=png,
        source_size=source_size,
        source_sha256=source_sha256,
        tool_version=TOOL_VERSION,
        output_map=primary,
        output_maps=maps,
    )


def _cache_hit(
    old: Optional[TextureEntry],
    job: dict,
    source_size: int,
    source_sha256: str,
    out_dir: Path,
    force: bool,
) -> bool:
    if force or old is None or old.status != "ok":
        return False
    return (
        old.source_size == source_size
        and old.source_sha256 == source_sha256
        and old.tool_version == TOOL_VERSION
        and old.png == source_png_path(job["game_path"])
        and _png_file(out_dir, old.png) is not None
    )


def _command(prefix: list[str], source: Path, destination: Path) -> list[str]:
    return [*prefix, str(source), str(destination)]


def _convert_one(job: dict, prefix: list[str], out_dir: Path) -> TextureEntry:
    source: Path = job["source"]
    relative = source_png_path(job["game_path"])
    destination = safe_output_path(out_dir, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".png", dir=str(destination.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    return_code = 0
    try:
        try:
            completed = subprocess.run(
                _command(prefix, source, temporary),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            return_code = completed.returncode
        except OSError as error:
            return _entry(
                job,
                "failed",
                f"could not start ImageToPAA: {type(error).__name__}",
                source_size=job["source_size"],
                source_sha256=job["source_sha256"],
            )
        if temporary.is_file() and valid_png(temporary):
            os.replace(temporary, destination)
            return _entry(
                job,
                "ok",
                None,
                png=relative,
                source_size=job["source_size"],
                source_sha256=job["source_sha256"],
            )
        if return_code:
            message = f"ImageToPAA exited with code {return_code}; invalid output"
        else:
            message = "ImageToPAA produced no valid PNG"
        return _entry(
            job,
            "failed",
            message,
            source_size=job["source_size"],
            source_sha256=job["source_sha256"],
        )
    finally:
        if temporary.exists():
            temporary.unlink()


def convert_textures(
    jobs: Sequence[dict],
    existing: dict[str, TextureEntry],
    out_dir: Path,
    imagetopaa_cmd: str,
    *,
    jobs_count: int = 4,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Convert selected sources in a bounded pool and return manifest rows."""

    if isinstance(jobs_count, bool) or not isinstance(jobs_count, int) or jobs_count <= 0:
        raise ValueError("jobs must be a positive integer")
    out_dir = Path(out_dir)
    prefix = command_prefix(imagetopaa_cmd, "ImageToPAA")
    entries: list[TextureEntry] = []
    pending: list[dict] = []
    cached = 0
    for original in jobs:
        job = dict(original)
        job["game_path"] = canonical_path(job["game_path"], suffix=".paa")
        primary, maps = output_map_pair(job.get("output_maps", ["other"]))
        job["output_map"] = primary
        job["output_maps"] = maps
        source = job.get("source")
        if source is None or not Path(source).is_file():
            entries.append(_entry(job, "failed", "source not found"))
            continue
        source = Path(source)
        try:
            source_size = source.stat().st_size
            source_sha256 = sha256_file(source)
        except OSError as error:
            entries.append(
                _entry(
                    job,
                    "failed",
                    f"source fingerprint failed: {type(error).__name__}",
                )
            )
            continue
        job["source"] = source
        job["source_size"] = source_size
        job["source_sha256"] = source_sha256
        old = existing.get(job["game_path"])
        if _cache_hit(old, job, source_size, source_sha256, out_dir, force):
            entries.append(
                old.model_copy(
                    update={"output_map": primary, "output_maps": maps}
                )
            )
            cached += 1
        else:
            pending.append(job)

    commands = [
        _command(prefix, job["source"], safe_output_path(out_dir, source_png_path(job["game_path"])))
        for job in pending
    ]
    if dry_run:
        return {
            "entries": entries,
            "to_convert": len(pending),
            "cached": cached,
            "commands": commands,
            "dry_run": True,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    if pending:
        with ThreadPoolExecutor(max_workers=jobs_count) as pool:
            converted = list(
                pool.map(lambda job: _convert_one(job, prefix, out_dir), pending)
            )
        entries.extend(converted)
    entries.sort(key=lambda entry: entry.source)
    return {
        "entries": entries,
        "to_convert": len(pending),
        "cached": cached,
        "commands": commands,
        "dry_run": False,
    }
