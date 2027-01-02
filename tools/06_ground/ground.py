"""Build north-up ground colour or RGBA mask mosaics from complete tile grids."""

from __future__ import annotations

import functools
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

import numpy as np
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

TOOL_VERSION = "1.0.0"
REAL_TILE_SIZE = 512
# Measured on the island: every 512 px tile is 1 px per metre and repeats a 16 px margin of each neighbour on all
# four sides (the last 16 px of a tile equal px 16 to 31 of its eastern neighbour, difference 0.00; the material
# says u = x / 512 + 16 / 512). Only the central 480 px are the tile's own 480 m.
REAL_TILE_MARGIN = 16
REAL_GRID_SIZE = 32
METRES_PER_TILE = 480
ORIENTATIONS = ("none", "flip-v", "flip-h", "flip-vh")
ORIENTATION_STATEMENT = "north-up; column index = east; row 0 = north"
SAMPLE_SEED = 20240517
SAMPLE_TILES = 64
# Measured on the island with the 16 px tile margin cut: the right orientation scores 1.19 and the wrong ones 2.22 to
# 3.32. (Without the cut the right one scored 1.9, because the tiles' repeated margins are not continuous.)
DEFAULT_MAX_SEAM_RATIO = 1.6
MANIFEST_FILENAME = "ground_manifest.json"
MARKER_FILENAME = ".ground_pipeline.json"
OrientationName = Literal["auto", "none", "flip-v", "flip-h", "flip-vh"]
Kind = Literal["satellite", "mask"]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class TileManifestEntry(ContractModel):
    tile: str
    column: int = Field(ge=0)
    row: int = Field(ge=0)
    source: str
    source_size: int = Field(ge=0)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["ok", "failed"]
    message: Optional[str] = None
    png: Optional[str] = None

    @field_validator("tile")
    @classmethod
    def _tile_name(cls, value: str) -> str:
        if re.fullmatch(r"[sm]_[0-9]{3}_[0-9]{3}_l(?:co|ca)", value) is None:
            raise ValueError("invalid ground tile name")
        return value

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        return canonical_path(value, "source file", suffix=".paa", lower=False)

    @field_validator("png")
    @classmethod
    def _png(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = canonical_path(value, "tile PNG", suffix=".png", lower=False)
        if not normalized.startswith("tiles/"):
            raise ValueError("tile PNG must be below tiles/")
        return normalized

    @model_validator(mode="after")
    def _status_fields(self):
        if self.status == "ok":
            if self.png is None or self.message is not None:
                raise ValueError("ok tiles need a PNG and no message")
        elif self.png is not None or not self.message:
            raise ValueError("failed tiles need a message and no PNG")
        return self


class OutputManifestEntry(ContractModel):
    file: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("file")
    @classmethod
    def _filename(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value or not value.endswith(".png"):
            raise ValueError("output file must be a PNG filename")
        return value


class SeamManifestEntry(ContractModel):
    tile_a: str
    tile_b: str
    direction: Literal["horizontal", "vertical"]
    seam: FiniteFloat = Field(ge=0)
    inner: FiniteFloat = Field(ge=0)
    ratio: FiniteFloat = Field(ge=0)


class SeamCheck(ContractModel):
    sample_tiles: int = Field(ge=0)
    sample_seed: int = Field(ge=0)
    max_ratio: FiniteFloat = Field(ge=0)
    sample_score: FiniteFloat = Field(ge=0)
    full_score: FiniteFloat = Field(ge=0)
    worst: list[SeamManifestEntry] = Field(default_factory=list, max_length=10)


class GroundManifest(ContractModel):
    # Version 1 is retained for satellite manifests; mask manifests use version 2.
    schema_version: Literal[1, 2] = 1
    kind: Kind
    tile_size_px: int = Field(ge=2)
    # Pixels cut from each side of every tile before stitching (absent in older manifests: 0).
    tile_margin_px: int = Field(default=0, ge=0)
    tile_grid: list[int] = Field(min_length=2, max_length=2)
    metres_per_tile: int = Field(ge=1)
    world_extent_m: int = Field(ge=1)
    orientation: OrientationName
    orientation_requested: OrientationName
    orientation_scores: dict[str, FiniteFloat] = Field(default_factory=dict)
    orientation_statement: str
    seam_check: Optional[SeamCheck] = None
    resampling: Literal["box"] = "box"
    channels: Optional[Literal["rgb", "rgba_unmodified"]] = None
    tool_version: str = Field(min_length=1)
    status: Literal["ok", "failed"]
    outputs: list[OutputManifestEntry] = Field(default_factory=list)
    tiles: list[TileManifestEntry]
    failures: list[str] = Field(default_factory=list)

    @field_validator("orientation_statement")
    @classmethod
    def _orientation_statement(cls, value: str) -> str:
        if value != ORIENTATION_STATEMENT:
            raise ValueError("incorrect ground orientation statement")
        return value

    @model_validator(mode="after")
    def _contract_consistency(self):
        if len(self.tile_grid) != 2 or any(value < 1 for value in self.tile_grid):
            raise ValueError("tile_grid must contain two positive dimensions")
        if self.tile_grid[0] != self.tile_grid[1]:
            raise ValueError("the ground tile grid must be square")
        grid_size = self.tile_grid[0]
        if self.world_extent_m != grid_size * self.metres_per_tile:
            raise ValueError("world extent does not match the tile grid")
        expected_cells = {(column, row) for column in range(grid_size) for row in range(grid_size)}
        actual_cells = {(entry.column, entry.row) for entry in self.tiles}
        if len(self.tiles) != grid_size * grid_size or actual_cells != expected_cells:
            raise ValueError("ground manifest does not contain the complete tile grid")
        if len({entry.tile for entry in self.tiles}) != len(self.tiles):
            raise ValueError("ground manifest contains duplicate tile names")
        if self.status == "ok":
            if self.orientation == "auto":
                raise ValueError("a successful mosaic needs a chosen orientation")
            if self.kind == "satellite":
                if self.seam_check is None:
                    raise ValueError("a successful satellite mosaic needs a seam check")
                if set(self.orientation_scores) != set(ORIENTATIONS):
                    raise ValueError("a successful satellite mosaic needs all four orientation scores")
                if self.channels not in (None, "rgb"):
                    raise ValueError("satellite mosaics contain RGB channels")
            else:
                if self.orientation_requested == "auto" or self.orientation == "auto":
                    raise ValueError("mask mosaics need an explicit orientation")
                if self.seam_check is not None or self.orientation_scores:
                    raise ValueError("mask mosaics do not have a seam check")
                if self.channels != "rgba_unmodified" or self.schema_version != 2:
                    raise ValueError("mask manifests must declare unmodified RGBA channels")
            if self.tile_size_px - 2 * self.tile_margin_px < 2:
                raise ValueError("the tile margin leaves less than 2 pixels of each tile")
            if len(self.outputs) != 3 or self.failures:
                raise ValueError("a successful mosaic needs three outputs and no failures")
            if any(entry.status != "ok" for entry in self.tiles):
                raise ValueError("a successful mosaic cannot contain failed tiles")
        else:
            if self.outputs or not self.failures:
                raise ValueError("a failed manifest needs no outputs and at least one failure")
            if self.kind == "mask" and self.channels != "rgba_unmodified":
                raise ValueError("mask manifests must declare unmodified RGBA channels")
        return self


@dataclass
class Tile:
    column: int
    row: int
    name: str
    source: str
    source_path: Path
    source_size: int = 0
    source_sha256: str = ""
    status: str = "pending"
    message: Optional[str] = None
    png: Optional[str] = None

    @property
    def key(self) -> tuple[int, int]:
        return (self.column, self.row)


@dataclass
class EdgeData:
    left: np.ndarray
    right: np.ndarray
    top: np.ndarray
    bottom: np.ndarray
    inner_left: float
    inner_right: float
    inner_top: float
    inner_bottom: float


def _validate_dimensions(
    tile_size: int, grid_size: int, metres_per_tile: int, tile_margin: int = 0
) -> None:
    for label, value in (
        ("tile size", tile_size),
        ("grid size", grid_size),
        ("metres per tile", metres_per_tile),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label} must be a positive integer")
    if tile_size < 2:
        raise ValueError("tile size must be at least 2 pixels for seam checks")
    if grid_size > 999:
        raise ValueError("grid size cannot exceed the three-digit tile naming scheme")
    if isinstance(tile_margin, bool) or not isinstance(tile_margin, int) or tile_margin < 0:
        raise ValueError("tile margin must be a non-negative integer")
    if tile_size - 2 * tile_margin < 2:
        raise ValueError("the tile margin leaves less than 2 pixels of each tile")
    if grid_size * (tile_size - 2 * tile_margin) < 4:
        raise ValueError("the mosaic must be at least 4 pixels wide")


def _tile_name(kind: str, column: int, row: int) -> str:
    prefix, suffix = ("s", "lco") if kind == "satellite" else ("m", "lca")
    return f"{prefix}_{column:03d}_{row:03d}_{suffix}"


def tile_png_relative(tile: Tile) -> str:
    return f"tiles/{tile.name}.png"


def output_filenames(full_size: int, kind: Kind = "satellite") -> list[str]:
    stem = "ground_color" if kind == "satellite" else "ground_mask"
    return [
        f"{stem}_{full_size}.png",
        f"{stem}_{full_size // 2}.png",
        f"{stem}_{full_size // 4}.png",
    ]


def checked_output_path(out_dir: Path, relative: str) -> Path:
    """Apply the A4 output-path safety check to a ground output."""

    return safe_output_path(Path(out_dir), relative)


def discover_tiles(
    layers_dir: Path,
    kind: Kind = "satellite",
    grid_size: int = REAL_GRID_SIZE,
) -> list[Tile]:
    """Find exactly one case-insensitively named file for every grid cell."""

    if kind not in ("satellite", "mask"):
        raise ValueError(f"unknown ground tile kind: {kind}")
    if isinstance(grid_size, bool) or not isinstance(grid_size, int) or grid_size <= 0:
        raise ValueError("grid size must be a positive integer")
    if grid_size > 999:
        raise ValueError("grid size cannot exceed the three-digit tile naming scheme")
    root = Path(layers_dir)
    if not root.is_dir():
        raise ValueError(f"layers directory is not a directory: {root}")
    prefix, suffix = ("s", "lco") if kind == "satellite" else ("m", "lca")
    pattern = re.compile(
        rf"^{prefix}_([0-9]{{3}})_([0-9]{{3}})_{suffix}\.paa$",
        re.IGNORECASE,
    )
    found: dict[tuple[int, int], Tile] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        match = pattern.fullmatch(path.name)
        if match is None:
            continue
        if path.is_symlink():
            raise ValueError(f"ground tile must not be a symlink: {path.name}")
        column, row = (int(value) for value in match.groups())
        name = _tile_name(kind, column, row)
        if column >= grid_size or row >= grid_size:
            raise ValueError(f"ground tile index is outside the grid: {path.name}")
        source = path.relative_to(root).as_posix()
        key = (column, row)
        if key in found:
            raise ValueError(
                f"duplicate {kind} tile {name}: {found[key].source} and {source}"
            )
        found[key] = Tile(
            column=column,
            row=row,
            name=name,
            source=source,
            source_path=path,
        )
    missing = [
        _tile_name(kind, column, row)
        for column in range(grid_size)
        for row in range(grid_size)
        if (column, row) not in found
    ]
    if missing:
        raise ValueError(f"missing {kind} tiles: {', '.join(missing)}")
    return sorted(found.values(), key=lambda tile: (tile.column, tile.row))


def _fingerprint(tile: Tile) -> None:
    try:
        tile.source_size = tile.source_path.stat().st_size
        tile.source_sha256 = sha256_file(tile.source_path)
    except OSError as error:
        raise ValueError(
            f"could not fingerprint ground tile {tile.name}: {type(error).__name__}"
        ) from error


def valid_tile_png(
    path: Path, tile_size: int = REAL_TILE_SIZE, kind: Kind = "satellite"
) -> bool:
    """Return whether a path is a regular, valid PNG of the expected kind and size."""

    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with Image.open(path) as image:
            if image.format != "PNG" or image.size != (tile_size, tile_size):
                return False
            if kind == "mask" and image.mode != "RGBA":
                return False
            image.verify()
        return True
    except Exception:
        return False


def apply_orientation(image: Image.Image, orientation: str) -> Image.Image:
    """Return a tile transformed by one of the four seam-check candidates."""

    if orientation == "none":
        return image.copy()
    if orientation == "flip-v":
        return image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if orientation == "flip-h":
        return image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if orientation == "flip-vh":
        return image.transpose(Image.Transpose.ROTATE_180)
    raise ValueError(f"unknown orientation: {orientation}")


def _mean_abs(first: np.ndarray, second: np.ndarray) -> float:
    return float(np.abs(first.astype(np.int16) - second.astype(np.int16)).mean())


def _extract_edges(image: Image.Image) -> EdgeData:
    with image.convert("RGB") as rgb:
        pixels = np.asarray(rgb, dtype=np.uint8)
        return EdgeData(
            left=pixels[:, 0, :].copy(),
            right=pixels[:, -1, :].copy(),
            top=pixels[0, :, :].copy(),
            bottom=pixels[-1, :, :].copy(),
            inner_left=_mean_abs(pixels[:, 1, :], pixels[:, 0, :]),
            inner_right=_mean_abs(pixels[:, -1, :], pixels[:, -2, :]),
            inner_top=_mean_abs(pixels[1, :, :], pixels[0, :, :]),
            inner_bottom=_mean_abs(pixels[-1, :, :], pixels[-2, :, :]),
        )


def _orient_edges(data: EdgeData, orientation: str) -> EdgeData:
    """Transform edge measurements without decoding a tile four times."""

    if orientation == "none":
        return data
    if orientation == "flip-v":
        return EdgeData(
            left=data.left[::-1].copy(),
            right=data.right[::-1].copy(),
            top=data.bottom.copy(),
            bottom=data.top.copy(),
            inner_left=data.inner_left,
            inner_right=data.inner_right,
            inner_top=data.inner_bottom,
            inner_bottom=data.inner_top,
        )
    if orientation == "flip-h":
        return EdgeData(
            left=data.right.copy(),
            right=data.left.copy(),
            top=data.top[::-1].copy(),
            bottom=data.bottom[::-1].copy(),
            inner_left=data.inner_right,
            inner_right=data.inner_left,
            inner_top=data.inner_top,
            inner_bottom=data.inner_bottom,
        )
    if orientation == "flip-vh":
        return EdgeData(
            left=data.right[::-1].copy(),
            right=data.left[::-1].copy(),
            top=data.bottom[::-1].copy(),
            bottom=data.top[::-1].copy(),
            inner_left=data.inner_right,
            inner_right=data.inner_left,
            inner_top=data.inner_bottom,
            inner_bottom=data.inner_top,
        )
    raise ValueError(f"unknown orientation: {orientation}")


def _sample_seams(
    tiles: Sequence[Tile], grid_size: int
) -> tuple[list[tuple[str, tuple[int, int], tuple[int, int]]], int]:
    """Choose a fixed sample and all internal seams touching its tiles."""

    by_key = {tile.key: tile for tile in tiles}
    anchors = random.Random(SAMPLE_SEED).sample(
        list(tiles), min(SAMPLE_TILES, len(tiles))
    )
    pairs: set[tuple[str, tuple[int, int], tuple[int, int]]] = set()
    for anchor in anchors:
        for direction, dc, dr in (
            ("horizontal", 1, 0),
            ("horizontal", -1, 0),
            ("vertical", 0, 1),
            ("vertical", 0, -1),
        ):
            other_key = (anchor.column + dc, anchor.row + dr)
            if other_key not in by_key:
                continue
            if direction == "horizontal":
                first, second = (
                    (anchor.key, other_key) if dc == 1 else (other_key, anchor.key)
                )
            else:
                first, second = (
                    (anchor.key, other_key) if dr == 1 else (other_key, anchor.key)
                )
            pairs.add((direction, first, second))
    ordered = sorted(
        pairs,
        key=lambda pair: (pair[0], pair[1], pair[2]),
    )
    return ordered, len(anchors)


def _all_seams(grid_size: int) -> list[tuple[str, tuple[int, int], tuple[int, int]]]:
    pairs: list[tuple[str, tuple[int, int], tuple[int, int]]] = []
    for row in range(grid_size):
        for column in range(grid_size):
            if column + 1 < grid_size:
                pairs.append(("horizontal", (column, row), (column + 1, row)))
            if row + 1 < grid_size:
                pairs.append(("vertical", (column, row), (column, row + 1)))
    return pairs


def _score_seams(
    pairs: Sequence[tuple[str, tuple[int, int], tuple[int, int]]],
    base_edges: dict[tuple[int, int], EdgeData],
    tiles_by_key: dict[tuple[int, int], Tile],
    orientation: str,
) -> tuple[float, list[dict[str, Any]]]:
    oriented_cache: dict[tuple[int, int], EdgeData] = {}

    def oriented(key: tuple[int, int]) -> EdgeData:
        if key not in oriented_cache:
            oriented_cache[key] = _orient_edges(base_edges[key], orientation)
        return oriented_cache[key]

    ratios: list[float] = []
    details: list[dict[str, Any]] = []
    for direction, first_key, second_key in pairs:
        first = oriented(first_key)
        second = oriented(second_key)
        if direction == "horizontal":
            seam = _mean_abs(first.right, second.left)
            inner = (first.inner_right + second.inner_left) / 2.0
        else:
            seam = _mean_abs(first.bottom, second.top)
            inner = (first.inner_bottom + second.inner_top) / 2.0
        ratio = seam / max(inner, 1.0)
        ratios.append(ratio)
        details.append(
            {
                "tile_a": tiles_by_key[first_key].name,
                "tile_b": tiles_by_key[second_key].name,
                "direction": direction,
                "seam": seam,
                "inner": inner,
                "ratio": ratio,
            }
        )
    score = sum(ratios) / len(ratios) if ratios else 0.0
    details.sort(
        key=lambda item: (
            -item["ratio"],
            item["direction"],
            item["tile_a"],
            item["tile_b"],
        )
    )
    return score, details[:10]


def _round_seam_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "tile_a": entry["tile_a"],
        "tile_b": entry["tile_b"],
        "direction": entry["direction"],
        "seam": round(entry["seam"], 6),
        "inner": round(entry["inner"], 6),
        "ratio": round(entry["ratio"], 6),
    }


def _crop_margin(image: Image.Image, margin: int) -> Image.Image:
    """The tile without the margin it shares with its neighbours."""

    if margin == 0:
        return image
    return image.crop((margin, margin, image.width - margin, image.height - margin))


def _collect_base_edges(
    tiles: Sequence[Tile], out_dir: Path, tile_size: int, tile_margin: int = 0
) -> tuple[dict[tuple[int, int], EdgeData], list[str]]:
    edges: dict[tuple[int, int], EdgeData] = {}
    failures: list[str] = []
    for tile in tiles:
        path = checked_output_path(out_dir, tile_png_relative(tile))
        try:
            with Image.open(path) as image:
                if image.format != "PNG" or image.size != (tile_size, tile_size):
                    raise ValueError("wrong PNG format or dimensions")
                edges[tile.key] = _extract_edges(_crop_margin(image, tile_margin))
            tile.status = "ok"
            tile.message = None
            tile.png = tile_png_relative(tile)
        except Exception as error:  # a bad cache file is a per-tile conversion failure
            tile.status = "failed"
            tile.message = f"converted tile is not a valid {tile_size} x {tile_size} PNG"
            tile.png = None
            failures.append(f"{tile.name}: {tile.message} ({type(error).__name__})")
    return edges, failures


def _marker_files(path: Path) -> Optional[set[str]]:
    if path.is_symlink():
        raise ValueError("ground output marker must not be a symlink")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("ground output marker must be a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError("ground output marker is not valid JSON") from error
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or not isinstance(value.get("files"), list)
        or any(not isinstance(item, str) for item in value["files"])
    ):
        raise ValueError("ground output marker has an unsupported schema")
    return set(value["files"])


def _manifest_files(path: Path) -> Optional[set[str]]:
    if path.is_symlink():
        raise ValueError("ground manifest must not be a symlink")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("ground manifest must be a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(value, dict) or value.get("schema_version") not in {1, 2}:
        return None
    files: set[str] = set()
    outputs = value.get("outputs", [])
    tiles = value.get("tiles", [])
    if isinstance(outputs, list):
        files.update(item.get("file") for item in outputs if isinstance(item, dict))
    if isinstance(tiles, list):
        files.update(item.get("png") for item in tiles if isinstance(item, dict))
    return {item for item in files if isinstance(item, str)}


def _check_output_dir(out_dir: Path, root_files: Sequence[str]) -> None:
    """Refuse foreign files before any output is replaced."""

    out_dir = Path(out_dir)
    if out_dir.is_symlink():
        raise ValueError("ground output directory must not be a symlink")
    checked_output_path(out_dir, MANIFEST_FILENAME)
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError("ground output must be a directory")
    if not out_dir.exists():
        return
    entries = list(out_dir.iterdir())
    if not entries or all(
        path.name == ".gitkeep" and path.is_file() and not path.is_symlink()
        for path in entries
    ):
        return
    owned = _marker_files(out_dir / MARKER_FILENAME)
    manifest_owned = _manifest_files(out_dir / MANIFEST_FILENAME)
    if manifest_owned is not None:
        owned = (owned or set()) | manifest_owned
    if owned is None:
        raise ValueError(f"refusing to overwrite unrecognized ground output directory: {out_dir}")
    known = set(root_files) | {MANIFEST_FILENAME, MARKER_FILENAME, ".gitkeep"}
    for path in out_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"ground output contains a symlink: {path.name}")
        relative = path.relative_to(out_dir).as_posix()
        if path.is_dir():
            if relative == "tiles" or relative.startswith("tiles/"):
                continue
            raise ValueError(f"ground output contains an unrecognized folder: {relative}")
        if not path.is_file():
            raise ValueError(f"ground output contains an unrecognized entry: {relative}")
        if relative in owned or relative in known:
            continue
        if relative.startswith("tiles/") and path.suffix.lower() in {".png", ".tmp"}:
            # Only temporary files are allowed here; real tile files are in `owned`.
            if path.name.startswith(".") and path.suffix.lower() in {".png", ".tmp"}:
                continue
            raise ValueError(f"ground output contains an unrecognized tile file: {relative}")
        if path.name.startswith(".") and path.suffix.lower() in {".png", ".tmp"}:
            continue
        raise ValueError(f"ground output contains an unrecognized file: {relative}")


def _load_previous_manifest(out_dir: Path) -> Optional[GroundManifest]:
    path = Path(out_dir) / MANIFEST_FILENAME
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise ValueError("existing ground manifest must be a regular file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return GroundManifest.model_validate(payload)
    except Exception as error:
        raise ValueError("existing ground manifest is invalid") from error


def _cache_hit(
    tile: Tile,
    previous: Optional[GroundManifest],
    out_dir: Path,
    tile_size: int,
    force: bool,
    kind: Kind = "satellite",
) -> bool:
    if force or previous is None or previous.tool_version != TOOL_VERSION:
        return False
    if previous.kind != kind:
        return False
    old = next((entry for entry in previous.tiles if entry.tile == tile.name), None)
    if old is None or old.status != "ok":
        return False
    if (
        old.source_size != tile.source_size
        or old.source_sha256 != tile.source_sha256
        or old.png != tile_png_relative(tile)
    ):
        return False
    path = checked_output_path(out_dir, tile_png_relative(tile))
    return valid_tile_png(path, tile_size, kind)


def _convert_tile(
    tile: Tile,
    prefix: Sequence[str],
    out_dir: Path,
    tile_size: int,
    kind: Kind = "satellite",
) -> tuple[str, Optional[str]]:
    relative = tile_png_relative(tile)
    destination = checked_output_path(out_dir, relative)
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
                [ *prefix, str(tile.source_path), str(temporary) ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            return_code = completed.returncode
        except OSError as error:
            return "failed", f"could not start ImageToPAA: {type(error).__name__}"
        if temporary.is_file() and valid_tile_png(temporary, tile_size, kind):
            os.replace(temporary, destination)
            return "ok", None
        if return_code:
            return "failed", f"ImageToPAA exited with code {return_code}; invalid output"
        return "failed", f"ImageToPAA produced no valid {tile_size} x {tile_size} PNG"
    finally:
        if temporary.exists():
            temporary.unlink()


def _prepare_output(
    out_dir: Path, tiles: Sequence[Tile], root_files: Sequence[str]
) -> None:
    _check_output_dir(out_dir, root_files)
    out_dir.mkdir(parents=True, exist_ok=True)
    checked_output_path(out_dir, "tiles").mkdir(parents=True, exist_ok=True)
    files = sorted(
        {
            MANIFEST_FILENAME,
            *root_files,
            *(tile_png_relative(tile) for tile in tiles),
        }
    )
    marker = checked_output_path(out_dir, MARKER_FILENAME)
    write_json_atomic(marker, {"schema_version": 1, "files": files})


def _tile_entry(tile: Tile) -> TileManifestEntry:
    return TileManifestEntry(
        tile=tile.name,
        column=tile.column,
        row=tile.row,
        source=tile.source,
        source_size=tile.source_size,
        source_sha256=tile.source_sha256,
        status=tile.status,
        message=tile.message,
        png=tile.png if tile.status == "ok" else None,
    )


def _make_manifest(
    *,
    kind: Kind,
    tile_size: int,
    tile_margin: int = 0,
    grid_size: int,
    metres_per_tile: int,
    requested: OrientationName,
    chosen: OrientationName,
    scores: dict[str, float],
    seam_check: Optional[SeamCheck],
    outputs: Sequence[OutputManifestEntry],
    tiles: Sequence[Tile],
    status: Literal["ok", "failed"],
    failures: Sequence[str],
) -> GroundManifest:
    return GroundManifest(
        schema_version=2 if kind == "mask" else 1,
        kind=kind,
        tile_size_px=tile_size,
        tile_margin_px=tile_margin,
        tile_grid=[grid_size, grid_size],
        metres_per_tile=metres_per_tile,
        world_extent_m=grid_size * metres_per_tile,
        orientation=chosen,
        orientation_requested=requested,
        orientation_scores={name: round(scores[name], 6) for name in scores},
        orientation_statement=ORIENTATION_STATEMENT,
        seam_check=seam_check,
        channels="rgba_unmodified" if kind == "mask" else None,
        tool_version=TOOL_VERSION,
        status=status,
        outputs=list(outputs),
        tiles=[_tile_entry(tile) for tile in tiles],
        failures=list(failures),
    )


def _write_manifest(out_dir: Path, manifest: GroundManifest) -> None:
    payload = manifest.model_dump(mode="json")
    if manifest.channels is None:
        # Keep satellite manifests byte-compatible with the A9 contract.
        payload.pop("channels")
    schema_path = _HERE.parent / "schemas" / "ground_manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validate_json_schema(payload, schema)
    destination = checked_output_path(out_dir, MANIFEST_FILENAME)
    write_json_atomic(destination, payload)


def _atomic_save_image(image: Image.Image, out_dir: Path, relative: str) -> None:
    destination = checked_output_path(out_dir, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".png", dir=str(destination.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    try:
        image.save(temporary, format="PNG")
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def _check_full_mosaic(
    path: Path, expected_size: int, expected_mode: str = "RGB"
) -> None:
    old_limit = Image.MAX_IMAGE_PIXELS
    # This is the only reopen of the full-size mosaic.  Its 236 million pixels
    # (15,360 squared)
    # exceed Pillow's default warning limit, so disable that limit for this file
    # deliberately and restore the process setting immediately afterwards.
    # An RGBA mask is about 944 MB rather than the RGB satellite image's 708 MB.
    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(path) as image:
            if image.format != "PNG" or image.mode != expected_mode or image.size != (
                expected_size,
                expected_size,
            ):
                raise ValueError("full mosaic failed its PNG readback check")
            image.verify()
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit


def _output_entry(out_dir: Path, relative: str, size: int) -> OutputManifestEntry:
    path = checked_output_path(out_dir, relative)
    return OutputManifestEntry(
        file=relative,
        width=size,
        height=size,
        bytes=path.stat().st_size,
        sha256=sha256_file(path),
    )


def _build_outputs(
    tiles: Sequence[Tile],
    out_dir: Path,
    tile_size: int,
    grid_size: int,
    orientation: str,
    tile_margin: int = 0,
) -> list[OutputManifestEntry]:
    kept = tile_size - 2 * tile_margin
    full_size = kept * grid_size
    mosaic = Image.new("RGB", (full_size, full_size))
    full_relative = output_filenames(full_size)[0]
    try:
        for tile in sorted(tiles, key=lambda item: (item.row, item.column)):
            path = checked_output_path(out_dir, tile_png_relative(tile))
            with Image.open(path) as source:
                if source.size != (tile_size, tile_size):
                    raise ValueError(f"converted tile has wrong dimensions: {tile.name}")
                with source.convert("RGB") as rgb:
                    oriented = _crop_margin(apply_orientation(rgb, orientation), tile_margin)
                    try:
                        mosaic.paste(
                            oriented,
                            (tile.column * kept, tile.row * kept),
                        )
                    finally:
                        oriented.close()
        _atomic_save_image(mosaic, out_dir, full_relative)
        _check_full_mosaic(checked_output_path(out_dir, full_relative), full_size)
        half_size = full_size // 2
        half = mosaic.resize((half_size, half_size), Image.Resampling.BOX)
    finally:
        mosaic.close()
    half_relative = output_filenames(full_size)[1]
    try:
        _atomic_save_image(half, out_dir, half_relative)
        quarter_size = full_size // 4
        quarter = half.resize((quarter_size, quarter_size), Image.Resampling.BOX)
    finally:
        half.close()
    quarter_relative = output_filenames(full_size)[2]
    try:
        _atomic_save_image(quarter, out_dir, quarter_relative)
    finally:
        quarter.close()
    return [
        _output_entry(out_dir, full_relative, full_size),
        _output_entry(out_dir, half_relative, half_size),
        _output_entry(out_dir, quarter_relative, quarter_size),
    ]


def _build_mask_outputs(
    tiles: Sequence[Tile],
    out_dir: Path,
    tile_size: int,
    grid_size: int,
    orientation: str,
    tile_margin: int = 0,
) -> list[OutputManifestEntry]:
    """Assemble RGBA masks without converting or premultiplying any channel."""

    kept = tile_size - 2 * tile_margin
    full_size = kept * grid_size
    filenames = output_filenames(full_size, "mask")
    mosaic = Image.new("RGBA", (full_size, full_size))
    try:
        for tile in sorted(tiles, key=lambda item: (item.row, item.column)):
            path = checked_output_path(out_dir, tile_png_relative(tile))
            with Image.open(path) as source:
                if source.size != (tile_size, tile_size) or source.mode != "RGBA":
                    raise ValueError(f"converted mask has wrong format: {tile.name}")
                oriented = _crop_margin(apply_orientation(source, orientation), tile_margin)
                try:
                    mosaic.paste(
                        oriented,
                        (tile.column * kept, tile.row * kept),
                    )
                finally:
                    oriented.close()
        _atomic_save_image(mosaic, out_dir, filenames[0])
        _check_full_mosaic(
            checked_output_path(out_dir, filenames[0]), full_size, "RGBA"
        )
        half_size = full_size // 2
        half = _box_resize_rgba_channels(mosaic, half_size)
    finally:
        mosaic.close()
    try:
        _atomic_save_image(half, out_dir, filenames[1])
        quarter_size = full_size // 4
        quarter = _box_resize_rgba_channels(half, quarter_size)
    finally:
        half.close()
    try:
        _atomic_save_image(quarter, out_dir, filenames[2])
    finally:
        quarter.close()
    return [
        _output_entry(out_dir, filenames[0], full_size),
        _output_entry(out_dir, filenames[1], half_size),
        _output_entry(out_dir, filenames[2], quarter_size),
    ]


def _box_resize_rgba_channels(image: Image.Image, size: int) -> Image.Image:
    """Box-downscale an RGBA image one channel at a time.

    ``Image.resize`` on an RGBA image premultiplies the colour by the alpha first, which would change
    the mask's R, G and B wherever alpha is below 255. The mask channels are unrelated weights, so each
    one is resized on its own as a plain greyscale image.
    """

    resized = []
    for channel in image.split():
        try:
            resized.append(channel.resize((size, size), Image.Resampling.BOX))
        finally:
            channel.close()
    try:
        return Image.merge("RGBA", resized)
    finally:
        for channel in resized:
            channel.close()


def run_resample(source: Path, destination: Path, size: int, *, force: bool = False) -> dict[str, Any]:
    """Resize a square mosaic to a power-of-two side (Lanczos), for Unreal.

    The full mosaic is 15,360 px (1 px per metre) and its halves 7,680 and 3,840 are not powers of two; the
    engine only accepts virtual textures and full mip chains at power-of-two sizes.
    """

    source = Path(source)
    destination = Path(destination)
    if isinstance(size, bool) or not isinstance(size, int) or size < 2 or size & (size - 1):
        raise ValueError("size must be a power of two")
    if source.resolve() == destination.resolve():
        raise ValueError("the output must not be the input file")
    if destination.exists() and not force:
        raise ValueError(f"{destination} exists; use --force to replace it")
    if not source.is_file():
        raise ValueError(f"not a file: {source}")
    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(source) as image:
            if image.format != "PNG" or image.width != image.height:
                raise ValueError("the input must be a square PNG")
            original = image.width
            resized = image.resize((size, size), Image.Resampling.LANCZOS)
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit
    try:
        _atomic_save_image(resized, destination.parent, destination.name)
    finally:
        resized.close()
    return {
        "exit_code": 0,
        "command": "resample",
        "input": str(source),
        "input_size": original,
        "output": str(destination),
        "output_size": size,
    }


def _report(
    *,
    exit_code: int,
    dry_run: bool,
    kind: Kind,
    tile_count: int,
    cached: int,
    to_convert: int,
    orientation: OrientationName,
    scores: Optional[dict[str, float]] = None,
    seam_score: Optional[float] = None,
    outputs: Sequence[str] = (),
    failures: Sequence[str] = (),
    manifest: Optional[str] = None,
    commands: Sequence[Sequence[str]] = (),
) -> dict[str, Any]:
    return {
        "exit_code": exit_code,
        "dry_run": dry_run,
        "kind": kind,
        "tile_count": tile_count,
        "cached": cached,
        "to_convert": to_convert,
        "orientation": orientation,
        "orientation_scores": scores or {},
        "seam_score": seam_score,
        "outputs": list(outputs),
        "failures": list(failures),
        "manifest": manifest,
        "commands": [list(command) for command in commands],
    }


def run_mosaic(
    layers_dir: Path,
    out_dir: Path,
    imagetopaa_cmd: str,
    *,
    kind: Kind = "satellite",
    orientation: OrientationName = "auto",
    jobs: int = 4,
    force: bool = False,
    dry_run: bool = False,
    max_seam_ratio: float = DEFAULT_MAX_SEAM_RATIO,
    tile_size: int = REAL_TILE_SIZE,
    grid_size: int = REAL_GRID_SIZE,
    metres_per_tile: int = METRES_PER_TILE,
    tile_margin: Optional[int] = None,
) -> dict[str, Any]:
    """Convert, check and assemble one complete ground tile grid.

    ``tile_margin`` pixels are cut from every side of every tile before stitching (the real tiles carry a
    16 px margin copied from their neighbours, see REAL_TILE_MARGIN). None means the real margin for real
    512 px tiles and 0 for any other tile size, so direct calls and the CLI agree.
    """

    if tile_margin is None:
        tile_margin = REAL_TILE_MARGIN if tile_size == REAL_TILE_SIZE else 0
    _validate_dimensions(tile_size, grid_size, metres_per_tile, tile_margin)
    make_manifest = functools.partial(_make_manifest, tile_margin=tile_margin)
    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs <= 0:
        raise ValueError("jobs must be a positive integer")
    if orientation not in ("auto", *ORIENTATIONS):
        raise ValueError(f"unknown orientation: {orientation}")
    if kind == "mask" and orientation == "auto":
        raise ValueError("mask mosaics require an explicit orientation, not auto")
    if not isinstance(max_seam_ratio, (int, float)) or isinstance(max_seam_ratio, bool):
        raise ValueError("max seam ratio must be a finite non-negative number")
    if not math.isfinite(max_seam_ratio) or max_seam_ratio < 0:
        raise ValueError("max seam ratio must be a finite non-negative number")
    out_dir = Path(out_dir)
    full_size = (tile_size - 2 * tile_margin) * grid_size
    root_files = output_filenames(full_size, kind)
    prefix = command_prefix(imagetopaa_cmd, "ImageToPAA")
    tiles = discover_tiles(layers_dir, kind, grid_size)
    for tile in tiles:
        _fingerprint(tile)
    _check_output_dir(out_dir, root_files)
    previous = _load_previous_manifest(out_dir)
    if previous is not None and (
        previous.kind != kind
        or previous.tile_size_px != tile_size
        or previous.tile_margin_px != tile_margin
        or previous.tile_grid != [grid_size, grid_size]
        or previous.metres_per_tile != metres_per_tile
        or previous.world_extent_m != grid_size * metres_per_tile
    ):
        raise ValueError(
            "existing ground manifest describes different inputs (kind, tile size, tile margin or grid): "
            "write to a new output directory"
        )

    cached = 0
    pending: list[Tile] = []
    for tile in tiles:
        if _cache_hit(tile, previous, out_dir, tile_size, force, kind):
            tile.status = "ok"
            tile.message = None
            tile.png = tile_png_relative(tile)
            cached += 1
        else:
            pending.append(tile)
    commands = [
        [
            *prefix,
            str(tile.source_path),
            str(checked_output_path(out_dir, tile_png_relative(tile))),
        ]
        for tile in pending
    ]
    if dry_run:
        return _report(
            exit_code=0,
            dry_run=True,
            kind=kind,
            tile_count=len(tiles),
            cached=cached,
            to_convert=len(pending),
            orientation=orientation,
            outputs=root_files,
            commands=commands,
        )

    _prepare_output(out_dir, tiles, root_files)
    if pending:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(
                pool.map(
                    lambda tile: _convert_tile(tile, prefix, out_dir, tile_size, kind),
                    pending,
                )
            )
        for tile, (status, message) in zip(pending, results):
            tile.status = status
            tile.message = message
            tile.png = tile_png_relative(tile) if status == "ok" else None
    failed = [tile for tile in tiles if tile.status != "ok"]
    if failed:
        failures = [f"{tile.name}: {tile.message or 'conversion failed'}" for tile in failed]
        manifest = make_manifest(
            kind=kind,
            tile_size=tile_size,
            grid_size=grid_size,
            metres_per_tile=metres_per_tile,
            requested=orientation,
            chosen=orientation,
            scores={},
            seam_check=None,
            outputs=[],
            tiles=tiles,
            status="failed",
            failures=failures,
        )
        _write_manifest(out_dir, manifest)
        return _report(
            exit_code=1,
            dry_run=False,
            kind=kind,
            tile_count=len(tiles),
            cached=cached,
            to_convert=len(pending),
            orientation=orientation,
            failures=failures,
            manifest=MANIFEST_FILENAME,
        )

    if kind == "mask":
        invalid_masks: list[str] = []
        for tile in tiles:
            path = checked_output_path(out_dir, tile_png_relative(tile))
            if not valid_tile_png(path, tile_size, "mask"):
                tile.status = "failed"
                tile.message = f"converted mask is not a valid {tile_size} x {tile_size} RGBA PNG"
                tile.png = None
                invalid_masks.append(f"{tile.name}: {tile.message}")
        if invalid_masks:
            manifest = make_manifest(
                kind=kind,
                tile_size=tile_size,
                grid_size=grid_size,
                metres_per_tile=metres_per_tile,
                requested=orientation,
                chosen=orientation,
                scores={},
                seam_check=None,
                outputs=[],
                tiles=tiles,
                status="failed",
                failures=invalid_masks,
            )
            _write_manifest(out_dir, manifest)
            return _report(
                exit_code=1,
                dry_run=False,
                kind=kind,
                tile_count=len(tiles),
                cached=cached,
                to_convert=len(pending),
                orientation=orientation,
                failures=invalid_masks,
                manifest=MANIFEST_FILENAME,
            )
        outputs = _build_mask_outputs(
            tiles, out_dir, tile_size, grid_size, orientation, tile_margin
        )
        manifest = make_manifest(
            kind=kind,
            tile_size=tile_size,
            grid_size=grid_size,
            metres_per_tile=metres_per_tile,
            requested=orientation,
            chosen=orientation,
            scores={},
            seam_check=None,
            outputs=outputs,
            tiles=tiles,
            status="ok",
            failures=[],
        )
        _write_manifest(out_dir, manifest)
        return _report(
            exit_code=0,
            dry_run=False,
            kind=kind,
            tile_count=len(tiles),
            cached=cached,
            to_convert=len(pending),
            orientation=orientation,
            outputs=[entry.file for entry in outputs],
            manifest=MANIFEST_FILENAME,
        )

    base_edges, edge_failures = _collect_base_edges(
        tiles, out_dir, tile_size, tile_margin
    )
    if edge_failures:
        manifest = make_manifest(
            kind=kind,
            tile_size=tile_size,
            grid_size=grid_size,
            metres_per_tile=metres_per_tile,
            requested=orientation,
            chosen=orientation,
            scores={},
            seam_check=None,
            outputs=[],
            tiles=tiles,
            status="failed",
            failures=edge_failures,
        )
        _write_manifest(out_dir, manifest)
        return _report(
            exit_code=1,
            dry_run=False,
            kind=kind,
            tile_count=len(tiles),
            cached=cached,
            to_convert=len(pending),
            orientation=orientation,
            failures=edge_failures,
            manifest=MANIFEST_FILENAME,
        )

    tiles_by_key = {tile.key: tile for tile in tiles}
    sample_pairs, sample_count = _sample_seams(tiles, grid_size)
    raw_scores: dict[str, float] = {}
    for candidate in ORIENTATIONS:
        raw_scores[candidate], _ = _score_seams(
            sample_pairs, base_edges, tiles_by_key, candidate
        )
    chosen = (
        min(ORIENTATIONS, key=lambda name: (raw_scores[name], ORIENTATIONS.index(name)))
        if orientation == "auto"
        else orientation
    )
    full_pairs = _all_seams(grid_size)
    full_score, worst = _score_seams(full_pairs, base_edges, tiles_by_key, chosen)
    seam_check = SeamCheck(
        sample_tiles=sample_count,
        sample_seed=SAMPLE_SEED,
        max_ratio=float(max_seam_ratio),
        sample_score=round(raw_scores[chosen], 6),
        full_score=round(full_score, 6),
        worst=[_round_seam_entry(entry) for entry in worst],
    )
    # The limit applies to the sample and to the whole grid: a lucky smooth sample must not hide a bad stitch.
    worst_score = max(raw_scores[chosen], full_score)
    if worst_score > max_seam_ratio:
        failures = [
            f"best orientation {chosen} has seam ratio {worst_score:.6f}; "
            f"limit is {max_seam_ratio:.6f}"
        ]
        manifest = make_manifest(
            kind=kind,
            tile_size=tile_size,
            grid_size=grid_size,
            metres_per_tile=metres_per_tile,
            requested=orientation,
            chosen=chosen,
            scores=raw_scores,
            seam_check=seam_check,
            outputs=[],
            tiles=tiles,
            status="failed",
            failures=failures,
        )
        _write_manifest(out_dir, manifest)
        return _report(
            exit_code=1,
            dry_run=False,
            kind=kind,
            tile_count=len(tiles),
            cached=cached,
            to_convert=len(pending),
            orientation=chosen,
            scores=raw_scores,
            seam_score=full_score,
            failures=failures,
            manifest=MANIFEST_FILENAME,
        )

    outputs = _build_outputs(tiles, out_dir, tile_size, grid_size, chosen, tile_margin)
    manifest = make_manifest(
        kind=kind,
        tile_size=tile_size,
        grid_size=grid_size,
        metres_per_tile=metres_per_tile,
        requested=orientation,
        chosen=chosen,
        scores=raw_scores,
        seam_check=seam_check,
        outputs=outputs,
        tiles=tiles,
        status="ok",
        failures=[],
    )
    _write_manifest(out_dir, manifest)
    return _report(
        exit_code=0,
        dry_run=False,
        kind=kind,
        tile_count=len(tiles),
        cached=cached,
        to_convert=len(pending),
        orientation=chosen,
        scores=raw_scores,
        seam_score=full_score,
        outputs=[entry.file for entry in outputs],
        manifest=MANIFEST_FILENAME,
    )
