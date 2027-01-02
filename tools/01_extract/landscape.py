"""Turn an exported WRP terrain crop into a UE5-ready Landscape heightmap.

Reads the ``heightmap.npy`` + ``terrain_manifest.json`` written by
``wrp_terrain`` (never the WRP itself) and writes a native-resolution window
whose vertex count is a valid UE Landscape size, so no resampling is needed:

* orientation: NPY grids are ``[row=z/cell, col=x/cell]`` (south-up).  With the
  project axis mapping (UE X = north, UE Y = east) a Landscape heightmap needs
  ``image[row=east index, col=north index]``, i.e. the transpose of the NPY.
* encoding: the fixed global 16-bit encoding from ``03_coord_transform/config``
  (identical for every tile, so tiles stitch).
* placement: the actor location is derived from the window's absolute DayZ
  origin, never from a tile preset bbox (crops snap to the source grid).

Assumption to verify in-editor: WRP elevation samples sit on grid nodes, i.e.
sample ``[r, c]`` is at DayZ ``(x = c * cell, z = r * cell)``.
"""

import json
import math
import tempfile
from pathlib import Path
from typing import Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, save_cache
from models import LandscapeManifest, TerrainManifest
from tiles import load_tiles
from transform import config as coord_config
from wrp_terrain import _numpy, encode_heights, write_png

DEFAULT_SIZE = 253
ORIENTATION_NOTE = (
    "Heightmap image row index = +Y_UE (east), column index = +X_UE (north); "
    "no flip needed. Height: z_cm = (value - 32768) / 128 * scale_ue[2]. "
    "Actor location is vertex (0, 0)."
)


def window_origin_cells(
    crop_origin_cells: Sequence[int],
    crop_shape: Sequence[int],
    center_m: Sequence[float],
    cell_size: float,
    size: int,
) -> tuple[int, int]:
    """Absolute (col, row) of the window's first sample, centered on ``center_m``.

    ``size`` is a vertex count (odd), so the window is symmetric around the
    sample nearest the center.  Raises with an exact re-export bbox when the
    exported crop is too small.
    """
    col0, row0 = crop_origin_cells
    rows, columns = crop_shape
    half = size // 2
    start_col = int(round(center_m[0] / cell_size)) - half
    start_row = int(round(center_m[1] / cell_size)) - half
    if (
        start_col < col0
        or start_row < row0
        or start_col + size > col0 + columns
        or start_row + size > row0 + rows
    ):
        suggested = [
            start_col * cell_size,
            start_row * cell_size,
            (start_col + size) * cell_size,
            (start_row + size) * cell_size,
        ]
        raise ValueError(
            f"exported terrain crop ({columns}x{rows} samples) cannot hold a {size}x{size} "
            "window around that center; re-export it with 'heightmap --bbox "
            + " ".join(f"{value:g}" for value in suggested)
            + "' (add --force)"
        )
    return start_col, start_row


def _bilinear(array, col: float, row: float) -> float:
    rows, columns = array.shape
    col = min(max(col, 0.0), columns - 1.0)
    row = min(max(row, 0.0), rows - 1.0)
    c0, r0 = int(math.floor(col)), int(math.floor(row))
    c1, r1 = min(c0 + 1, columns - 1), min(r0 + 1, rows - 1)
    fc, fr = col - c0, row - r0
    top = array[r0, c0] * (1 - fc) + array[r0, c1] * fc
    bottom = array[r1, c0] * (1 - fc) + array[r1, c1] * fc
    return float(top * (1 - fr) + bottom * fr)


def _resolve_center(
    manifest: TerrainManifest,
    center: Optional[Sequence[float]],
    tile_name: Optional[str],
    tiles: Optional[dict],
) -> list[float]:
    if center is not None and tile_name is not None:
        raise ValueError("pass either --center or --tile, not both")
    if center is not None:
        values = [float(value) for value in center]
        if len(values) != 2 or not all(math.isfinite(value) for value in values):
            raise ValueError("--center needs two finite DayZ meter values: X Z")
        return values
    if tile_name is not None:
        tiles = tiles if tiles is not None else load_tiles()
        if tile_name not in tiles:
            raise ValueError(f"unknown tile '{tile_name}'; known tiles: {', '.join(sorted(tiles))}")
        bbox = tiles[tile_name].get("bbox")
        if bbox is None:
            raise ValueError(f"tile '{tile_name}' has no measured bbox yet")
        return [(bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0]
    crop = manifest.heightmap.crop_bbox
    return [(crop[0] + crop[2]) / 2.0, (crop[1] + crop[3]) / 2.0]


def _existing_is_ours(output: Path) -> None:
    if output.exists() and any(output.iterdir()) and not (output / "landscape_manifest.json").exists():
        raise ValueError(f"refusing to overwrite unrecognized output directory: {output}")


def run_landscape(
    terrain_dir: Path,
    output: Path,
    size: Optional[int] = None,
    center: Optional[Sequence[float]] = None,
    tile_name: Optional[str] = None,
    tiles: Optional[dict] = None,
    dry_run: bool = False,
    force: bool = False,
    full_map: bool = False,
) -> dict:
    """Write a UE-oriented Landscape heightmap window and its import manifest.

    With ``full_map`` the window is the whole exported map, padded on the north and east
    edges (repeating the last row and column) up to ``LANDSCAPE_FULL_MAP_SIZE`` vertices.
    """
    terrain_dir = Path(terrain_dir)
    output = Path(output)
    if full_map:
        if center is not None or tile_name is not None:
            raise ValueError("--full-map cannot be combined with --center or --tile")
        if size is not None and size != coord_config.LANDSCAPE_FULL_MAP_SIZE:
            raise ValueError(
                f"--full-map uses size {coord_config.LANDSCAPE_FULL_MAP_SIZE}; got --size {size}"
            )
        size = coord_config.LANDSCAPE_FULL_MAP_SIZE
    elif size is None:
        size = DEFAULT_SIZE
    if size not in coord_config.LANDSCAPE_VALID_SIZES:
        raise ValueError(
            f"size {size} is not a valid Landscape vertex count; "
            f"use one of {', '.join(str(value) for value in coord_config.LANDSCAPE_VALID_SIZES)}"
        )
    manifest_path = terrain_dir / "terrain_manifest.json"
    heightmap_path = terrain_dir / "heightmap.npy"
    if not manifest_path.is_file() or not heightmap_path.is_file():
        raise ValueError(f"not a terrain export (need heightmap.npy and terrain_manifest.json): {terrain_dir}")
    if output.resolve() == terrain_dir.resolve():
        raise ValueError("output must differ from the terrain directory")
    if output.exists() and not output.is_dir():
        raise ValueError(f"landscape output must be a directory: {output}")
    try:
        terrain = TerrainManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid terrain manifest {manifest_path}: {error}") from error

    cell = terrain.terrain_cell_size_m
    crop = terrain.heightmap.crop_bbox
    col0 = int(round(crop[0] / cell))
    row0 = int(round(crop[1] / cell))
    if abs(col0 * cell - crop[0]) > 1e-6 or abs(row0 * cell - crop[1]) > 1e-6:
        raise ValueError(f"terrain crop_bbox {crop} is not aligned to the {cell} m grid")
    shape = terrain.heightmap.shape  # [rows, columns]
    pad_rows = pad_cols = 0
    if full_map:
        world = terrain.world_size_m
        if (col0, row0) != (0, 0) or list(crop) != [0.0, 0.0, world, world]:
            raise ValueError(
                "--full-map needs an export of the whole map (run 'heightmap' without --bbox or --tile); "
                f"this crop is {crop}"
            )
        if shape[0] > size or shape[1] > size:
            raise ValueError(f"the terrain grid {shape} does not fit a {size} vertex Landscape")
        pad_rows, pad_cols = size - shape[0], size - shape[1]
        center_m = [world / 2.0, world / 2.0]
        start_col = start_row = 0
    else:
        center_m = _resolve_center(terrain, center, tile_name, tiles)
        start_col, start_row = window_origin_cells([col0, row0], shape, center_m, cell, size)
    origin_m = [start_col * cell, start_row * cell]
    planned = ["landscape_heightmap.png", "landscape_heightmap.r16", "landscape_manifest.json"]
    report = {
        "command": "landscape",
        "terrain_dir": str(terrain_dir),
        "output": str(output),
        "tile": terrain.tile,
        "size": size,
        "center_dayz_m": center_m,
        "origin_dayz_m": origin_m,
        "extent_m": (size - 1) * cell,
        "full_map": full_map,
        "padding_cells": [pad_cols, pad_rows],
        "files": planned,
        "dry_run": dry_run,
    }
    if dry_run:
        report["skipped"] = False
        return report
    _existing_is_ours(output)

    params = {
        "size": size,
        "origin_dayz_m": origin_m,
        "center_dayz_m": center_m,
        "height_encoding": coord_config.HEIGHT_ENCODING_ID,
        "full_map": full_map,
    }
    cache_path = output.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    cache_key = str(output)
    entry = cache.get(cache_key)
    if (
        not force
        and entry
        and entry.get("params") == params
        and (output / "landscape_manifest.json").exists()
        and is_fresh(entry, heightmap_path)
    ):
        report["skipped"] = True
        return report

    np = _numpy()
    elevation = np.load(heightmap_path, allow_pickle=False)
    if list(elevation.shape) != list(shape):
        raise ValueError(f"heightmap.npy shape {list(elevation.shape)} does not match manifest {shape}")
    local_row = start_row - row0
    local_col = start_col - col0
    if full_map:
        # Pad the high (north, east) edges with the last row and column; the padding lies outside the map.
        window = np.pad(elevation, ((0, pad_rows), (0, pad_cols)), mode="edge")
    else:
        window = elevation[local_row : local_row + size, local_col : local_col + size]
    # [z, x] -> [x, z]: image row = east (+Y_UE), image column = north (+X_UE).
    encoded = np.ascontiguousarray(encode_heights(window).T)

    location = coord_config.dayz_to_ue5(origin_m[0], 0.0, origin_m[1])
    center_height = _bilinear(
        elevation, center_m[0] / cell - col0, center_m[1] / cell - row0
    )
    scale_xy = cell * coord_config.METERS_TO_CM
    manifest = LandscapeManifest(
        tile=terrain.tile,
        source_terrain=terrain_dir.name,
        source_sha256=terrain.source_sha256,
        height_encoding=coord_config.HEIGHT_ENCODING_ID,
        size=size,
        quads=size - 1,
        cell_size_m=cell,
        window_cells=[start_col, start_row],
        origin_dayz_m=origin_m,
        extent_m=(size - 1) * cell,
        location_ue_cm=list(location),
        scale_ue=[scale_xy, scale_xy, coord_config.LANDSCAPE_Z_SCALE],
        padding_cells=[pad_cols, pad_rows],
        min_elevation_m=float(elevation.min()) if full_map else float(window.min()),
        max_elevation_m=float(elevation.max()) if full_map else float(window.max()),
        center_dayz_m=center_m,
        center_ue_cm=list(coord_config.dayz_to_ue5(center_m[0], center_height, center_m[1])),
        heightmap_png=planned[0],
        heightmap_r16=planned[1],
        orientation_note=ORIENTATION_NOTE,
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=output.name + ".tmp-", dir=output.parent) as name:
        temporary = Path(name)
        write_png(temporary / planned[0], encoded)
        (temporary / planned[1]).write_bytes(encoded.astype("<u2").tobytes())
        (temporary / planned[2]).write_text(
            json.dumps(manifest.model_dump(), indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        output.mkdir(parents=True, exist_ok=True)
        for artifact in temporary.iterdir():
            artifact.replace(output / artifact.name)

    cache[cache_key] = {**fingerprint(heightmap_path), "params": params}
    save_cache(cache_path, cache)
    report.update(
        {
            "min_elevation_m": manifest.min_elevation_m,
            "max_elevation_m": manifest.max_elevation_m,
            "location_ue_cm": manifest.location_ue_cm,
            "scale_ue": manifest.scale_ue,
            "center_ue_cm": manifest.center_ue_cm,
            "skipped": False,
        }
    )
    return report
