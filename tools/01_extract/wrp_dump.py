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
from transform import config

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

    # A negative determinant is a mirror, not a proper rotation.  Move the
    # mirror to the first local scale axis without changing any input row:
    # (-scale[0]) * (-orientation_row[0]) == scale[0] * orientation_row[0].
    a, b, c = orientation[0:3]
    d, e, f = orientation[3:6]
    g, h, i = orientation[6:9]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if determinant < 0:
        orientation[0:3] = [-value for value in orientation[0:3]]
        scales[0] = -scales[0]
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


def _new_accumulator() -> dict:
    return {
        "objects_out": 0,
        "degenerate_objects": 0,
        "mirrored_objects": 0,
        "non_uniform_scale_objects": 0,
        "out_of_world_objects": 0,
        "out_of_world_shards": {},
    }


def _accumulate_placement(accumulator: dict, placement: dict, degenerate: bool) -> None:
    scale = placement["scale"]
    position = placement["position"]
    accumulator["objects_out"] += 1
    accumulator["degenerate_objects"] += int(degenerate)
    # normalize_transform moves a negative determinant to scale[0].  A
    # degenerate transform returns before that mirror handling.
    accumulator["mirrored_objects"] += int(not degenerate and scale[0] < 0)
    accumulator["non_uniform_scale_objects"] += int(max(scale) - min(scale) > 1.0e-3)
    row, col = config.placement_shard(position[0], position[2])
    count = config.PLACEMENT_SHARD_COUNT
    if not (0 <= row < count and 0 <= col < count):
        accumulator["out_of_world_objects"] += 1
        key = (row, col)
        shard = accumulator["out_of_world_shards"].setdefault(
            key, {"row": row, "col": col, "object_count": 0}
        )
        shard["object_count"] += 1


def _accumulator_report(accumulator: dict) -> dict:
    out_of_world = sorted(
        accumulator["out_of_world_shards"].values(), key=lambda value: (value["row"], value["col"])
    )
    return {
        "objects_out": accumulator["objects_out"],
        "degenerate_objects": accumulator["degenerate_objects"],
        "mirrored_objects": accumulator["mirrored_objects"],
        "non_uniform_scale_objects": accumulator["non_uniform_scale_objects"],
        "out_of_world_objects": accumulator["out_of_world_objects"],
        "out_of_world_count": accumulator["out_of_world_objects"],
        "out_of_world": out_of_world,
    }


def run_wrp_dump(
    source: Path,
    output: Optional[Path] = None,
    reader_path: Optional[Path] = None,
    bbox: Optional[Sequence[float]] = None,
    dry_run: bool = False,
    force: bool = False,
    stats_only: bool = False,
) -> dict:
    """Dump WRP objects, or collect full-map statistics without writing JSON."""
    source = Path(source)
    output = Path(output) if output is not None else None
    bbox = normalize_bbox(bbox)
    if not source.is_file():
        raise ValueError(f"source WRP not found: {source}")
    if not stats_only and output is None:
        raise ValueError("wrp-placements requires --output unless --stats-only is used")
    if output is not None and source.resolve() == output.resolve():
        raise ValueError("output must not overwrite the source WRP")

    tile = f"raw_{source.stem.lower()}"
    report = {
        "command": "wrp-placements",
        "source": str(source),
        "output": str(output) if output is not None else None,
        "tile": tile,
        "bbox": bbox,
        "reader_path": str(reader_path) if reader_path is not None else None,
        "dry_run": dry_run,
        "stats_only": stats_only,
    }
    if dry_run and not stats_only:
        # Preserve the original cheap dry-run behavior for single-file dumps.
        report.update(
            {
                "objects_in": None,
                "objects_out": None,
                "degenerate_objects": None,
                "mirrored_objects": None,
                "non_uniform_scale_objects": None,
                "out_of_world_objects": None,
                "out_of_world_count": None,
                "out_of_world": [],
                "skipped": False,
            }
        )
        return report

    cache_path = output.parent / CACHE_FILENAME if output is not None else None
    cache = load_cache(cache_path) if cache_path is not None else {}
    cache_key = str(output) if output is not None else None
    entry = cache.get(cache_key) if cache_key is not None else None
    if (
        not stats_only
        and not force
        and entry
        and entry.get("normalization_version") == 2
        and entry.get("bbox") == bbox
        and entry.get("tile") == tile
        and output.exists()
        and is_fresh(entry, source)
    ):
        report.update(
            {
                key: entry.get(key)
                for key in (
                    "objects_in",
                    "objects_out",
                    "degenerate_objects",
                    "mirrored_objects",
                    "non_uniform_scale_objects",
                    "out_of_world_objects",
                    "out_of_world_count",
                    "out_of_world",
                )
            }
        )
        report["skipped"] = True
        return report
    if not stats_only and output.exists() and not force:
        raise ValueError(f"output exists and is not fresh; rerun with --force: {output}")
    if not stats_only and output.exists():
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
    objects_in = len(objects)
    accumulator = _new_accumulator()
    temporary = None
    if not stats_only:
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.name + ".tmp")
        if temporary.exists():
            raise ValueError(f"temporary output already exists: {temporary}")
        handle = temporary.open("x", encoding="utf-8")
        handle.write('{\n  "tile": ' + json.dumps(tile) + ',\n  "objects": [')
    else:
        handle = None

    try:
        for record in objects:
            model_name = world.models[int(record["model"])]
            placement, degenerate = placement_from_record(record, model_name, bbox)
            if placement is None:
                continue
            _accumulate_placement(accumulator, placement, degenerate)
            if handle is not None:
                if accumulator["objects_out"] > 1:
                    handle.write(",")
                handle.write("\n    ")
                handle.write(
                    json.dumps(placement, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                )
        if handle is not None:
            handle.write("\n  ]\n}\n")
            handle.close()
            handle = None
            temporary.replace(output)
    except Exception:
        if handle is not None:
            handle.close()
        if temporary is not None and temporary.exists():
            temporary.unlink()
        raise

    stats_report = _accumulator_report(accumulator)
    if not stats_only:
        cache[cache_key] = {
            **fingerprint(source),
            "bbox": bbox,
            "tile": tile,
            "normalization_version": 2,
            "objects_in": objects_in,
            **stats_report,
        }
        save_cache(cache_path, cache)
    report.update(
        {
            "wrp_version": world.version,
            "world_size_m": world.world_size,
            "objects_in": objects_in,
            **stats_report,
            "skipped": False,
        }
    )
    return report
