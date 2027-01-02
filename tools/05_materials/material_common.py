"""Shared path, command, output-safety and schema helpers for material conversion."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

_HERE = Path(__file__).resolve().parent
_A3_DIR = _HERE.parent / "02_blender_convert"
if str(_A3_DIR) not in sys.path:
    sys.path.insert(0, str(_A3_DIR))

from convert_common import load_json, sha256_file, write_json_atomic
from paths import lexical_absolute, relative_parts, symlink_ancestor
from resolve import ResolvedModel, UnpackedResolver

MARKER_FILENAME = ".materials_pipeline.json"
WORK_DIRNAME = ".materials_work"
SURVEY_FILENAME = "survey.json"
MATERIALS_FILENAME = "materials.json"
TEXTURES_FILENAME = "textures_manifest.json"
SUMMARY_FILENAME = "conversion_summary.json"
SCHEMAS_DIR = _HERE.parent / "schemas"

# Re-exported for the other modules of this folder.
__all__ = ["load_json", "sha256_file", "write_json_atomic"]


class GamePathResolver(UnpackedResolver):
    """Extension-agnostic adapter over the A3 unpacked-archive resolver."""

    def archive_folders(self) -> list[tuple[str, Path]]:
        # The resolver's keys are the normalized, case-folded prefixes.  Using
        # them here also removes any leading "./" from raw archive headers.
        return [(key, folder) for key, (_prefix, folder) in self._prefixes.items()]

    def resolve(self, game_path: str) -> Optional[ResolvedModel]:
        normalized = "/".join(relative_parts(game_path, "game path"))
        key = normalized.casefold()
        matches = [
            prefix
            for prefix in self._prefixes
            if key == prefix or key.startswith(prefix + "/")
        ]
        if not matches:
            return None
        prefix = max(matches, key=lambda value: (len(value.split("/")), len(value)))
        original_prefix, archive_folder = self._prefixes[prefix]
        relative_key = key[len(prefix) :].lstrip("/")
        if not relative_key:
            return None
        current = archive_folder
        actual_parts: list[str] = []
        for part in relative_key.split("/"):
            try:
                child = self._listing(current).get(part.casefold())
            except OSError:
                return None
            if child is None or child.is_symlink():
                return None
            actual_parts.append(child.name)
            current = child
        if not current.is_file() or current.is_symlink():
            return None
        try:
            current.resolve().relative_to(self.root)
        except ValueError as error:
            raise ValueError(f"resolved game path escapes the unpacked root: {game_path}") from error
        archive_relative = archive_folder.relative_to(self.root)
        relative_path = "/".join([*archive_relative.parts, *actual_parts])
        return ResolvedModel(
            source=current.resolve(),
            relative_path=relative_path,
            prefix=original_prefix,
        )


def canonical_path(
    value: str,
    label: str = "game path",
    *,
    suffix: Optional[str] = None,
    lower: bool = True,
    extension: Optional[str] = None,
) -> str:
    """Return a safe relative path with forward slashes and optional case folding."""

    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    normalized = "/".join(relative_parts(value, label))
    if suffix is not None and not normalized.lower().endswith(suffix.lower()):
        raise ValueError(f"{label} must end in {suffix}")
    if extension is not None:
        if not normalized.lower().endswith(extension.lower()):
            raise ValueError(f"{label} must end in {extension}")
        normalized = normalized[: -len(extension)]
    return normalized.lower() if lower else normalized


def canonical_model_path(value: str) -> str:
    return canonical_path(value, "model path", suffix=".p3d")


def game_base_path(value: str, extension: str) -> str:
    return canonical_path(value, suffix=extension, extension=extension)


def source_png_path(value: str) -> str:
    return "source_png/" + game_base_path(value, ".paa") + ".png"


def source_text_path(value: str) -> str:
    return WORK_DIRNAME + "/rvmats/" + game_base_path(value, ".rvmat") + ".txt"


def texture_png_path(value: str, role: str) -> str:
    suffixes = {"base_color": "_bc", "normal": "_n", "specular": "_orm"}
    if role not in suffixes:
        raise ValueError(f"unknown texture role: {role}")
    return "textures/" + game_base_path(value, ".paa") + suffixes[role] + ".png"


def command_prefix(value: str, label: str) -> list[str]:
    """Parse a tool command without losing quoted Windows executable paths."""

    text = str(value)
    if Path(text).is_file():
        return [text]
    if os.name == "nt":
        parts = _windows_command_split(text)
    else:
        try:
            parts = shlex.split(text)
        except ValueError as error:
            raise ValueError(f"invalid {label} command: {error}") from error
    if not parts:
        raise ValueError(f"{label} command is empty")
    executable = parts[0]
    if not Path(executable).is_file() and shutil.which(executable) is None:
        raise ValueError(f"{label} command not found: {executable}")
    return parts


def _strip_windows_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("\"", "'"):
        return value[1:-1]
    return value


def _windows_command_split(text: str) -> list[str]:
    """Use the Windows API when available; retain a testable POSIX fallback."""

    import ctypes
    from ctypes import wintypes

    if not hasattr(ctypes, "WinDLL"):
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
        raise ValueError("could not parse the tool command")
    try:
        return [argv[index] for index in range(argc.value)]
    finally:
        kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _valid_owned_json(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(value, dict) and (
        value.get("schema_version") == 1
        or (path.name == MATERIALS_FILENAME and value.get("schema_version") == 2)
    )


def _atomic_temp_allowed(relative: str, filename: str) -> bool:
    pattern = re.escape(f".{filename}.") + r"[a-z0-9_]{8}\.tmp"
    return "/" not in relative and re.fullmatch(pattern, relative) is not None


def _marker_files(path: Path) -> set[str]:
    if not path.exists():
        return set()
    if not path.is_file() or path.is_symlink():
        raise ValueError("output marker must be a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError("output marker is not valid JSON") from error
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("output marker has an unsupported schema")
    files = value.get("files", [])
    if not isinstance(files, list) or any(not isinstance(item, str) for item in files):
        raise ValueError("output marker files must be a list of names")
    return {item for item in files if "/" not in item and "\\" not in item}


def check_output_dir(
    out_dir: Path,
    unpacked_root: Path,
    *,
    extra_root_files: Sequence[str] = (),
    allow_empty: bool = True,
) -> None:
    """Refuse foreign output files and destinations inside the unpacked tree."""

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
        if allow_empty:
            return
        raise ValueError(f"output directory is empty: {out_dir}")

    marker = out_dir / MARKER_FILENAME
    has_marker = marker.is_file() and not marker.is_symlink()
    owned_names = {
        SURVEY_FILENAME,
        MATERIALS_FILENAME,
        TEXTURES_FILENAME,
        SUMMARY_FILENAME,
        *extra_root_files,
    }
    has_valid_manifest = any(
        _valid_owned_json(out_dir / name)
        for name in owned_names
        if (out_dir / name).exists()
    )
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

    owned_files = owned_names | {MARKER_FILENAME, ".gitkeep"} | _marker_files(marker)
    for path in out_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"output directory contains a symlink: {path}")
        relative = path.relative_to(out_dir).as_posix()
        if path.is_dir():
            if relative in {SURVEY_FILENAME, MATERIALS_FILENAME, TEXTURES_FILENAME}:
                raise ValueError(f"output directory has a file/directory collision: {relative}")
            if (
                relative == "source_png"
                or relative.startswith("source_png/")
                or relative == "textures"
                or relative.startswith("textures/")
                or relative == WORK_DIRNAME
                or relative.startswith(WORK_DIRNAME + "/")
            ):
                continue
            raise ValueError(f"output directory contains an unrecognized folder: {relative}")
        if path.is_file():
            if relative in owned_files:
                allowed = True
            elif relative.startswith("source_png/") or relative.startswith("textures/"):
                allowed = path.suffix.lower() in {".png", ".tmp"}
            elif relative.startswith(WORK_DIRNAME + "/"):
                allowed = path.suffix.lower() in {".txt", ".json", ".tmp"}
            else:
                allowed = any(
                    _atomic_temp_allowed(relative, name)
                    for name in owned_files
                )
            if not allowed:
                raise ValueError(f"output directory contains an unrecognized file: {relative}")
            continue
        raise ValueError(f"output directory contains an unrecognized entry: {relative}")


def write_marker(out_dir: Path, files: Sequence[str] = ()) -> None:
    """Record extra owned root filenames without storing absolute paths."""

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    marker = out_dir / MARKER_FILENAME
    existing = _marker_files(marker) if marker.exists() else set()
    write_json_atomic(
        marker,
        {"schema_version": 1, "files": sorted(existing | set(files))},
    )


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(os.path, "isjunction", lambda _path: False)(path)


def safe_output_path(out_dir: Path, relative: str) -> Path:
    """Return an output path below out_dir, rejecting symlinked folders and files.

    `relative_parts` already refuses absolute paths, drives and `..`, so the path is below
    out_dir by construction. What is left to refuse is a symlink or junction on the way in.
    That is checked by looking at each folder between out_dir and the file, and never by
    resolving paths: on Windows `Path.resolve()` of a folder or file that a parallel convert
    job is creating, replacing or deleting at that moment can return a different spelling
    and fail a containment check ("output path escapes the output directory") for a path
    that is fine.
    """

    parts = relative_parts(relative, "output path")
    if any(":" in part for part in parts):
        # `relative_parts` refuses a drive only at the start of a part; a colon later in a name
        # is an NTFS alternate data stream ("a.png:stream") on Windows.
        raise ValueError("output path contains a colon")
    if symlink_ancestor(out_dir) is not None:
        raise ValueError("output path has a symlinked parent")
    current = Path(out_dir)
    for part in parts[:-1]:
        current = current / part
        if _is_link(current):
            raise ValueError("output path has a symlinked parent")
    path = current / parts[-1]
    if _is_link(path):
        raise ValueError("output path must not be a symlink")
    return path


def _type_matches(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    raise ValueError(f"unsupported JSON Schema type: {expected}")


def validate_json_schema(
    instance: Any,
    schema: dict,
    root: Optional[dict] = None,
    path: str = "$",
) -> None:
    """Validate the JSON Schema subset used by the two shipped A4 schemas."""

    root = schema if root is None else root
    if "$ref" in schema:
        reference = schema["$ref"]
        if not reference.startswith("#/"):
            raise ValueError(f"unsupported schema reference: {reference}")
        target: Any = root
        for part in reference[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        validate_json_schema(instance, target, root, path)
        return
    if "anyOf" in schema:
        errors = []
        for option in schema["anyOf"]:
            try:
                validate_json_schema(instance, option, root, path)
                return
            except (ValueError, KeyError, TypeError) as error:
                errors.append(error)
        raise ValueError(f"{path} does not match any allowed schema: {errors[-1]}")
    if "const" in schema and instance != schema["const"]:
        raise ValueError(f"{path} does not match the required constant")
    if "enum" in schema and instance not in schema["enum"]:
        raise ValueError(f"{path} has an unsupported value")
    expected_type = schema.get("type")
    if expected_type is not None:
        types = expected_type if isinstance(expected_type, list) else [expected_type]
        if not any(_type_matches(instance, item) for item in types):
            raise ValueError(f"{path} has the wrong JSON type")
    if isinstance(instance, dict):
        for name in schema.get("required", []):
            if name not in instance:
                raise ValueError(f"{path}.{name} is required")
        properties = schema.get("properties", {})
        for name, value in instance.items():
            if name in properties:
                validate_json_schema(value, properties[name], root, f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                raise ValueError(f"{path}.{name} is not allowed")
            elif isinstance(schema.get("additionalProperties"), dict):
                validate_json_schema(
                    value,
                    schema["additionalProperties"],
                    root,
                    f"{path}.{name}",
                )
    if isinstance(instance, list):
        if schema.get("uniqueItems"):
            seen: list[Any] = []
            for item in instance:
                if item in seen:
                    raise ValueError(f"{path} contains duplicate items")
                seen.append(item)
        if len(instance) < schema.get("minItems", 0):
            raise ValueError(f"{path} has too few items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            raise ValueError(f"{path} has too many items")
        if "items" in schema:
            for index, value in enumerate(instance):
                validate_json_schema(value, schema["items"], root, f"{path}[{index}]")
    if isinstance(instance, str):
        if len(instance) < schema.get("minLength", 0):
            raise ValueError(f"{path} is too short")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            raise ValueError(f"{path} does not match the required pattern")
    if (
        isinstance(instance, (int, float))
        and not isinstance(instance, bool)
        and "minimum" in schema
        and instance < schema["minimum"]
    ):
        raise ValueError(f"{path} is below the minimum")


def write_validated_json(
    path: Path,
    model: Any,
    *,
    schema_name: Optional[str] = None,
) -> None:
    """Validate a pydantic model and its shipped schema before an atomic write."""

    payload = model.model_dump(mode="json") if hasattr(model, "model_dump") else model

    def compact_map_values(value: Any) -> Any:
        if isinstance(value, dict):
            compacted = {key: compact_map_values(item) for key, item in value.items()}
            if set(compacted) == {"png", "constant"} and (
                (compacted["png"] is None) != (compacted["constant"] is None)
            ):
                return {key: item for key, item in compacted.items() if item is not None}
            return compacted
        if isinstance(value, list):
            return [compact_map_values(item) for item in value]
        return value

    payload = compact_map_values(payload)
    if schema_name is not None:
        schema = json.loads((SCHEMAS_DIR / schema_name).read_text(encoding="utf-8"))
        validate_json_schema(payload, schema)
    write_json_atomic(path, payload)
