"""Placements pipeline: raw DayZ JSON -> validated UE5 manifest.

Batch runs are idempotent and resumable: outputs are skipped when the source
fingerprint is unchanged (hash/mtime cache), and every run supports dry-run,
bbox spatial filtering, and sandbox labeling (see AGENTS.md sections 3 and 6).
Shard mode streams the input and keeps only per-shard metadata in memory.
"""

import json
import math
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, load_json, save_cache, sha256_file, write_json
from models import (
    PlacementUE5,
    PlacementsManifest,
    RawManifest,
    ShardsIndex,
)
from raw_stream import RawManifestReader
from tiles import resolve_tile
from transform import config, dayz_orientation_to_ue5, position_dayz_to_ue5

SCHEMA_VERSION = 2
NON_UNIFORM_SCALE_EPSILON = 1.0e-3
_MAX_OPEN_SHARD_FILES = 32


def in_bbox(position: Sequence[float], bbox: Sequence[float]) -> bool:
    """bbox is (minX, minZ, maxX, maxZ) in DayZ meters (X east, Z north)."""
    min_x, min_z, max_x, max_z = bbox
    return min_x <= position[0] <= max_x and min_z <= position[2] <= max_z


def _non_uniform(scale: Sequence[float]) -> bool:
    return max(scale) - min(scale) > NON_UNIFORM_SCALE_EPSILON


def _canonical_bbox(bbox: Optional[Sequence[float]]) -> Optional[list[float]]:
    if bbox is None:
        return None
    values = [float(value) for value in bbox]
    if len(values) != 4:
        raise ValueError("bbox must contain minX minZ maxX maxZ")
    return values


def _ue5_placement(obj) -> PlacementUE5:
    return PlacementUE5(
        id=obj.id,
        type=obj.type,
        position=position_dayz_to_ue5(obj.position),
        orientation_ue5=dayz_orientation_to_ue5(obj.orientation_dayz),
        scale=list(config.scale_dayz_to_ue5(*obj.scale)),
    )


def build_ue5_manifest(
    raw: RawManifest, tile: str, bbox: Optional[Sequence[float]] = None
) -> PlacementsManifest:
    objects: List[PlacementUE5] = []
    for obj in raw.objects:
        if bbox is not None and not in_bbox(obj.position, bbox):
            continue
        objects.append(_ue5_placement(obj))
    return PlacementsManifest(schema_version=SCHEMA_VERSION, tile=tile, objects=objects)


def _shard_filename(row: int, col: int) -> str:
    return f"shard_{row:02d}_{col:02d}.json"


def _outside_world(row: int, col: int) -> bool:
    count = config.PLACEMENT_SHARD_COUNT
    return not (0 <= row < count and 0 <= col < count)


class _ShardCollector:
    """Collect shard metadata and optionally stream objects to temp files."""

    def __init__(self, tile: str, temporary_dir: Optional[Path], dry_run: bool):
        self.tile = tile
        self.temporary_dir = temporary_dir
        self.dry_run = dry_run
        self.states = {}
        self._handles = {}
        self._handle_order = []

    def _state(self, row: int, col: int) -> dict:
        key = (row, col)
        if key not in self.states:
            filename = _shard_filename(row, col)
            self.states[key] = {
                "row": row,
                "col": col,
                "file": filename,
                "path": self.temporary_dir / filename if self.temporary_dir is not None else None,
                "count": 0,
                "started": False,
                "x_min": math.inf,
                "x_max": -math.inf,
                "y_min": math.inf,
                "y_max": -math.inf,
            }
        return self.states[key]

    def _handle(self, key, state: dict):
        if key in self._handles:
            self._handle_order.remove(key)
            self._handle_order.append(key)
            return self._handles[key]
        if len(self._handles) >= _MAX_OPEN_SHARD_FILES:
            oldest = self._handle_order.pop(0)
            self._handles.pop(oldest).close()

        path = state["path"]
        if not state["started"]:
            handle = path.open("x", encoding="utf-8")
            handle.write("{\n")
            handle.write("  \"schema_version\": 2,\n")
            handle.write("  \"tile\": " + json.dumps(self.tile, ensure_ascii=False) + ",\n")
            shard = {
                "row": state["row"],
                "col": state["col"],
                "size_m": config.PLACEMENT_SHARD_SIZE_M,
            }
            handle.write("  \"shard\": " + json.dumps(shard, separators=(",", ":")) + ",\n")
            handle.write("  \"objects\": [")
            state["started"] = True
        else:
            handle = path.open("a", encoding="utf-8")
        self._handles[key] = handle
        self._handle_order.append(key)
        return handle

    def add(self, raw_obj, ue_obj: PlacementUE5) -> None:
        # Shard assignment deliberately uses the original DayZ position, not
        # the remapped UE5 position.
        row, col = config.placement_shard(raw_obj.position[0], raw_obj.position[2])
        key = (row, col)
        state = self._state(row, col)
        x, y, _ = ue_obj.position
        state["x_min"] = min(state["x_min"], x)
        state["x_max"] = max(state["x_max"], x)
        state["y_min"] = min(state["y_min"], y)
        state["y_max"] = max(state["y_max"], y)

        if not self.dry_run:
            handle = self._handle(key, state)
            handle.write(",\n    " if state["count"] else "\n    ")
            handle.write(
                json.dumps(
                    ue_obj.model_dump(), ensure_ascii=False, separators=(",", ":"), allow_nan=False
                )
            )
        state["count"] += 1

    def _index_entry(self, state: dict) -> dict:
        return {
            "file": state["file"],
            "row": state["row"],
            "col": state["col"],
            "object_count": state["count"],
            "bounds_ue_cm": {
                "x_min": state["x_min"],
                "x_max": state["x_max"],
                "y_min": state["y_min"],
                "y_max": state["y_max"],
            },
        }

    def finalize(self, objects_in: int, objects_out: int) -> dict:
        self.close()
        if not self.dry_run:
            for state in self.states.values():
                with state["path"].open("a", encoding="utf-8") as handle:
                    handle.write("\n  ]\n}\n")
                # Validate one shard at a time; never construct a full-map
                # output model while processing the input.
                manifest = PlacementsManifest.model_validate_json(
                    state["path"].read_text(encoding="utf-8")
                )
                if len(manifest.objects) != state["count"]:
                    raise ValueError(f"shard count mismatch while validating {state['file']}")

        entries = [self._index_entry(state) for state in self.states.values()]
        entries.sort(key=lambda entry: (entry["row"], entry["col"]))
        out_of_world = [
            entry for entry in entries if _outside_world(entry["row"], entry["col"])
        ]
        index = {
            "schema_version": SCHEMA_VERSION,
            "tile": self.tile,
            "objects_in": objects_in,
            "objects_out": objects_out,
            "shard_count": len(entries),
            "shards": entries,
            "out_of_world": out_of_world,
            "out_of_world_objects": sum(entry["object_count"] for entry in out_of_world),
        }
        # Validate the index before any index file is moved into place.
        return ShardsIndex.model_validate(index).model_dump()

    def close(self) -> None:
        for handle in self._handles.values():
            handle.close()
        self._handles.clear()
        self._handle_order.clear()


def _read_shard_index(shard_dir: Path) -> dict:
    path = shard_dir / "shards_index.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return ShardsIndex.model_validate(value).model_dump()
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized shard index: {path}") from error


def _cached_shards_valid(shard_dir: Path, index: dict, entry: dict) -> bool:
    """Check cache metadata against the actual index and shard files."""
    report = entry.get("report")
    expected_files = entry.get("files")
    if not isinstance(report, dict) or not isinstance(expected_files, dict):
        return False
    for key in ("objects_in", "objects_out", "shard_count", "out_of_world_objects"):
        if index.get(key) != report.get(key):
            return False
    counts = [item["object_count"] for item in index["shards"]]
    if sum(counts) != index["objects_out"] or report.get("shard_objects_sum") != sum(counts):
        return False
    if index["shard_count"] != len(counts):
        return False
    names = [item["file"] for item in index["shards"]] + ["shards_index.json"]
    if any(Path(name).name != name for name in names) or set(names) != set(expected_files):
        return False
    try:
        for name in names:
            path = shard_dir / name
            metadata = expected_files[name]
            if not path.is_file() or path.stat().st_size != metadata.get("size"):
                return False
            if sha256_file(path) != metadata.get("sha256"):
                return False
    except (OSError, KeyError, TypeError):
        return False
    return True


def _existing_shard_files(shard_dir: Path) -> set[str]:
    """Return recognized old shard names, refusing foreign directories."""
    if not shard_dir.exists():
        return set()
    if not shard_dir.is_dir():
        raise ValueError(f"shard output must be a directory: {shard_dir}")
    if not any(shard_dir.iterdir()):
        return set()
    index_path = shard_dir / "shards_index.json"
    if not index_path.is_file():
        raise ValueError(f"refusing to overwrite unrecognized output directory: {shard_dir}")
    index = _read_shard_index(shard_dir)
    return {
        entry["file"]
        for entry in index["shards"] + index["out_of_world"]
        if Path(entry["file"]).name == entry["file"]
    }


def _checked_exclude_groups(groups: Optional[Sequence[str]]) -> tuple[str, ...]:
    if not groups:
        # No exclusion asked: do not import census (it sets up the A3 import paths).
        return ()
    from census import GROUPS

    unknown = sorted(set(groups or ()) - set(GROUPS))
    if unknown:
        raise ValueError(f"unknown group {unknown[0]!r}; use one of {', '.join(GROUPS)}")
    return tuple(sorted(set(groups or ())))


def _shard_report(
    input_path: Path,
    shard_dir: Path,
    tile: str,
    index: dict,
    non_uniform_in: int,
    non_uniform_out: int,
    dry_run: bool,
) -> dict:
    counts = [entry["object_count"] for entry in index["shards"]]
    return {
        "command": "placements",
        "input": str(input_path),
        "output": str(shard_dir),
        "shard_dir": str(shard_dir),
        "tile": tile,
        "schema_version": SCHEMA_VERSION,
        "objects_in": index["objects_in"],
        "objects_out": index["objects_out"],
        "shard_count": index["shard_count"],
        # Size is measured in objects so it can be reported during dry-run too.
        "largest_shard_size": max(counts, default=0),
        "largest_shard_objects": max(counts, default=0),
        "shard_objects_sum": sum(counts),
        "out_of_world": index["out_of_world"],
        "out_of_world_objects": index["out_of_world_objects"],
        "out_of_world_count": index["out_of_world_objects"],
        "non_uniform_scale_objects_in": non_uniform_in,
        "non_uniform_scale_objects": non_uniform_out,
        "dry_run": dry_run,
        "skipped": False,
    }


def _run_sharded_placements(
    input_path: Path,
    shard_dir: Path,
    bbox: Optional[Sequence[float]],
    sandbox: bool,
    dry_run: bool,
    force: bool,
    tile_name: Optional[str],
    tiles: Optional[dict],
    excluded: Sequence[str] = (),
) -> dict:
    input_path = Path(input_path)
    shard_dir = Path(shard_dir)
    bbox = _canonical_bbox(bbox)
    temporary_context = None
    collector = None
    reader = None
    cache_path = shard_dir.parent / CACHE_FILENAME
    cache = {} if dry_run else load_cache(cache_path)
    cache_key = str(shard_dir)
    index_path = shard_dir / "shards_index.json"
    old_files = set() if dry_run else _existing_shard_files(shard_dir)
    request = {
        "tile_name": tile_name,
        "bbox": bbox,
        "sandbox": sandbox,
        "tiles": json.dumps(tiles or {}, sort_keys=True, default=str),
        "shard_size_m": config.PLACEMENT_SHARD_SIZE_M,
        "shard_count": config.PLACEMENT_SHARD_COUNT,
        "exclude_groups": list(excluded),
    }
    entry = cache.get(cache_key)

    # Check the cache before opening the raw input.  The request and output
    # fingerprints make this safe even for manifests with objects before tile.
    if (
        not dry_run
        and not force
        and entry
        and entry.get("request") == request
        and index_path.is_file()
        and is_fresh(entry, input_path)
        and _cached_shards_valid(shard_dir, _read_shard_index(shard_dir), entry)
    ):
        report = dict(entry["report"])
        report["skipped"] = True
        return report
    if not dry_run and not force and (old_files or index_path.exists()):
        raise ValueError(f"shard output exists and is not fresh; rerun with --force: {shard_dir}")

    try:
        reader = RawManifestReader(input_path)
        tile, bbox = resolve_tile(reader.tile, tile_name, bbox, sandbox, tiles or {})
        bbox = _canonical_bbox(bbox)
        params = {
            "bbox": bbox,
            "tile": tile,
            "schema_version": SCHEMA_VERSION,
            "shard_size_m": config.PLACEMENT_SHARD_SIZE_M,
            "shard_count": config.PLACEMENT_SHARD_COUNT,
            "exclude_groups": list(excluded),
        }
        if not dry_run:
            shard_dir.parent.mkdir(parents=True, exist_ok=True)
            temporary_context = tempfile.TemporaryDirectory(
                prefix=shard_dir.name + ".tmp-", dir=shard_dir.parent
            )
            temporary_dir = Path(temporary_context.name)
        else:
            temporary_dir = None
        collector = _ShardCollector(tile, temporary_dir, dry_run)

        objects_in = 0
        objects_out = 0
        objects_excluded = 0
        if excluded:
            # Imported here: census pulls in the A3 code and needs its import paths set up.
            from census import group_for_model
        non_uniform_in = 0
        non_uniform_out = 0
        for obj in reader:
            objects_in += 1
            non_uniform_in += int(_non_uniform(obj.scale))
            if bbox is not None and not in_bbox(obj.position, bbox):
                continue
            if excluded and group_for_model(obj.type) in excluded:
                objects_excluded += 1
                continue
            ue_obj = _ue5_placement(obj)
            objects_out += 1
            non_uniform_out += int(_non_uniform(ue_obj.scale))
            collector.add(obj, ue_obj)
        index = collector.finalize(objects_in, objects_out)
        report = _shard_report(
            input_path, shard_dir, tile, index, non_uniform_in, non_uniform_out, dry_run
        )
        report["exclude_groups"] = list(excluded)
        report["objects_excluded_by_group"] = objects_excluded

        if not dry_run:
            temporary_index = temporary_dir / "shards_index.json"
            temporary_index.write_text(
                json.dumps(index, indent=2, allow_nan=False) + "\n", encoding="utf-8"
            )
            ShardsIndex.model_validate_json(temporary_index.read_text(encoding="utf-8"))
            shard_dir.mkdir(parents=True, exist_ok=True)
            new_files = {item["file"] for item in index["shards"]}
            for state in collector.states.values():
                (temporary_dir / state["file"]).replace(shard_dir / state["file"])
            temporary_index.replace(index_path)
            # Remove only stale files named by the previously recognized
            # index; never sweep an arbitrary directory.
            for filename in old_files - new_files:
                (shard_dir / filename).unlink(missing_ok=True)
            report["largest_shard_file_bytes"] = max(
                (
                    (shard_dir / item["file"]).stat().st_size
                    for item in index["shards"]
                ),
                default=0,
            )
            cached_names = [item["file"] for item in index["shards"]] + ["shards_index.json"]
            cache[cache_key] = {
                **fingerprint(input_path),
                "request": request,
                "params": params,
                "report": report,
                "files": {
                    name: {
                        "size": (shard_dir / name).stat().st_size,
                        "sha256": sha256_file(shard_dir / name),
                    }
                    for name in cached_names
                },
            }
            save_cache(cache_path, cache)
        return report
    finally:
        if collector is not None:
            collector.close()
        if reader is not None:
            reader.close()
        if temporary_context is not None:
            temporary_context.cleanup()


def run_placements(
    input_path: Path,
    output_path: Optional[Path] = None,
    bbox: Optional[Sequence[float]] = None,
    sandbox: bool = False,
    dry_run: bool = False,
    force: bool = False,
    tile_name: Optional[str] = None,
    tiles: Optional[dict] = None,
    shard_dir: Optional[Path] = None,
    exclude_groups: Optional[Sequence[str]] = None,
) -> dict:
    input_path = Path(input_path)
    bbox = _canonical_bbox(bbox)
    excluded = _checked_exclude_groups(exclude_groups)
    if excluded and shard_dir is None:
        raise ValueError("--exclude-group needs --shard-dir")
    if shard_dir is not None:
        if output_path is not None:
            raise ValueError("pass either --output or --shard-dir, not both")
        return _run_sharded_placements(
            input_path,
            Path(shard_dir),
            bbox,
            sandbox,
            dry_run,
            force,
            tile_name,
            tiles,
            excluded,
        )
    if output_path is None:
        raise ValueError("placements requires --output or --shard-dir")
    output_path = Path(output_path)

    # Keep the established single-file path for sandbox use.  Shard mode uses
    # RawManifestReader above to avoid retaining the full input list.
    raw = RawManifest.model_validate(load_json(input_path))
    tile, bbox = resolve_tile(raw.tile, tile_name, bbox, sandbox, tiles or {})
    bbox = _canonical_bbox(bbox)
    manifest = build_ue5_manifest(raw, tile, bbox)
    non_uniform_in = sum(_non_uniform(obj.scale) for obj in raw.objects)
    non_uniform_out = sum(_non_uniform(obj.scale) for obj in manifest.objects)

    report = {
        "command": "placements",
        "input": str(input_path),
        "output": str(output_path),
        "tile": tile,
        "schema_version": SCHEMA_VERSION,
        "objects_in": len(raw.objects),
        "objects_out": len(manifest.objects),
        "non_uniform_scale_objects_in": non_uniform_in,
        "non_uniform_scale_objects": non_uniform_out,
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    cache_path = output_path.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    key = str(output_path)
    params = {"schema_version": SCHEMA_VERSION, "bbox": bbox, "tile": tile}
    entry = cache.get(key)
    if (
        not force
        and entry
        and entry.get("params") == params
        and is_fresh(entry, input_path)
        and output_path.exists()
    ):
        report["skipped"] = True
        return report

    write_json(output_path, manifest.model_dump(exclude_none=True))
    cache[key] = {**fingerprint(input_path), "params": params}
    save_cache(cache_path, cache)
    report["skipped"] = False
    return report
