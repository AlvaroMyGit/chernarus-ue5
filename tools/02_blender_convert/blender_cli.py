#!/usr/bin/env python3
"""List placement models and convert them in resumable Blender chunks."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal, Optional, Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from convert_common import load_json, sha256_file, write_json_atomic
from convert_blender import empty_result
from model_list import ModelsList, run_list
from paths import (
    fbx_path_map,
    fbx_relative_path,
    model_key,
    normalize_model_path,
    relative_parts,
    lexical_absolute,
    symlink_ancestor,
)
from resolve import UnpackedResolver

TOOL_VERSION = "1.1.1"
MANIFEST_FILENAME = "models_manifest.json"
SUMMARY_FILENAME = "conversion_summary.json"
MARKER_FILENAME = ".blender_convert.json"
WORK_DIRNAME = ".blender_convert_work"
_WORK_JSON_NAME = re.compile(r"chunk_[0-9]{5,}(?:\.results)?\.json")
_WORK_TEMP_NAME = re.compile(
    r"\.chunk_[0-9]{5,}(?:\.results)?\.json\.[a-z0-9_]{8}\.tmp"
)


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StatusCounts(ContractModel):
    ok: int = Field(ge=0)
    failed: int = Field(ge=0)
    missing: int = Field(ge=0)


class BoundsUE5(ContractModel):
    min: list[FiniteFloat] = Field(min_length=3, max_length=3)
    max: list[FiniteFloat] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def _ordered(self):
        if any(low > high for low, high in zip(self.min, self.max)):
            raise ValueError("bounds minimum exceeds maximum")
        return self


class ModelManifestEntry(ContractModel):
    model: str
    status: Literal["ok", "failed", "missing"]
    fbx: Optional[str]
    message: Optional[str]
    lod: Optional[str]
    objects_exported: int = Field(ge=0)
    proxies_skipped: int = Field(ge=0)
    proxy_names: list[str]
    bounding_center_dayz: Optional[list[FiniteFloat]] = Field(min_length=3, max_length=3)
    vertex_count: int = Field(ge=0)
    triangle_count: int = Field(ge=0)
    bounds_ue_cm: Optional[BoundsUE5]
    material_slots: list[str]
    source_size: Optional[int] = Field(default=None, ge=0)
    source_sha256: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    tool_version: str = Field(min_length=1)

    @field_validator("model")
    @classmethod
    def _model_path(cls, value: str) -> str:
        normalize_model_path(value)
        return value

    @field_validator("fbx")
    @classmethod
    def _fbx_path(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        relative_parts(value, "FBX path")
        if not value.startswith("fbx/") or not value.lower().endswith(".fbx"):
            raise ValueError("FBX path must be a safe relative path below fbx/")
        return value

    @field_validator("message", "lod")
    @classmethod
    def _no_absolute_text(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and (
            value.startswith(("/", "\\")) or (len(value) > 1 and value[1] == ":")
        ):
            raise ValueError("manifest text must not contain an absolute path")
        return value

    @field_validator("proxy_names", "material_slots")
    @classmethod
    def _no_absolute_list_text(cls, value: list[str]) -> list[str]:
        for item in value:
            if item.startswith(("/", "\\")) or (len(item) > 1 and item[1] == ":"):
                raise ValueError("manifest text must not contain an absolute path")
        return value

    @model_validator(mode="after")
    def _status_consistency(self):
        if self.status == "ok":
            if self.message is not None or self.fbx is None:
                raise ValueError("ok entries need an FBX and a null message")
            if self.vertex_count == 0 or self.bounds_ue_cm is None:
                raise ValueError("ok entries need at least one vertex and bounds")
            if self.bounding_center_dayz is None:
                raise ValueError("ok entries need the model's bounding centre")
            if self.source_size is None or self.source_sha256 is None:
                raise ValueError("ok entries need source size and SHA-256")
        else:
            if not self.message or self.fbx is not None:
                raise ValueError("failed/missing entries need a message and no FBX")
        if self.status == "missing" and (
            self.source_size is not None or self.source_sha256 is not None
        ):
            raise ValueError("missing entries cannot have source fingerprints")
        return self


class ModelsManifest(ContractModel):
    schema_version: Literal[1] = 1
    counts: StatusCounts
    blender_version: Optional[str]
    addon_version: Optional[str] = None
    models: list[ModelManifestEntry]

    @model_validator(mode="after")
    def _counts_and_identity(self):
        expected = StatusCounts(
            ok=sum(entry.status == "ok" for entry in self.models),
            failed=sum(entry.status == "failed" for entry in self.models),
            missing=sum(entry.status == "missing" for entry in self.models),
        )
        if self.counts != expected:
            raise ValueError("manifest status counts do not match its entries")
        keys = [model_key(entry.model) for entry in self.models]
        if len(keys) != len(set(keys)):
            raise ValueError("manifest contains duplicate model identities")
        return self


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return build_parser().parse_args(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        lines = [line for line in errors.getvalue().splitlines() if line.strip()]
        message = lines[-1] if lines else "argument parsing failed"
        raise ValueError(message) from error
    except argparse.ArgumentError as error:
        raise ValueError(str(error)) from error


def _list_command(args: argparse.Namespace) -> dict:
    return run_list(args.shard_dir, args.output, dry_run=args.dry_run)


def _convert_command(args: argparse.Namespace) -> dict:
    return run_convert(
        models_path=args.models,
        unpacked_root=args.unpacked_root,
        out_dir=args.out_dir,
        blender_cmd=args.blender_cmd,
        addon_scripts=args.addon_scripts,
        chunk_size=args.chunk_size,
        limit=args.limit,
        only=args.only,
        force=args.force,
        dry_run=args.dry_run,
        max_failure_ratio=args.max_failure_ratio,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="blender_cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="list models used by placement shards")
    list_parser.add_argument("--shard-dir", required=True, type=Path)
    list_parser.add_argument("--output", required=True, type=Path)
    list_parser.add_argument("--dry-run", action="store_true")
    list_parser.set_defaults(func=_list_command)

    convert = subparsers.add_parser("convert", help="convert models in Blender chunks")
    convert.add_argument("--models", required=True, type=Path)
    convert.add_argument("--unpacked-root", required=True, type=Path)
    convert.add_argument("--out-dir", required=True, type=Path)
    convert.add_argument("--blender-cmd", required=True)
    convert.add_argument("--addon-scripts", required=True, type=Path)
    convert.add_argument("--chunk-size", type=int, default=50)
    convert.add_argument("--limit", type=int)
    convert.add_argument("--only", nargs="+", action="extend", metavar="MODEL_PATH")
    convert.add_argument("--force", action="store_true")
    convert.add_argument("--dry-run", action="store_true")
    convert.add_argument("--max-failure-ratio", type=float, default=0.05)
    convert.set_defaults(func=_convert_command)
    return parser


def _load_models_list(path: Path) -> ModelsList:
    try:
        models = ModelsList.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid models list {path}: {error}") from error
    # Check the complete input even when --only or --limit selects a subset.
    fbx_path_map(row.model for row in models.models)
    return models


def _select_rows(models: ModelsList, only: Optional[Sequence[str]], limit: Optional[int]):
    rows = list(models.models)
    if only:
        requested = {model_key(value) for value in only}
        known = {model_key(row.model) for row in rows}
        unknown = requested - known
        if unknown:
            raise ValueError(f"--only names models absent from the list: {sorted(unknown)}")
        rows = [row for row in rows if model_key(row.model) in requested]
    if limit is not None:
        rows = rows[:limit]
    return rows


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _valid_manifest(path: Path) -> Optional[ModelsManifest]:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return ModelsManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _atomic_temp_allowed(relative: str, filename: str) -> bool:
    # tempfile.mkstemp uses eight characters from this alphabet.
    pattern = re.escape(f".{filename}.") + r"[a-z0-9_]{8}\.tmp"
    return "/" not in relative and re.fullmatch(pattern, relative) is not None


def _work_file_allowed(relative: str) -> bool:
    prefix = WORK_DIRNAME + "/"
    if not relative.startswith(prefix):
        return False
    name = relative[len(prefix) :]
    if "/" in name:
        return False
    return bool(_WORK_JSON_NAME.fullmatch(name) or _WORK_TEMP_NAME.fullmatch(name))


def _check_out_dir(out_dir: Path, unpacked_root: Path) -> None:
    """Refuse foreign files and any destination inside the source archive."""

    out_dir = Path(out_dir)
    unpacked_root = Path(unpacked_root)
    if out_dir.is_symlink():
        raise ValueError(f"output directory must not be a symlink: {out_dir}")
    symlink = symlink_ancestor(out_dir)
    if symlink is not None:
        raise ValueError(f"output directory has a symlinked parent: {symlink}")
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError(f"output must be a directory: {out_dir}")
    out_resolved = out_dir.resolve()
    root_resolved = unpacked_root.resolve()
    if out_resolved == root_resolved or _is_within(out_resolved, root_resolved):
        raise ValueError("output directory must not be the unpacked root or inside it")
    if not out_dir.exists():
        parent = lexical_absolute(out_dir).parent
        while not parent.exists():
            if parent == parent.parent:
                break
            parent = parent.parent
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"output parent is not a directory: {parent}")
        return
    if not any(out_dir.iterdir()):
        return

    marker = out_dir / MARKER_FILENAME
    manifest_path = out_dir / MANIFEST_FILENAME
    has_marker = marker.is_file() and not marker.is_symlink()
    has_valid_manifest = _valid_manifest(manifest_path) is not None
    if not has_marker and not has_valid_manifest:
        entries = list(out_dir.iterdir())
        if all(
            path.name == ".gitkeep"
            and path.is_file()
            and not path.is_symlink()
            for path in entries
        ):
            return
        raise ValueError(f"refusing to overwrite unrecognized output directory: {out_dir}")

    allowed_root_files = {
        ".gitkeep",
        MARKER_FILENAME,
        MANIFEST_FILENAME,
        SUMMARY_FILENAME,
    }
    for path in out_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"output directory contains a symlink: {path}")
        relative = path.relative_to(out_dir).as_posix()
        if path.is_dir():
            if relative == "fbx" or relative.startswith("fbx/") or relative == WORK_DIRNAME:
                continue
            raise ValueError(f"output directory contains an unrecognized folder: {relative}")
        if path.is_file():
            if relative in allowed_root_files:
                continue
            if relative.startswith("fbx/") and relative.lower().endswith(".fbx"):
                continue
            if _work_file_allowed(relative):
                continue
            if any(
                _atomic_temp_allowed(relative, filename)
                for filename in (MARKER_FILENAME, MANIFEST_FILENAME, SUMMARY_FILENAME)
            ):
                continue
            raise ValueError(f"output directory contains an unrecognized file: {relative}")
        raise ValueError(f"output directory contains an unrecognized entry: {relative}")


def _strip_windows_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("\"", "'"):
        return value[1:-1]
    return value


def _windows_command_split(text: str) -> list[str]:
    """Use the Windows API when available; it is the inverse of list2cmdline."""

    import ctypes
    from ctypes import wintypes

    if not hasattr(ctypes, "WinDLL"):
        # Keeps the helper testable on non-Windows hosts without pretending
        # that this is a complete Windows parser there.
        return [
            _strip_windows_quotes(part)
            for part in shlex.split(text, posix=False)
        ]
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.CommandLineToArgvW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_int),
    ]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    argc = ctypes.c_int(0)
    argv = shell32.CommandLineToArgvW(text, ctypes.byref(argc))
    if not argv:
        raise ValueError("could not parse the Windows Blender command")
    try:
        return [argv[index] for index in range(argc.value)]
    finally:
        kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


def _command_prefix(value: str) -> list[str]:
    text = str(value)
    if Path(text).is_file():
        parts = [text]
    else:
        try:
            if os.name == "nt":
                parts = _windows_command_split(text)
            else:
                parts = shlex.split(text)
        except ValueError as error:
            raise ValueError(f"invalid Blender command: {error}") from error
    if not parts:
        raise ValueError("Blender command is empty")
    executable = parts[0]
    if not Path(executable).is_file() and shutil.which(executable) is None:
        raise ValueError(f"Blender command not found: {executable}")
    return parts


def _existing_entries(manifest: Optional[ModelsManifest]) -> dict[str, ModelManifestEntry]:
    if manifest is None:
        return {}
    entries: dict[str, ModelManifestEntry] = {}
    for entry in manifest.models:
        key = model_key(entry.model)
        if key in entries:
            return {}
        entries[key] = entry
    return entries


def _missing_entry(model: str) -> ModelManifestEntry:
    return ModelManifestEntry.model_validate(
        empty_result(
            {"model": model, "source_size": None, "source_sha256": None, "tool_version": TOOL_VERSION},
            "missing",
            "source not found",
        )
    )


def _fbx_file_in_dir(out_dir: Path, relative: str) -> Optional[Path]:
    try:
        parts = relative_parts(relative, "FBX path")
    except ValueError:
        return None
    if symlink_ancestor(out_dir) is not None:
        return None
    out_root = lexical_absolute(out_dir).resolve()
    path = out_dir.joinpath(*parts)
    try:
        path.resolve().relative_to(out_root)
    except ValueError:
        return None
    if not path.is_file() or path.is_symlink():
        return None
    return path


def _cache_hit(
    entry: Optional[ModelManifestEntry],
    row,
    source_size: int,
    source_sha256: str,
    out_dir: Path,
    force: bool,
) -> bool:
    if force or entry is None or entry.status != "ok":
        return False
    return (
        entry.fbx == fbx_relative_path(row.model)
        and entry.source_size == source_size
        and entry.source_sha256 == source_sha256
        and entry.tool_version == TOOL_VERSION
        and _fbx_file_in_dir(out_dir, fbx_relative_path(row.model)) is not None
    )


def _chunks(jobs: list[dict], chunk_size: int) -> list[list[dict]]:
    return [jobs[index : index + chunk_size] for index in range(0, len(jobs), chunk_size)]


def _plans(
    jobs: list[dict],
    chunk_size: int,
    out_dir: Path,
    unpacked_root: Path,
    command_prefix: list[str],
) -> list[dict]:
    plans = []
    work_dir = out_dir / WORK_DIRNAME
    converter = _HERE / "convert_blender.py"
    for index, chunk in enumerate(_chunks(jobs, chunk_size)):
        chunk_path = work_dir / f"chunk_{index:05d}.json"
        results_path = work_dir / f"chunk_{index:05d}.results.json"
        command = [
            *command_prefix,
            "--background",
            "--factory-startup",
            "--python",
            str(converter),
            "--",
            "--chunk",
            str(chunk_path),
            "--results",
            str(results_path),
            "--unpacked-root",
            str(unpacked_root),
            "--out-dir",
            str(out_dir),
            "--tool-version",
            TOOL_VERSION,
        ]
        plans.append(
            {
                "jobs": chunk,
                "chunk_path": chunk_path,
                "results_path": results_path,
                "command": command,
            }
        )
    return plans


def _read_blender_results(
    path: Path, jobs: list[dict], out_dir: Path
) -> tuple[Optional[dict], Optional[str], Optional[str]]:
    """Validate one chunk result and return entries plus Blender version strings."""

    try:
        document = load_json(path)
        if document.get("schema_version") != 1 or not isinstance(document.get("results"), list):
            return None, None, None
        jobs_by_key = {model_key(job["model"]): job for job in jobs}
        entries: dict[str, ModelManifestEntry] = {}
        for raw in document["results"]:
            entry = ModelManifestEntry.model_validate(raw)
            key = model_key(entry.model)
            if key not in jobs_by_key or key in entries or entry.status == "missing":
                return None, None, None
            job = jobs_by_key[key]
            if (
                entry.source_size != job["source_size"]
                or entry.source_sha256 != job["source_sha256"]
                or entry.tool_version != job["tool_version"]
            ):
                return None, None, None
            entry = entry.model_copy(update={"model": job["model"]})
            if entry.status == "ok":
                if entry.fbx != job["fbx"]:
                    return None, None, None
                fbx_path = _fbx_file_in_dir(out_dir, entry.fbx)
                if fbx_path is None:
                    entry = entry.model_copy(
                        update={
                            "status": "failed",
                            "fbx": None,
                            "message": "FBX missing after Blender exit",
                        }
                    )
            entries[key] = entry
        blender_version = document.get("blender_version")
        addon_version = document.get("addon_version")
        if blender_version is not None and not isinstance(blender_version, str):
            blender_version = None
        if addon_version is not None and not isinstance(addon_version, str):
            addon_version = None
        return entries, blender_version, addon_version
    except Exception:
        return None, None, None


def _failed_chunk_entries(jobs: list[dict], message: str) -> dict[str, ModelManifestEntry]:
    entries: dict[str, ModelManifestEntry] = {}
    for job in jobs:
        key = model_key(job["model"])
        entries[key] = ModelManifestEntry.model_validate(
            empty_result(job, "failed", message)
        )
    return entries


def _run_chunk(plan: dict, addon_scripts: Path, out_dir: Path):
    chunk_path = plan["chunk_path"]
    results_path = plan["results_path"]
    payload = {
        "schema_version": 1,
        "tool_version": TOOL_VERSION,
        "jobs": plan["jobs"],
    }
    environment = os.environ.copy()
    environment["BLENDER_USER_SCRIPTS"] = str(addon_scripts)
    try:
        write_json_atomic(chunk_path, payload)
        # A stale result must never be mistaken for output from this process.
        results_path.unlink(missing_ok=True)
    except OSError as error:
        message = f"chunk I/O failed: {type(error).__name__}"
        return _failed_chunk_entries(plan["jobs"], message), None, None
    try:
        completed = subprocess.run(
            plan["command"],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    except OSError as error:
        message = f"could not start Blender: {type(error).__name__}"
        return _failed_chunk_entries(plan["jobs"], message), None, None
    entries, blender_version, addon_version = _read_blender_results(
        results_path, plan["jobs"], out_dir
    )
    if entries is None:
        entries = {}
    if completed.returncode != 0:
        message = f"blender exited with code {completed.returncode}"
        for job in plan["jobs"]:
            key = model_key(job["model"])
            if key not in entries:
                entries[key] = ModelManifestEntry.model_validate(
                    empty_result(job, "failed", message)
                )
    else:
        for job in plan["jobs"]:
            key = model_key(job["model"])
            if key not in entries:
                entries[key] = ModelManifestEntry.model_validate(
                    empty_result(job, "failed", "missing Blender result")
                )
    return entries, blender_version, addon_version


def _summary(report: dict) -> dict:
    return {
        "schema_version": 1,
        "models": report["models"],
        "to_convert": report["to_convert"],
        "cached": report["cached"],
        "missing": report["missing"],
        "status_counts": report["status_counts"],
        "failure_ratio": report["failure_ratio"],
        "max_failure_ratio": report["max_failure_ratio"],
        "exit_code": report["exit_code"],
    }


def run_convert(
    models_path: Path,
    unpacked_root: Path,
    out_dir: Path,
    blender_cmd: str,
    addon_scripts: Path,
    chunk_size: int = 50,
    limit: Optional[int] = None,
    only: Optional[Sequence[str]] = None,
    force: bool = False,
    dry_run: bool = False,
    max_failure_ratio: float = 0.05,
) -> dict:
    """Resolve, cache, convert, and write a manifest and a small summary."""

    models_path = Path(models_path)
    unpacked_root = Path(unpacked_root)
    out_dir = Path(out_dir)
    addon_scripts = Path(addon_scripts)
    if not unpacked_root.is_dir():
        raise ValueError(f"unpacked root is not a directory: {unpacked_root}")
    if not addon_scripts.is_dir():
        raise ValueError(f"add-on scripts directory not found: {addon_scripts}")
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size <= 0:
        raise ValueError("chunk size must be a positive integer")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValueError("limit must be a non-negative integer")
    if not math.isfinite(max_failure_ratio) or not 0.0 <= max_failure_ratio <= 1.0:
        raise ValueError("maximum failure ratio must be between 0 and 1")
    command_prefix = _command_prefix(blender_cmd)
    _check_out_dir(out_dir, unpacked_root)
    models = _load_models_list(models_path)
    rows = _select_rows(models, only, limit)
    existing = _valid_manifest(out_dir / MANIFEST_FILENAME)
    existing_by_key = _existing_entries(existing)
    resolver = UnpackedResolver(unpacked_root)

    jobs: list[dict] = []
    entries_by_key: dict[str, ModelManifestEntry] = {}
    cached_count = 0
    missing_count = 0
    for row in rows:
        resolved = resolver.resolve(row.model)
        if resolved is None:
            entries_by_key[model_key(row.model)] = _missing_entry(row.model)
            missing_count += 1
            continue
        source_size = resolved.source.stat().st_size
        source_sha256 = sha256_file(resolved.source)
        expected_fbx = fbx_relative_path(row.model)
        old_entry = existing_by_key.get(model_key(row.model))
        if _cache_hit(old_entry, row, source_size, source_sha256, out_dir, force):
            entries_by_key[model_key(row.model)] = old_entry.model_copy(
                update={"model": row.model}
            )
            cached_count += 1
            continue
        jobs.append(
            {
                "model": row.model,
                "source": resolved.relative_path,
                "source_size": source_size,
                "source_sha256": source_sha256,
                "tool_version": TOOL_VERSION,
                "fbx": expected_fbx,
            }
        )

    plans = _plans(jobs, chunk_size, out_dir, unpacked_root, command_prefix)
    commands = [plan["command"] for plan in plans]
    if dry_run:
        return {
            "command": "convert",
            "models": len(rows),
            "to_convert": len(jobs),
            "cached": cached_count,
            "missing": missing_count,
            "dry_run": True,
            "exit_code": 0,
            "blender_command": commands[0] if commands else None,
            "commands": commands,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        out_dir / MARKER_FILENAME,
        {"schema_version": 1, "tool_version": TOOL_VERSION},
    )
    (out_dir / WORK_DIRNAME).mkdir(parents=True, exist_ok=True)
    blender_version = existing.blender_version if existing is not None else None
    addon_version = existing.addon_version if existing is not None else None
    for plan in plans:
        chunk_entries, chunk_blender_version, chunk_addon_version = _run_chunk(
            plan, addon_scripts, out_dir
        )
        entries_by_key.update(chunk_entries)
        if chunk_blender_version is not None:
            blender_version = chunk_blender_version
        if chunk_addon_version is not None:
            addon_version = chunk_addon_version

    # Every selected model has exactly one row, in the input list's order.
    final_entries: list[ModelManifestEntry] = []
    for row in rows:
        key = model_key(row.model)
        entry = entries_by_key.get(key)
        if entry is None:
            # This is only reachable after an interrupted chunk result; keep the
            # manifest complete rather than silently dropping the model.
            entry = ModelManifestEntry.model_validate(
                empty_result(
                    {
                        "model": row.model,
                        "source_size": None,
                        "source_sha256": None,
                        "tool_version": TOOL_VERSION,
                    },
                    "failed",
                    "no Blender result",
                )
            )
        final_entries.append(entry)
    counts = StatusCounts(
        ok=sum(entry.status == "ok" for entry in final_entries),
        failed=sum(entry.status == "failed" for entry in final_entries),
        missing=sum(entry.status == "missing" for entry in final_entries),
    )
    manifest = ModelsManifest(
        schema_version=1,
        counts=counts,
        blender_version=blender_version,
        addon_version=addon_version,
        models=final_entries,
    )
    write_json_atomic(out_dir / MANIFEST_FILENAME, manifest.model_dump(mode="json"))
    denominator = len(final_entries)
    failure_ratio = (
        (counts.failed + counts.missing) / denominator if denominator else 0.0
    )
    exit_code = int(failure_ratio > max_failure_ratio)
    report = {
        "command": "convert",
        "models": len(final_entries),
        "to_convert": len(jobs),
        "cached": cached_count,
        "missing": missing_count,
        "status_counts": counts.model_dump(mode="json"),
        "failure_ratio": failure_ratio,
        "max_failure_ratio": max_failure_ratio,
        "exit_code": exit_code,
        "dry_run": False,
        "blender_command": commands[0] if commands else None,
        "commands": commands,
        "manifest": MANIFEST_FILENAME,
        "summary": SUMMARY_FILENAME,
    }
    write_json_atomic(out_dir / SUMMARY_FILENAME, _summary(report))
    return report


def main(argv: Optional[list[str]] = None) -> int:
    try:
        args = _parse_args(argv)
        report = args.func(args)
        output = json.dumps(report, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = " ".join(str(error).splitlines())
        print(f"error: {message}", file=sys.stderr)
        return 2
    print(output)
    return int(report.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
