"""Dump DayZ WRP object placements to the raw JSON manifest format.

The binary OPRW parser is deliberately kept in the external, MIT-licensed
``dayz-wrp-reader`` project.  This module only adapts its structured object
records to :mod:`models` and writes JSON; it never prints binary payloads.
"""

import json
import math
import sys
from pathlib import Path
from typing import Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, save_cache
from models import RawPlacement

IDENTITY_3X3 = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
DEGENERATE_EPSILON = 1.0e-6


def load_wrp_class(reader_path: Optional[Path]):
    """Import ``Wrp`` from an optional external reader checkout."""
    if reader_path is not None:
        reader_path = Path(reader_path).resolve()
        if not reader_path.is_dir():
            raise ValueError(f"WRP reader directory not found: {reader_path}")
        sys.path.insert(0, str(reader_path))
    try:
        from dayz_wrp import Wrp
    except ImportError as error:
        raise ValueError(
            "dayz-wrp-reader is required for WRP extraction. Clone "
            "https://github.com/DevilinJake/dayz-wrp-reader and pass "
            "--reader-path, or install it on PYTHONPATH. numpy is a project "
            "dependency; run from tools/ with 'uv run'."
        ) from error
    return Wrp


def normalize_bbox(bbox: Optional[Sequence[float]]) -> Optional[list[float]]:
    if bbox is None:
        return None
    values = [float(value) for value in bbox]
    if len(values) != 4:
        raise ValueError("bbox must contain minX minZ maxX maxZ")
    min_x, min_z, max_x, max_z = values
    if min_x > max_x or min_z > max_z:
        raise ValueError("bbox minimums must not exceed maximums")
    return values


def in_bbox(position: Sequence[float], bbox: Sequence[float]) -> bool:
    """Return whether a DayZ ``[x, y, z]`` position is inside the bbox."""
    min_x, min_z, max_x, max_z = bbox
    return min_x <= position[0] <= max_x and min_z <= position[2] <= max_z


def normalize_transform(matrix: Sequence[float]) -> tuple[list[float], list[float], bool]:
    """Convert a WRP 3x4 transform to rotation, scale, and degeneracy.

    DayZ stores three axis rows followed by the position row.  Each axis row
    can carry scale, so normalize each row independently and retain its length
    as the corresponding scale component.  A zero axis has no meaningful
    rotation; it is represented by identity rotation and zero scale rather
    than inventing a visible transform.
    """
    if len(matrix) != 12:
        raise ValueError(f"expected a 12-component WRP transform, got {len(matrix)}")
    values = [float(value) for value in matrix]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("WRP transform contains a non-finite value")

    scales = [
        math.sqrt(sum(value * value for value in values[row * 3 : row * 3 + 3]))
        for row in range(3)
    ]
    if min(scales) <= DEGENERATE_EPSILON:
        return list(IDENTITY_3X3), [0.0, 0.0, 0.0], True

    orientation: list[float] = []
    for row in range(3):
        orientation.extend(value / scales[row] for value in values[row * 3 : row * 3 + 3])
    return orientation, scales, False


def placement_from_record(
    record, model_name: str, bbox: Optional[Sequence[float]] = None
) -> tuple[Optional[dict], bool]:
    """Adapt one reader record, returning ``(placement, degenerate)``.

    ``None`` is returned for records outside ``bbox``.  The source object ID
    is retained in the manifest ID because WRP object IDs are unique.
    """
    matrix = record["m"]
    if len(matrix) != 12:
        raise ValueError(f"expected a 12-component WRP transform, got {len(matrix)}")
    position = [float(value) for value in matrix[9:12]]
    if not all(math.isfinite(value) for value in position):
        raise ValueError("WRP object position contains a non-finite value")
    if bbox is not None and not in_bbox(position, bbox):
        return None, False

    orientation, scale, degenerate = normalize_transform(matrix)
    placement = {
        "id": f"obj_{int(record['id'])}",
        "type": str(model_name),
        "position": position,
        "orientation_dayz": orientation,
        "scale": scale,
    }
    # Validate every intermediate object before it reaches the UE5 pipeline.
    RawPlacement.model_validate(placement)
    return placement, degenerate


def _read_existing_json(path: Path) -> None:
    """Read an existing output before an explicit forced replacement."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"refusing to overwrite non-JSON output: {path}") from error
    if not isinstance(value, dict) or not isinstance(value.get("objects"), list):
        raise ValueError(f"refusing to overwrite unrecognized placements output: {path}")


def run_wrp_dump(
    source: Path,
    output: Path,
    reader_path: Optional[Path] = None,
    bbox: Optional[Sequence[float]] = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Dump WRP objects, optionally limited to a DayZ-meter bbox."""
    source = Path(source)
    output = Path(output)
    bbox = normalize_bbox(bbox)
    if not source.is_file():
        raise ValueError(f"source WRP not found: {source}")
    if source.resolve() == output.resolve():
        raise ValueError("output must not overwrite the source WRP")

    tile = f"raw_{source.stem.lower()}"
    report = {
        "command": "wrp-placements",
        "source": str(source),
        "output": str(output),
        "tile": tile,
        "bbox": bbox,
        "reader_path": str(reader_path) if reader_path is not None else None,
        "dry_run": dry_run,
    }
    if dry_run:
        report["objects_in"] = None
        report["objects_out"] = None
        report["skipped"] = False
        return report

    cache_path = output.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    cache_key = str(output)
    entry = cache.get(cache_key)
    if (
        not force
        and entry
        and entry.get("bbox") == bbox
        and entry.get("tile") == tile
        and output.exists()
        and is_fresh(entry, source)
    ):
        report.update(
            {
                "objects_in": entry.get("objects_in"),
                "objects_out": entry.get("objects_out"),
                "degenerate_objects": entry.get("degenerate_objects", 0),
                "skipped": True,
            }
        )
        return report
    if output.exists() and not force:
        raise ValueError(f"output exists and is not fresh; rerun with --force: {output}")
    if output.exists():
        _read_existing_json(output)

    Wrp = load_wrp_class(reader_path)
    try:
        world = Wrp.load(
            str(source),
            want_objects=True,
            want_roads=False,
            want_mapinfo=False,
            progress=lambda *args: None,
        )
    except Exception as error:
        raise ValueError(f"could not parse WRP {source}: {error}") from error

    objects = world.objects
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    if temporary.exists():
        raise ValueError(f"temporary output already exists: {temporary}")

    objects_out = 0
    degenerate_objects = 0
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write('{\n  "tile": ' + json.dumps(tile) + ',\n  "objects": [')
            for record in objects:
                model_name = world.models[int(record["model"])]
                placement, degenerate = placement_from_record(record, model_name, bbox)
                if placement is None:
                    continue
                if objects_out:
                    handle.write(",")
                handle.write("\n    ")
                handle.write(
                    json.dumps(placement, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                )
                objects_out += 1
                degenerate_objects += int(degenerate)
            handle.write("\n  ]\n}\n")
        temporary.replace(output)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise

    cache[cache_key] = {
        **fingerprint(source),
        "bbox": bbox,
        "tile": tile,
        "objects_in": len(objects),
        "objects_out": objects_out,
        "degenerate_objects": degenerate_objects,
    }
    save_cache(cache_path, cache)
    report.update(
        {
            "wrp_version": world.version,
            "world_size_m": world.world_size,
            "objects_in": len(objects),
            "objects_out": objects_out,
            "degenerate_objects": degenerate_objects,
            "skipped": False,
        }
    )
    return report
