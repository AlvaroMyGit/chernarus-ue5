"""Placements pipeline: raw DayZ JSON -> validated UE5 manifest.

Batch runs are idempotent and resumable: outputs are skipped when the source
fingerprint is unchanged (hash/mtime cache), and every run supports dry-run,
bbox spatial filtering, and sandbox labeling (see AGENTS.md sections 3 and 6).
"""

from pathlib import Path
from typing import List, Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, load_json, save_cache, write_json
from models import PlacementsManifest, PlacementUE5, RawManifest
from tiles import resolve_tile
from transform import dayz_orientation_to_ue5, position_dayz_to_ue5


def in_bbox(position: Sequence[float], bbox: Sequence[float]) -> bool:
    """bbox is (minX, minZ, maxX, maxZ) in DayZ meters (X east, Z north)."""
    min_x, min_z, max_x, max_z = bbox
    return min_x <= position[0] <= max_x and min_z <= position[2] <= max_z


def build_ue5_manifest(
    raw: RawManifest, tile: str, bbox: Optional[Sequence[float]] = None
) -> PlacementsManifest:
    objects: List[PlacementUE5] = []
    for obj in raw.objects:
        if bbox is not None and not in_bbox(obj.position, bbox):
            continue
        objects.append(
            PlacementUE5(
                id=obj.id,
                type=obj.type,
                position=position_dayz_to_ue5(obj.position),
                orientation_ue5=dayz_orientation_to_ue5(obj.orientation_dayz),
                scale=obj.scale,
            )
        )
    return PlacementsManifest(tile=tile, objects=objects)


def run_placements(
    input_path: Path,
    output_path: Path,
    bbox: Optional[Sequence[float]] = None,
    sandbox: bool = False,
    dry_run: bool = False,
    force: bool = False,
    tile_name: Optional[str] = None,
    tiles: Optional[dict] = None,
) -> dict:
    raw = RawManifest.model_validate(load_json(input_path))
    tile, bbox = resolve_tile(raw.tile, tile_name, bbox, sandbox, tiles or {})
    manifest = build_ue5_manifest(raw, tile, bbox)

    report = {
        "command": "placements",
        "input": str(input_path),
        "output": str(output_path),
        "tile": tile,
        "objects_in": len(raw.objects),
        "objects_out": len(manifest.objects),
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    cache_path = output_path.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    key = str(output_path)
    if not force and is_fresh(cache.get(key), input_path) and output_path.exists():
        report["skipped"] = True
        return report

    write_json(output_path, manifest.model_dump())
    cache[key] = fingerprint(input_path)
    save_cache(cache_path, cache)
    report["skipped"] = False
    return report
