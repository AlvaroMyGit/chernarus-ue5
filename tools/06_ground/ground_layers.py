"""Decode ground-material layer pairs and convert their texture images."""

from __future__ import annotations

import json
import math
import os
import re
from types import SimpleNamespace
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from PIL import Image
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

_HERE = Path(__file__).resolve().parent
_MATERIALS_DIR = _HERE.parent / "05_materials"
if str(_MATERIALS_DIR) not in sys.path:
    sys.path.insert(0, str(_MATERIALS_DIR))

from material_common import (  # noqa: E402
    canonical_path,
    command_prefix,
    safe_output_path,
    sha256_file,
    validate_json_schema,
    write_json_atomic,
)
from rvmat_parse import ParsedRvmat, Stage, parse_rvmat  # noqa: E402

TOOL_VERSION = "1.0.0"
GROUND_LAYERS_FILENAME = "ground_layers.json"
CACHE_FILENAME = ".ground_layers_cache.json"
MARKER_FILENAME = ".ground_layers_pipeline.json"
WORK_DIRNAME = ".ground_layers_work"
LAYER_ID_PATTERN = r"^l(0[0-9]|1[0-4])$"


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Tiling(ContractModel):
    aside: list[FiniteFloat] = Field(min_length=3, max_length=3)
    up: list[FiniteFloat] = Field(min_length=3, max_length=3)
    pos: list[FiniteFloat] = Field(min_length=3, max_length=3)


class TextureInfo(ContractModel):
    source: str
    png: Optional[str] = None
    width: Optional[int] = Field(default=None, gt=0)
    height: Optional[int] = Field(default=None, gt=0)
    sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_size: Optional[int] = Field(default=None, ge=0)
    source_sha256: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        return canonical_path(value, suffix=".paa")

    @field_validator("png")
    @classmethod
    def _png(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = canonical_path(value, suffix=".png")
        if not normalized.startswith("textures/"):
            raise ValueError("layer texture PNG must be below textures/")
        return normalized


class LayerEntry(ContractModel):
    id: str = Field(pattern=LAYER_ID_PATTERN)
    surface: str = Field(min_length=1)
    colour: TextureInfo
    normal: TextureInfo
    tiling: Tiling
    material_count: int = Field(ge=0)


class ConflictVariant(ContractModel):
    colour: str
    normal: str
    tiling: Tiling
    materials: list[str]

    @field_validator("colour", "normal")
    @classmethod
    def _texture_path(cls, value: str) -> str:
        return canonical_path(value, suffix=".paa")


class Conflict(ContractModel):
    layer: str = Field(pattern=LAYER_ID_PATTERN)
    kind: Literal["texture_pair", "tiling"]
    variants: list[ConflictVariant]
    materials: list[str]


class MissingFile(ContractModel):
    path: str = Field(min_length=1)
    kind: Literal["rvmat", "texture", "png"]
    reason: str = Field(min_length=1)
    materials: list[str] = Field(default_factory=list)
    png: Optional[str] = None

    @field_validator("png")
    @classmethod
    def _png(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = canonical_path(value, suffix=".png")
        if not normalized.startswith("textures/"):
            raise ValueError("missing PNG must be below textures/")
        return normalized


class LayerCounts(ContractModel):
    materials: int = Field(ge=0)
    decoded: int = Field(ge=0)
    layers: int = Field(ge=0)
    textures: int = Field(ge=0)


class GroundLayers(ContractModel):
    schema_version: Literal[1] = 1
    tool_version: str = Field(min_length=1)
    status: Literal["ok", "failed"]
    counts: LayerCounts
    layers: list[LayerEntry]
    conflicts: list[Conflict]
    missing_files: list[MissingFile]

    @model_validator(mode="after")
    def _consistency(self):
        ids = [entry.id for entry in self.layers]
        if len(ids) != len(set(ids)):
            raise ValueError("ground layer ids must be unique")
        if self.counts.layers != len(self.layers):
            raise ValueError("layer count does not match the layer table")
        if self.status == "ok":
            if self.conflicts or self.missing_files:
                raise ValueError("a successful layer table cannot contain issues")
            for entry in self.layers:
                for texture in (entry.colour, entry.normal):
                    if any(
                        value is None
                        for value in (
                            texture.png,
                            texture.width,
                            texture.height,
                            texture.sha256,
                            texture.source_size,
                            texture.source_sha256,
                        )
                    ):
                        raise ValueError("successful layers need complete texture metadata")
        return self


@dataclass(frozen=True)
class Pair:
    colour: str
    normal: str
    tiling: Tiling


@dataclass(frozen=True)
class Observation:
    material: str
    position: int
    pair: Pair


def normalize_material_name(value: str) -> str:
    """Return a safe, case-normalized material path without requiring an extension."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("material name must be a non-empty string")
    normalized = value.strip().replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError("material name must be relative")
    if "\x00" in normalized:
        raise ValueError("material name contains a NUL character")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") or re.match(r"^[A-Za-z]:", part) for part in parts):
        raise ValueError("material name contains an unsafe component")
    has_extension = normalized.lower().endswith(".rvmat")
    with_extension = normalized if has_extension else normalized + ".rvmat"
    canonical = canonical_path(with_extension, suffix=".rvmat")
    return canonical if has_extension else canonical[: -len(".rvmat")]


# The brief assumed five; measured on the island: 6,480 of the 7,192 names have six entries, none more.
LAYER_POSITIONS = 6


def parse_ground_material_name(value: str) -> list[Optional[str]]:
    """Return the layer positions (six, the most any material has), padding missing ones and ``n`` with null."""

    normalized = normalize_material_name(value)
    basename = normalized.rsplit("/", 1)[-1]
    if basename.lower().endswith(".rvmat"):
        basename = basename[: -len(".rvmat")]
    match = re.fullmatch(
        r"p_(\d{1,3})-(\d{1,3})((?:_[^_]+)*)", basename, flags=re.IGNORECASE
    )
    if match is None:
        raise ValueError(f"material name does not parse: {value}")
    suffix = match.group(3)
    tokens = suffix.split("_")[1:] if suffix else []
    if len(tokens) > LAYER_POSITIONS:
        raise ValueError(f"ground material has more than {LAYER_POSITIONS} layer positions")
    result: list[Optional[str]] = []
    for token in tokens:
        token = token.lower()
        if token == "n":
            result.append(None)
        elif re.fullmatch(r"l\d{2}", token) and int(token[1:]) <= 14:
            result.append(token)
        else:
            raise ValueError(f"invalid ground layer entry: {token}")
    result.extend([None] * (LAYER_POSITIONS - len(result)))
    return result


def _stage_map(parsed: ParsedRvmat) -> dict[int, Stage]:
    return {stage.index: stage for stage in parsed.stages}


def _vector(value: Any) -> list[float]:
    if isinstance(value, dict):
        lowered = {str(key).casefold(): item for key, item in value.items()}
        if all(key in lowered for key in ("x", "y", "z")):
            value = [lowered["x"], lowered["y"], lowered["z"]]
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("uvTransform vectors must contain three numbers")
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("uvTransform vectors must contain three numbers")
        number = float(item)
        if not math.isfinite(number):
            raise ValueError("uvTransform vectors must be finite")
        result.append(number)
    return result


def _transform_from_values(stage: Stage) -> Tiling:
    values = {str(key).casefold(): value for key, value in stage.values.items()}
    transform = values.get("uvtransform")
    if transform is None and all(key in values for key in ("aside", "up", "pos")):
        transform = values
    if isinstance(transform, (list, tuple)) and len(transform) == 3:
        aside, up, pos = transform
    elif isinstance(transform, dict):
        lowered = {str(key).casefold(): value for key, value in transform.items()}
        if not all(key in lowered for key in ("aside", "up", "pos")):
            raise ValueError("uvTransform needs aside, up and pos")
        aside, up, pos = (lowered[key] for key in ("aside", "up", "pos"))
    else:
        raise ValueError("stage has no uvTransform")
    return Tiling(aside=_vector(aside), up=_vector(up), pos=_vector(pos))


def _transform_from_texgen(parsed: ParsedRvmat, stage: Stage) -> Tiling:
    """Tiling of a stage from the material's ``TexGen<n>`` class its ``texGen`` number points to.

    In the decoded ground materials the uvTransform is not inside the stage: the stage only carries
    ``texGen = n`` and the transform is in the top-level class ``TexGen<n>``.
    """

    wanted = f"texgen{stage.tex_gen}"
    texgen = next((value for key, value in parsed.values.items() if str(key).casefold() == wanted), None)
    if not isinstance(texgen, dict):
        raise ValueError("stage has no TexGen class")
    return _transform_from_values(SimpleNamespace(values=texgen))  # type: ignore[arg-type]


def _transform_from_text(text: str, index: int) -> Tiling:
    """Fallback for a decoded uvTransform block unknown to the generic parser."""

    stage_match = re.search(rf"class\s+Stage\s*{index}\b", text, flags=re.IGNORECASE)
    if stage_match is None:
        raise ValueError("stage is missing")
    start = text.find("{", stage_match.end())
    if start < 0:
        raise ValueError("stage has no body")
    depth = 0
    end = start
    for end in range(start, len(text)):
        if text[end] == "{":
            depth += 1
        elif text[end] == "}":
            depth -= 1
            if depth == 0:
                break
    if depth != 0:
        raise ValueError("stage body is unterminated")
    block = text[start : end + 1]
    vectors: dict[str, list[float]] = {}
    for key in ("aside", "up", "pos"):
        match = re.search(
            rf"\b{key}\s*=\s*\{{([^}}]*)\}}", block, flags=re.IGNORECASE
        )
        if match is None:
            raise ValueError(f"uvTransform needs {key}")
        numbers = re.findall(
            r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?",
            match.group(1),
        )
        if len(numbers) != 3:
            raise ValueError(f"uvTransform {key} needs three numbers")
        vectors[key] = _vector([float(number) for number in numbers])
    return Tiling(**vectors)


def _pair_from_stages(parsed: ParsedRvmat, text: str, position: int) -> Pair:
    stages = _stage_map(parsed)
    normal = stages.get(3 + position * 2)
    colour = stages.get(4 + position * 2)
    if normal is None or colour is None:
        raise ValueError("layer stage pair is missing")
    if normal.kind != "texture" or colour.kind != "texture":
        raise ValueError("layer stage pair is not a texture pair")
    if normal.game_path is None or colour.game_path is None:
        raise ValueError("layer stage texture path is missing")
    transforms: list[Tiling] = []
    for stage in (normal, colour):
        try:
            transforms.append(_transform_from_texgen(parsed, stage))
            continue
        except ValueError:
            pass
        try:
            transforms.append(_transform_from_values(stage))
        except ValueError:
            try:
                transforms.append(_transform_from_text(text, stage.index))
            except ValueError:
                pass
    if not transforms:
        raise ValueError("layer stage pair has no uvTransform")
    if any(transform != transforms[0] for transform in transforms[1:]):
        raise ValueError("layer stage pair has different uvTransform values")
    return Pair(
        colour=canonical_path(colour.game_path, suffix=".paa"),
        normal=canonical_path(normal.game_path, suffix=".paa"),
        tiling=transforms[0],
    )


def _parse_decoded_rvmat(text: str) -> ParsedRvmat:
    try:
        return parse_rvmat(text)
    except ValueError:
        # Some decoded ground materials use a bare uvTransform block.  The A4
        # parser expects a nested class, so normalize only that spelling locally.
        normalized = re.sub(
            r"(?im)^([ \t]*)uvTransform\s*(?=\{)",
            r"\1class uvTransform ",
            text,
        )
        normalized = re.sub(
            r"(?i)\buvTransform\s*=\s*(?=\{)",
            "class uvTransform ",
            normalized,
        )
        return parse_rvmat(normalized)


def parse_material_text(name: str, text: str) -> tuple[list[Optional[str]], list[Optional[Pair]]]:
    parsed = _parse_decoded_rvmat(text)
    ids = parse_ground_material_name(name)
    pairs: list[Optional[Pair]] = []
    for position, layer_id in enumerate(ids):
        if layer_id is None:
            pairs.append(None)
        else:
            pairs.append(_pair_from_stages(parsed, text, position))
    return ids, pairs


def _discover_rvmats(layers_dir: Path) -> list[dict[str, Any]]:
    root = Path(layers_dir)
    if not root.is_dir():
        raise ValueError(f"layers directory is not a directory: {root}")
    pattern = re.compile(r"^p_.+\.rvmat$", flags=re.IGNORECASE)
    found: dict[str, dict[str, Any]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or pattern.fullmatch(path.name) is None:
            continue
        if path.is_symlink():
            raise ValueError(f"ground material must not be a symlink: {path.name}")
        name = path.name.lower()
        if name in found:
            raise ValueError(f"duplicate ground material: {name}")
        found[name] = {
            "name": name,
            "source": path.relative_to(root).as_posix(),
            "path": path,
        }
    return [found[name] for name in sorted(found)]


def _texture_png_relative(game_path: str) -> str:
    normalized = canonical_path(game_path, suffix=".paa")
    return "textures/" + normalized[: -len(".paa")] + ".png"


def _text_relative(name: str) -> str:
    return f"{WORK_DIRNAME}/rvmats/{name}.txt"


def _load_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"rvmats": {}, "textures": {}}
    if path.is_symlink() or not path.is_file():
        raise ValueError("ground layer cache must be a regular file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError("ground layer cache is not valid JSON") from error
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or payload.get("tool_version") != TOOL_VERSION
        or not isinstance(payload.get("rvmats"), list)
        or not isinstance(payload.get("textures"), list)
    ):
        return {"rvmats": {}, "textures": {}}
    rvmats = {
        entry["name"]: entry
        for entry in payload["rvmats"]
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    textures = {
        entry["source"]: entry
        for entry in payload["textures"]
        if isinstance(entry, dict) and isinstance(entry.get("source"), str)
    }
    return {"rvmats": rvmats, "textures": textures}


def _owned_json(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(value, dict) and value.get("schema_version") == 1


def _check_layers_output(out_dir: Path) -> None:
    if out_dir.is_symlink():
        raise ValueError("ground layer output directory must not be a symlink")
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError("ground layer output must be a directory")
    if not out_dir.exists():
        return
    entries = list(out_dir.iterdir())
    if not entries or all(
        path.name == ".gitkeep" and path.is_file() and not path.is_symlink()
        for path in entries
    ):
        return
    marker = out_dir / MARKER_FILENAME
    manifest = out_dir / GROUND_LAYERS_FILENAME
    if not _owned_json(marker) and not _owned_json(manifest):
        raise ValueError(f"refusing to overwrite unrecognized ground layer output: {out_dir}")
    root_files = {
        GROUND_LAYERS_FILENAME,
        CACHE_FILENAME,
        MARKER_FILENAME,
        ".gitkeep",
    }
    for path in out_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"ground layer output contains a symlink: {path.name}")
        relative = path.relative_to(out_dir).as_posix()
        if path.is_dir():
            if relative in {WORK_DIRNAME, "textures"} or relative.startswith(
                (WORK_DIRNAME + "/", "textures/")
            ):
                continue
            raise ValueError(f"ground layer output contains an unrecognized folder: {relative}")
        if not path.is_file():
            raise ValueError(f"ground layer output contains an unrecognized entry: {relative}")
        if relative in root_files or relative.startswith((WORK_DIRNAME + "/", "textures/")):
            continue
        if path.name.startswith(".") and path.suffix.lower() in {".png", ".txt", ".tmp"}:
            continue
        raise ValueError(f"ground layer output contains an unrecognized file: {relative}")


def _prepare_layers_output(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_output_path(out_dir, MARKER_FILENAME)
    write_json_atomic(
        safe_output_path(out_dir, MARKER_FILENAME),
        {
            "schema_version": 1,
            "files": [GROUND_LAYERS_FILENAME, CACHE_FILENAME],
        },
    )


def _convert_rvmat(job: dict[str, Any], prefix: Sequence[str], out_dir: Path) -> tuple[Optional[str], Optional[str]]:
    destination = safe_output_path(out_dir, job["text_relative"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".txt", dir=str(destination.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    try:
        try:
            completed = subprocess.run(
                [*prefix, "-txt", "-dst", str(temporary), str(job["path"])],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
        except OSError as error:
            return None, f"could not start CfgConvert: {type(error).__name__}"
        if completed.returncode != 0:
            return None, f"CfgConvert exited with code {completed.returncode}"
        if not temporary.is_file():
            return None, "CfgConvert produced no text"
        os.replace(temporary, destination)
        return job["text_relative"], None
    finally:
        if temporary.exists():
            temporary.unlink()


def _valid_png_metadata(path: Path) -> Optional[tuple[int, int]]:
    try:
        with Image.open(path) as image:
            if image.format != "PNG":
                return None
            size = image.size
            image.verify()
        return size
    except Exception:
        return None


def _convert_texture(job: dict[str, Any], prefix: Sequence[str], out_dir: Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    destination = safe_output_path(out_dir, job["png"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".png", dir=str(destination.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    try:
        try:
            completed = subprocess.run(
                [*prefix, str(job["path"]), str(temporary)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
        except OSError as error:
            return None, f"could not start ImageToPAA: {type(error).__name__}"
        size = _valid_png_metadata(temporary) if temporary.is_file() else None
        if completed.returncode != 0 or size is None:
            if completed.returncode:
                return None, f"ImageToPAA exited with code {completed.returncode}; invalid output"
            return None, "ImageToPAA produced no valid PNG"
        os.replace(temporary, destination)
        return {
            "source": job["source"],
            "png": job["png"],
            "width": size[0],
            "height": size[1],
            "sha256": sha256_file(destination),
            "source_size": job["source_size"],
            "source_sha256": job["source_sha256"],
        }, None
    finally:
        if temporary.exists():
            temporary.unlink()


def _surface_from_colour(game_path: str) -> str:
    stem = game_path.rsplit("/", 1)[-1][:-4]
    return stem[:-3] if stem.lower().endswith("_ca") else stem


def _signature(observation: Observation) -> tuple[Any, ...]:
    pair = observation.pair
    tiling = pair.tiling
    return (
        pair.colour,
        pair.normal,
        tuple(tiling.aside),
        tuple(tiling.up),
        tuple(tiling.pos),
    )


def _write_layers_manifest(out_dir: Path, manifest: GroundLayers) -> None:
    payload = manifest.model_dump(mode="json")
    schema_path = _HERE.parent / "schemas" / "ground_layers.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validate_json_schema(payload, schema)
    write_json_atomic(safe_output_path(out_dir, GROUND_LAYERS_FILENAME), payload)


def run_layers(
    unpacked_surfaces: Path,
    layers_dir: Path,
    out_dir: Path,
    imagetopaa_cmd: str,
    cfgconvert_cmd: str,
    *,
    jobs: int = 4,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Decode all ground materials, convert their textures, and write the layer table."""

    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs <= 0:
        raise ValueError("jobs must be a positive integer")
    unpacked_surfaces = Path(unpacked_surfaces)
    layers_dir = Path(layers_dir)
    out_dir = Path(out_dir)
    if not unpacked_surfaces.is_dir():
        raise ValueError(f"unpacked surfaces is not a directory: {unpacked_surfaces}")
    rvmats = _discover_rvmats(layers_dir)
    _check_layers_output(out_dir)
    cfg_prefix = command_prefix(cfgconvert_cmd, "CfgConvert")
    image_prefix = command_prefix(imagetopaa_cmd, "ImageToPAA")
    cache = _load_cache(safe_output_path(out_dir, CACHE_FILENAME))

    texts: dict[str, str] = {}
    rvmat_jobs: list[dict[str, Any]] = []
    rvmat_fingerprints: dict[str, dict[str, Any]] = {}
    cached_rvmats = 0
    for item in rvmats:
        name = item["name"]
        source = item["path"]
        source_size = source.stat().st_size
        source_sha256 = sha256_file(source)
        text_relative = _text_relative(name)
        rvmat_fingerprints[name] = {
            "name": name,
            "source": item["source"],
            "source_size": source_size,
            "source_sha256": source_sha256,
            "text": text_relative,
        }
        old = cache["rvmats"].get(name)
        text_path = safe_output_path(out_dir, text_relative)
        if (
            not force
            and old is not None
            and old.get("source_size") == source_size
            and old.get("source_sha256") == source_sha256
            and old.get("text") == text_relative
            and text_path.is_file()
            and not text_path.is_symlink()
        ):
            try:
                cached_text = text_path.read_text(encoding="utf-8", errors="replace")
                if not cached_text.strip():
                    raise ValueError("empty decoded text")
                _parse_decoded_rvmat(cached_text)
                texts[name] = cached_text
                cached_rvmats += 1
                continue
            except Exception:
                pass
        rvmat_jobs.append({**item, "source_size": source_size, "source_sha256": source_sha256, "text_relative": text_relative})

    cfg_commands = [
        [
            *cfg_prefix,
            "-txt",
            "-dst",
            str(safe_output_path(out_dir, job["text_relative"])),
            str(job["path"]),
        ]
        for job in rvmat_jobs
    ]
    if dry_run:
        return {
            "command": "layers",
            "exit_code": 0,
            "dry_run": True,
            "materials": len(rvmats),
            "cached_rvmats": cached_rvmats,
            "to_convert_rvmats": len(rvmat_jobs),
            "commands": cfg_commands,
            "output": GROUND_LAYERS_FILENAME,
        }

    _prepare_layers_output(out_dir)
    missing: dict[tuple[str, str], dict[str, Any]] = {}

    def add_missing(path: str, kind: str, reason: str, materials: Sequence[str], png: Optional[str] = None) -> None:
        key = (path, kind)
        record = missing.setdefault(
            key,
            {"path": path, "kind": kind, "reason": reason, "materials": set(), "png": png},
        )
        record["materials"].update(materials)
        if png is not None:
            record["png"] = png

    if rvmat_jobs:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(lambda job: _convert_rvmat(job, cfg_prefix, out_dir), rvmat_jobs))
        for job, (text_relative, message) in zip(rvmat_jobs, results):
            if message is not None or text_relative is None:
                add_missing(job["source"], "rvmat", message or "CfgConvert failed", [job["name"]])
                continue
            try:
                texts[job["name"]] = safe_output_path(out_dir, text_relative).read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError as error:
                add_missing(job["source"], "rvmat", f"could not read decoded text: {type(error).__name__}", [job["name"]])

    observations: list[Observation] = []
    usage: dict[str, set[str]] = {}
    decoded = 0
    for item in rvmats:
        name = item["name"]
        text = texts.get(name)
        if text is None:
            continue
        try:
            ids, pairs = parse_material_text(name, text)
        except Exception as error:
            add_missing(item["source"], "rvmat", f"decoded material could not be parsed: {type(error).__name__}", [name])
            continue
        decoded += 1
        for position, layer_id in enumerate(ids):
            if layer_id is None:
                continue
            usage.setdefault(layer_id, set()).add(name)
            pair = pairs[position]
            if pair is not None:
                observations.append(Observation(name, position, pair))

    texture_users: dict[str, set[str]] = {}
    for observation in observations:
        for game_path in (observation.pair.colour, observation.pair.normal):
            texture_users.setdefault(game_path, set()).add(observation.material)

    texture_index: dict[str, list[tuple[str, Path]]] = {}
    for path in unpacked_surfaces.rglob("*"):
        if path.is_file() and path.suffix.lower() == ".paa":
            texture_index.setdefault(path.name.casefold(), []).append(
                (path.relative_to(unpacked_surfaces).as_posix(), path)
            )

    def resolve_texture(game_path: str) -> tuple[Optional[Path], Optional[str]]:
        basename = game_path.rsplit("/", 1)[-1].casefold()
        candidates = texture_index.get(basename, [])
        if not candidates:
            return None, "source texture not found"
        if len(candidates) == 1:
            return candidates[0][1], None
        game_parts = game_path.split("/")
        suffix = "/".join(game_parts[-min(4, len(game_parts)) :]).casefold()
        matches = [
            candidate
            for candidate in candidates
            if candidate[0].casefold().endswith(suffix)
        ]
        if len(matches) == 1:
            return matches[0][1], None
        return None, "source texture filename is ambiguous"

    texture_infos: dict[str, TextureInfo] = {}
    texture_jobs: list[dict[str, Any]] = []
    cached_textures = 0
    for game_path in sorted(texture_users):
        users = sorted(texture_users[game_path])
        source, message = resolve_texture(game_path)
        if source is None:
            add_missing(game_path, "texture", message or "source texture not found", users)
            continue
        if source.is_symlink():
            add_missing(game_path, "texture", "source texture must not be a symlink", users)
            continue
        source_size = source.stat().st_size
        source_sha256 = sha256_file(source)
        png = _texture_png_relative(game_path)
        old = cache["textures"].get(game_path)
        png_path = safe_output_path(out_dir, png)
        if (
            not force
            and old is not None
            and old.get("source_size") == source_size
            and old.get("source_sha256") == source_sha256
            and old.get("png") == png
            and re.fullmatch(r"[0-9a-f]{64}", old.get("sha256") or "") is not None
            and png_path.is_file()
            and not png_path.is_symlink()
        ):
            size = _valid_png_metadata(png_path)
            if size is not None and size == (old.get("width"), old.get("height")):
                texture_infos[game_path] = TextureInfo(
                    source=game_path,
                    png=png,
                    width=size[0],
                    height=size[1],
                    sha256=old.get("sha256"),
                    source_size=source_size,
                    source_sha256=source_sha256,
                )
                cached_textures += 1
                continue
        texture_jobs.append(
            {
                "source": game_path,
                "path": source,
                "png": png,
                "source_size": source_size,
                "source_sha256": source_sha256,
                "materials": users,
            }
        )

    if texture_jobs:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(lambda job: _convert_texture(job, image_prefix, out_dir), texture_jobs))
        for job, (metadata, message) in zip(texture_jobs, results):
            if message is not None or metadata is None:
                add_missing(
                    job["source"],
                    "png",
                    message or "ImageToPAA failed",
                    job["materials"],
                    job["png"],
                )
                continue
            texture_infos[job["source"]] = TextureInfo(**metadata)

    by_layer: dict[str, list[Observation]] = {}
    for observation in observations:
        layer_id = parse_ground_material_name(observation.material)[observation.position]
        if layer_id is not None:
            by_layer.setdefault(layer_id, []).append(observation)

    layers: list[LayerEntry] = []
    conflicts: list[Conflict] = []
    for layer_id in sorted(by_layer):
        observations_for_layer = by_layer[layer_id]
        groups: dict[tuple[Any, ...], list[Observation]] = {}
        for observation in observations_for_layer:
            groups.setdefault(_signature(observation), []).append(observation)
        ordered_groups = sorted(
            groups.items(),
            key=lambda item: (
                item[0][0],
                item[0][1],
                item[0][2],
                item[0][3],
                item[0][4],
            ),
        )
        if len(ordered_groups) > 1:
            path_signatures = {
                (group[0][0], group[0][1]) for group in ordered_groups
            }
            conflicts.append(
                Conflict(
                    layer=layer_id,
                    kind="texture_pair" if len(path_signatures) > 1 else "tiling",
                    variants=[
                        ConflictVariant(
                            colour=signature[0],
                            normal=signature[1],
                            tiling=Tiling(
                                aside=list(signature[2]),
                                up=list(signature[3]),
                                pos=list(signature[4]),
                            ),
                            materials=sorted({item.material for item in group}),
                        )
                        for signature, group in ordered_groups
                    ],
                    materials=sorted(usage.get(layer_id, set())),
                )
            )
        canonical = ordered_groups[0][1][0].pair
        colour = texture_infos.get(canonical.colour) or TextureInfo(source=canonical.colour)
        normal = texture_infos.get(canonical.normal) or TextureInfo(source=canonical.normal)
        layers.append(
            LayerEntry(
                id=layer_id,
                surface=_surface_from_colour(canonical.colour),
                colour=colour,
                normal=normal,
                tiling=canonical.tiling,
                material_count=len(usage.get(layer_id, set())),
            )
        )

    missing_files = [
        MissingFile(
            path=record["path"],
            kind=record["kind"],
            reason=record["reason"],
            materials=sorted(record["materials"]),
            png=record["png"],
        )
        for _key, record in sorted(missing.items())
    ]
    status: Literal["ok", "failed"] = (
        "failed" if conflicts or missing_files else "ok"
    )
    manifest = GroundLayers(
        tool_version=TOOL_VERSION,
        status=status,
        counts=LayerCounts(
            materials=len(rvmats),
            decoded=decoded,
            layers=len(layers),
            textures=len(texture_users),
        ),
        layers=layers,
        conflicts=conflicts,
        missing_files=missing_files,
    )

    cache_payload = {
        "schema_version": 1,
        "tool_version": TOOL_VERSION,
        "rvmats": [
            {
                **rvmat_fingerprints[item["name"]],
                "text": _text_relative(item["name"]) if item["name"] in texts else None,
            }
            for item in rvmats
        ],
        "textures": [
            info.model_dump(mode="json")
            for _source, info in sorted(texture_infos.items())
        ],
    }
    write_json_atomic(safe_output_path(out_dir, CACHE_FILENAME), cache_payload)
    _write_layers_manifest(out_dir, manifest)
    return {
        "command": "layers",
        "exit_code": int(status == "failed"),
        "dry_run": False,
        "materials": len(rvmats),
        "decoded": decoded,
        "layers": len(layers),
        "textures": len(texture_users),
        "cached_rvmats": cached_rvmats,
        "to_convert_rvmats": len(rvmat_jobs),
        "cached_textures": cached_textures,
        "to_convert_textures": len(texture_jobs),
        "conflicts": len(conflicts),
        "missing_files": len(missing_files),
        "output": GROUND_LAYERS_FILENAME,
    }
