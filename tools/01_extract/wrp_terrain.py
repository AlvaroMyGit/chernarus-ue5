"""Export DayZ WRP terrain heights and index/splatmaps through dayz-wrp-reader.

The reader remains an external, optional OPRW parser.  This module writes only
structured arrays, PNG images, and a validated JSON manifest; binary WRP data
is never printed to the terminal or included in source control.
"""

import json
import math
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, save_cache
from models import TerrainManifest
from tiles import load_tiles, resolve_tile
from transform import config as coord_config
from wrp_dump import load_wrp_class, normalize_bbox

COORDINATE_NOTE = (
    "DayZ meters: X east, Z north, Y elevation. NPY grids are [row=z/cell, "
    "col=x/cell] with row 0 at the south edge; PNG grids are north-up."
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
GRID_NAMES = ("heightmap", "surface_index", "material_index", "geography", "sound_map")


def _numpy():
    try:
        import numpy as np
    except ImportError as error:
        raise ValueError("numpy is required for WRP terrain export") from error
    return np


def _terrain_bbox(bbox: Optional[Sequence[float]]) -> Optional[list[float]]:
    values = normalize_bbox(bbox)
    if values is None:
        return None
    if not all(math.isfinite(value) for value in values):
        raise ValueError("bbox contains a non-finite value")
    if values[0] >= values[2] or values[1] >= values[3]:
        raise ValueError("bbox must have positive width and height")
    return values


def _resolve_terrain_tile(
    source: Path,
    tile_name: Optional[str],
    bbox: Optional[Sequence[float]],
    sandbox: bool,
    tiles: Optional[dict],
) -> tuple[str, Optional[list[float]]]:
    if tile_name is not None and tiles is None:
        tiles = load_tiles()
    if tile_name is not None or sandbox:
        return resolve_tile(source.stem.lower(), tile_name, bbox, sandbox, tiles or {})
    return source.stem.lower(), bbox


def crop_grid(
    array,
    bbox: Optional[Sequence[float]],
    cell_size: float,
    world_width: float,
    world_height: float,
):
    """Crop a south-up 2D grid to all cells overlapping a DayZ-meter bbox."""
    if array.ndim != 2:
        raise ValueError("terrain grids must be two-dimensional")
    if cell_size <= 0:
        raise ValueError("grid cell size must be positive")
    rows, columns = array.shape
    if bbox is None:
        min_x, min_z, max_x, max_z = 0.0, 0.0, world_width, world_height
    else:
        min_x, min_z, max_x, max_z = [float(value) for value in bbox]
    tolerance = 1.0e-6
    if (
        min_x < -tolerance
        or min_z < -tolerance
        or max_x > world_width + tolerance
        or max_z > world_height + tolerance
        or min_x >= max_x
        or min_z >= max_z
    ):
        raise ValueError(
            f"bbox [{min_x}, {min_z}, {max_x}, {max_z}] is outside the "
            f"terrain bounds [0, 0, {world_width}, {world_height}]"
        )

    min_x = max(0.0, min_x)
    min_z = max(0.0, min_z)
    max_x = min(world_width, max_x)
    max_z = min(world_height, max_z)
    x0 = max(0, min(columns, int(math.floor(min_x / cell_size))))
    x1 = max(0, min(columns, int(math.ceil(max_x / cell_size))))
    z0 = max(0, min(rows, int(math.floor(min_z / cell_size))))
    z1 = max(0, min(rows, int(math.ceil(max_z / cell_size))))
    if x1 <= x0 or z1 <= z0:
        raise ValueError("bbox does not overlap any terrain cells")
    crop_bbox = [x0 * cell_size, z0 * cell_size, x1 * cell_size, z1 * cell_size]
    return array[z0:z1, x0:x1].copy(), crop_bbox


def write_png(path: Path, image) -> None:
    """Write an 8-bit or 16-bit grayscale PNG without an image dependency."""
    np = _numpy()
    image = np.ascontiguousarray(image)
    if image.ndim != 2:
        raise ValueError("PNG input must be a two-dimensional grid")
    if image.dtype == np.uint16:
        bit_depth = 16
        image = image.astype(">u2", copy=False)
    elif image.dtype == np.uint8:
        bit_depth = 8
    else:
        raise ValueError(f"unsupported PNG dtype: {image.dtype}")
    height, width = image.shape
    raw = b"".join(b"\x00" + image[row].tobytes() for row in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, bit_depth, 0, 0, 0, 0)
    with path.open("wb") as handle:
        handle.write(PNG_SIGNATURE)
        handle.write(chunk(b"IHDR", header))
        handle.write(chunk(b"IDAT", zlib.compress(raw, 6)))
        handle.write(chunk(b"IEND", b""))


def encode_heights(array):
    """Encode elevations (m) as uint16 with the fixed global Landscape encoding.

    The encoding does not depend on the crop, so exports of different tiles
    share one scale.  Elevations that cannot be represented raise instead of
    being silently clipped.
    """
    np = _numpy()
    if not bool(np.isfinite(array).all()):
        raise ValueError("heightmap contains a non-finite elevation")
    minimum = float(array.min())
    maximum = float(array.max())
    if minimum < coord_config.HEIGHT_MIN_M or maximum > coord_config.HEIGHT_MAX_M:
        raise ValueError(
            f"elevation range [{minimum}, {maximum}] m is outside the encodable range "
            f"[{coord_config.HEIGHT_MIN_M}, {coord_config.HEIGHT_MAX_M}] m; "
            "adjust LANDSCAPE_Z_SCALE in tools/03_coord_transform/config.py"
        )
    values = np.rint((array.astype(np.float64) - coord_config.HEIGHT_MIN_M) / coord_config.HEIGHT_SCALE_M)
    return values.clip(0, 65535).astype(np.uint16)


def _heightmap_png(array):
    values = encode_heights(array)
    # The reader's NPY grids are south-up; PNG previews are north-up.
    np = _numpy()
    return (
        np.flipud(values),
        float(array.min()),
        float(array.max()),
        coord_config.HEIGHT_SCALE_M,
    )


def _grid_info(
    name: str, array, crop_bbox: Sequence[float], png_dtype: str = "uint16"
) -> dict:
    return {
        "npy": f"{name}.npy",
        "png": f"{name}.png",
        "shape": [int(value) for value in array.shape],
        "dtype": str(array.dtype),
        "png_dtype": png_dtype,
        "crop_bbox": [float(value) for value in crop_bbox],
        "npy_orientation": "south_up",
        "png_orientation": "north_up",
    }


def _read_existing_manifest(path: Path) -> TerrainManifest:
    try:
        return TerrainManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized terrain output: {path}") from error


def run_wrp_terrain(
    source: Path,
    output: Path,
    reader_path: Optional[Path] = None,
    bbox: Optional[Sequence[float]] = None,
    tile_name: Optional[str] = None,
    sandbox: bool = False,
    tiles: Optional[dict] = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Export a full or bbox-cropped WRP terrain/splatmap dataset."""
    source = Path(source)
    output = Path(output)
    bbox = _terrain_bbox(bbox)
    if not source.is_file():
        raise ValueError(f"source WRP not found: {source}")
    if source.resolve() == output.resolve():
        raise ValueError("output must not overwrite the source WRP")
    if output.exists() and not output.is_dir():
        raise ValueError(f"terrain output must be a directory: {output}")
    tile, bbox = _resolve_terrain_tile(source, tile_name, bbox, sandbox, tiles)
    planned_files = [
        f"{name}.{extension}" for name in GRID_NAMES for extension in ("npy", "png")
    ]
    planned_files.append("terrain_manifest.json")
    report = {
        "command": "heightmap",
        "source": str(source),
        "output": str(output),
        "tile": tile,
        "bbox": bbox,
        "reader_path": str(reader_path) if reader_path is not None else None,
        "files": planned_files,
        "dry_run": dry_run,
    }
    if dry_run:
        report["skipped"] = False
        return report

    cache_path = output.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    cache_key = str(output)
    entry = cache.get(cache_key)
    manifest_path = output / "terrain_manifest.json"
    if (
        not force
        and entry
        and entry.get("bbox") == bbox
        and entry.get("tile") == tile
        and entry.get("height_encoding") == coord_config.HEIGHT_ENCODING_ID
        and manifest_path.exists()
        and is_fresh(entry, source)
    ):
        report.update(
            {
                "files": entry.get("files", planned_files),
                "heightmap_shape": entry.get("heightmap_shape"),
                "surface_index_shape": entry.get("surface_index_shape"),
                "material_index_shape": entry.get("material_index_shape"),
                "skipped": True,
            }
        )
        return report
    if output.exists() and not force:
        raise ValueError(f"terrain output exists and is not fresh; rerun with --force: {output}")
    if output.exists():
        _read_existing_manifest(manifest_path)

    np = _numpy()
    Wrp = load_wrp_class(reader_path)
    try:
        world = Wrp.load(
            str(source),
            want_objects=False,
            want_roads=False,
            want_mapinfo=False,
            progress=lambda *args: None,
        )
    except Exception as error:
        raise ValueError(f"could not parse WRP {source}: {error}") from error

    grids = (
        ("heightmap", world.elevation, float(world.cell_size)),
        ("surface_index", world.enfi.grid, float(world.cell_size)),
        ("material_index", world.material_index, float(world.layer_cell_size)),
        ("geography", world.geography, float(world.layer_cell_size)),
        ("sound_map", world.sound_map, float(world.layer_cell_size)),
    )
    crops = {}
    for name, array, cell_size in grids:
        rows, columns = array.shape
        crops[name] = crop_grid(
            array,
            bbox,
            cell_size,
            columns * cell_size,
            rows * cell_size,
        )

    source_fingerprint = fingerprint(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=output.name + ".tmp-", dir=output.parent
    ) as temporary_name:
        temporary = Path(temporary_name)
        manifest = {
            "schema_version": 2,
            "tile": tile,
            "source": source.name,
            "source_sha256": source_fingerprint["sha256"],
            "requested_bbox": bbox,
            "crop_bbox": crops["heightmap"][1],
            "world_size_m": float(world.world_size),
            "terrain_cell_size_m": float(world.cell_size),
            "layer_cell_size_m": float(world.layer_cell_size),
            "terrain_grid": [int(world.map_x), int(world.map_y)],
            "layer_grid": [int(world.layer_x), int(world.layer_y)],
            "materials": [str(material) for material in world.materials],
            "coordinate_note": COORDINATE_NOTE,
        }
        for name, _array, _cell_size in grids:
            array, crop_bbox = crops[name]
            np.save(temporary / f"{name}.npy", array, allow_pickle=False)
            if name == "heightmap":
                png_array, minimum, maximum, scale = _heightmap_png(array)
                info = _grid_info(name, array, crop_bbox)
                info.update(
                    {
                        "min_m": minimum,
                        "max_m": maximum,
                        # Fixed global encoding: elevation = png_min_m + value * png_scale_m
                        "png_min_m": coord_config.HEIGHT_MIN_M,
                        "png_scale_m": scale,
                        "height_encoding": coord_config.HEIGHT_ENCODING_ID,
                    }
                )
            else:
                # Index maps are stored directly as 16-bit values, not color-
                # normalized previews, so their values remain lossless.
                png_array = np.flipud(array).astype(np.uint16, copy=False)
                info = _grid_info(name, array, crop_bbox)
            write_png(temporary / f"{name}.png", png_array)
            manifest[name] = info

        TerrainManifest.model_validate(manifest)
        (temporary / "terrain_manifest.json").write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        TerrainManifest.model_validate_json(
            (temporary / "terrain_manifest.json").read_text(encoding="utf-8")
        )
        output.mkdir(parents=True, exist_ok=True)
        for artifact in temporary.iterdir():
            artifact.replace(output / artifact.name)

    cache[cache_key] = {
        **source_fingerprint,
        "bbox": bbox,
        "tile": tile,
        "height_encoding": coord_config.HEIGHT_ENCODING_ID,
        "files": sorted(planned_files),
        "heightmap_shape": manifest["heightmap"]["shape"],
        "surface_index_shape": manifest["surface_index"]["shape"],
        "material_index_shape": manifest["material_index"]["shape"],
    }
    save_cache(cache_path, cache)
    report.update(
        {
            "wrp_version": world.version,
            "world_size_m": float(world.world_size),
            "heightmap_shape": manifest["heightmap"]["shape"],
            "surface_index_shape": manifest["surface_index"]["shape"],
            "material_index_shape": manifest["material_index"]["shape"],
            "files": sorted(planned_files),
            "skipped": False,
        }
    )
    return report
