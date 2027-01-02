"""Resolve DayZ model paths inside BankRev-style unpacked archives."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from paths import model_key, normalize_model_path, relative_parts


@dataclass(frozen=True)
class ResolvedModel:
    source: Path
    relative_path: str
    prefix: str


def _prefix_key(value: str) -> str:
    path = value.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/")
    if not path:
        raise ValueError("archive prefix must be a non-empty relative folder")
    return "/".join(relative_parts(path, "archive prefix")).casefold()


def _read_prefix(path: Path) -> Optional[str]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            total_characters = 0
            for _line_number, line in enumerate(handle, start=1):
                total_characters += len(line)
                if _line_number > 256 or total_characters > 65536:
                    break
                stripped = line.lstrip("\ufeff").strip()
                if stripped.lower().startswith("prefix="):
                    return stripped.split("=", 1)[1].strip()
    except OSError:
        return None
    return None


class UnpackedResolver:
    """Index archive headers and resolve paths without assuming host casing."""

    def __init__(self, root: Path):
        self.root = Path(root)
        if not self.root.is_dir():
            raise ValueError(f"unpacked root is not a directory: {self.root}")
        self.root = self.root.resolve()
        self._prefixes: dict[str, tuple[str, Path]] = {}
        self._listings: dict[Path, dict[str, Path]] = {}
        self._build_prefix_map()

    def _build_prefix_map(self) -> None:
        for path in sorted(self.root.rglob("*"), key=lambda item: str(item).casefold()):
            if path.is_symlink() or not path.is_file() or path.suffix.casefold() != ".txt":
                continue
            prefix = _read_prefix(path)
            if prefix is None:
                continue
            archive_folder = path.with_suffix("")
            if not archive_folder.is_dir() or archive_folder.is_symlink():
                raise ValueError(f"archive header has no matching folder: {path}")
            key = _prefix_key(prefix)
            if key in self._prefixes:
                raise ValueError(f"duplicate unpacked archive prefix: {prefix}")
            self._prefixes[key] = (prefix, archive_folder.resolve())

    @property
    def prefixes(self) -> dict[str, str]:
        return {key: value[0] for key, value in self._prefixes.items()}

    def _listing(self, folder: Path) -> dict[str, Path]:
        folder = folder.resolve()
        if folder not in self._listings:
            listing: dict[str, Path] = {}
            for child in folder.iterdir():
                key = child.name.casefold()
                if key in listing:
                    raise ValueError(f"ambiguous case-insensitive path in {folder}: {child.name}")
                listing[key] = child
            self._listings[folder] = listing
        return self._listings[folder]

    def resolve(self, model: str) -> Optional[ResolvedModel]:
        """Return a source and root-relative path, or None when it is missing."""

        normalized = normalize_model_path(model)
        key = model_key(normalized)
        matches = [
            prefix
            for prefix in self._prefixes
            if key == prefix or key.startswith(prefix + "/")
        ]
        if not matches:
            return None
        prefix = max(matches, key=lambda value: (len(value.split("/")), len(value)))
        _, archive_folder = self._prefixes[prefix]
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
            raise ValueError(f"resolved model escapes the unpacked root: {model}") from error
        relative_path = "/".join(actual_parts)
        # Include the archive folder in the root-relative source path.
        archive_relative = archive_folder.relative_to(self.root)
        relative_path = "/".join([*archive_relative.parts, *actual_parts])
        return ResolvedModel(
            source=current.resolve(),
            relative_path=relative_path,
            prefix=self._prefixes[prefix][0],
        )


def build_prefix_map(root: Path) -> UnpackedResolver:
    return UnpackedResolver(root)


def resolve_model(root: Path, model: str) -> Optional[ResolvedModel]:
    return UnpackedResolver(root).resolve(model)
