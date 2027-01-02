"""Model-path normalization and deterministic FBX naming."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional


_DRIVE_PATH = re.compile(r"^[A-Za-z]:")


def relative_parts(value: str, label: str = "path") -> tuple[str, ...]:
    """Validate a relative path using both Windows and POSIX separators."""

    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise ValueError(f"{label} contains a NUL character")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PATH.match(normalized):
        raise ValueError(f"{label} must be relative: {value!r}")
    parts = normalized.split("/")
    if any(
        part in ("", ".", "..") or _DRIVE_PATH.match(part)
        for part in parts
    ):
        raise ValueError(f"{label} contains an unsafe component: {value!r}")
    return tuple(parts)


def lexical_absolute(path: Path) -> Path:
    """Make a path absolute without collapsing `..` or resolving symlinks."""

    path = Path(path)
    return path if path.is_absolute() else Path.cwd() / path


def symlink_ancestor(path: Path) -> Optional[Path]:
    """Return the first symlink in a path's lexical component sequence."""

    absolute = lexical_absolute(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        if current.is_symlink():
            return current
    return None


def normalize_model_path(value: str) -> str:
    """Return a relative model path with forward slashes, or raise ValueError."""

    path = "/".join(relative_parts(value, "model path"))
    if not path.lower().endswith(".p3d"):
        raise ValueError(f"model path must end in .p3d: {value!r}")
    return path


def model_key(value: str) -> str:
    """Case- and separator-insensitive identity used by the resolver and cache."""

    return normalize_model_path(value).casefold()


def fbx_relative_path(model: str) -> str:
    """Map a model path to its lower-case, relative FBX output path."""

    path = normalize_model_path(model)
    return "fbx/" + path[:-4].lower() + ".fbx"


def fbx_path_map(models: Iterable[str]) -> dict[str, str]:
    """Return model-to-FBX paths, refusing file and file/directory collisions."""

    result: dict[str, str] = {}
    owners: dict[str, str] = {}
    directories: set[str] = set()
    for model in models:
        relative = fbx_relative_path(model)
        key = relative.casefold()
        if key in owners:
            raise ValueError(
                f"FBX path collision between {owners[key]!r} and {model!r}: {relative}"
            )
        owners[key] = model
        result[model] = relative
        for parent in PurePosixPath(relative).parents:
            parent_name = str(parent)
            if parent_name != ".":
                directories.add(parent_name.casefold())
    for key in directories:
        if key in owners:
            raise ValueError(f"FBX file/directory collision at {key}")
    return result
