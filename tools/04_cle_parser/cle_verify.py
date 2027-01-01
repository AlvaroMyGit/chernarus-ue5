"""Cross-check CLE instances against streamed raw WRP placements.

The placement stream is never accumulated.  A small horizontal grid contains
instance indices, and each placement only visits the grid cells intersecting
its search radius.  Votes are per instance and model, so a model with several
nearby objects still receives only one vote from that instance.
"""

from __future__ import annotations

import math
import statistics
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Sequence, Tuple

from pydantic import TypeAdapter

_EXTRACT_DIR = Path(__file__).resolve().parents[1] / "01_extract"
if str(_EXTRACT_DIR) not in sys.path:
    sys.path.insert(0, str(_EXTRACT_DIR))

from common import write_json
from raw_stream import RawManifestReader

from cle_models import LootInstance, LootInstancesManifest


_ModelMapAdapter = TypeAdapter(Dict[str, str])


def _positive_radius(value: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("radius must be a positive finite number") from error
    if not math.isfinite(result) or result <= 0:
        raise ValueError("radius must be a positive finite number")
    return result


def _match_threshold(value: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("min-match must be between 0 and 1") from error
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError("min-match must be between 0 and 1")
    return result


def _load_instances(path: Path) -> LootInstancesManifest:
    try:
        return LootInstancesManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: instances: {error}") from error


def _cell(value: float, size: float) -> int:
    return math.floor(value / size)


def _nearby_instances(
    grid: Dict[Tuple[int, int], List[int]],
    position: Sequence[float],
    radius: float,
) -> List[int]:
    """Return instance indices in all grid cells touching the radius."""

    min_x = _cell(position[0] - radius, radius)
    max_x = _cell(position[0] + radius, radius)
    min_z = _cell(position[2] - radius, radius)
    max_z = _cell(position[2] + radius, radius)
    result: List[int] = []
    for cell_x in range(min_x, max_x + 1):
        for cell_z in range(min_z, max_z + 1):
            result.extend(grid.get((cell_x, cell_z), ()))
    return result


def _iter_nearby_placements(
    placements_path: Path,
    grid: Dict[Tuple[int, int], List[int]],
    instances: Sequence[LootInstance],
    radius: float,
) -> Iterator[Tuple[object, int, float]]:
    """Stream each nearby placement/instance pair exactly once."""

    reader = RawManifestReader(placements_path)
    try:
        for placement in reader:
            if not all(math.isfinite(value) for value in placement.position):
                raise ValueError(f"{placements_path}: placement {placement.id!r}: non-finite position")
            for index in _nearby_instances(grid, placement.position, radius):
                instance = instances[index]
                dx = placement.position[0] - instance.position[0]
                dz = placement.position[2] - instance.position[2]
                distance = math.hypot(dx, dz)
                if distance <= radius:
                    yield placement, index, distance
    finally:
        reader.close()


def _new_stats() -> dict:
    return {"count": 0, "distance_sum": 0.0}


def _offset_summary(offsets: List[float]) -> dict:
    if not offsets:
        return {"min": None, "median": None, "max": None}
    return {
        "min": min(offsets),
        "median": float(statistics.median(offsets)),
        "max": max(offsets),
    }


def _base_report(
    instances: int,
    verified: int,
    unmatched_groups: List[str],
    ties: List[str],
    single_instance_groups: List[str],
    offsets: List[float],
    radius: float,
    min_match: float,
    dry_run: bool,
) -> dict:
    ratio = verified / instances if instances else 0.0
    offset_summary = _offset_summary(offsets)
    success = instances > 0 and ratio >= min_match
    return {
        "command": "verify-instances",
        "instances": instances,
        "verified": verified,
        "match_ratio": ratio,
        "unmatched_groups": unmatched_groups,
        "ties": ties,
        "single_instance_groups": single_instance_groups,
        "vertical_offset": offset_summary,
        "radius": radius,
        "min_match": min_match,
        "dry_run": bool(dry_run),
        "success": success,
        "exit_code": 0 if success else 1,
        "written": False,
    }


def run_verify_instances(
    instances_path: Path,
    placements_path: Path,
    output_path: Path,
    radius: float = 0.05,
    min_match: float = 0.95,
    dry_run: bool = False,
) -> dict:
    """Learn group/model mappings and verify instances in streaming passes."""

    instances_path = Path(instances_path)
    placements_path = Path(placements_path)
    output_path = Path(output_path)
    radius = _positive_radius(radius)
    min_match = _match_threshold(min_match)
    manifest = _load_instances(instances_path)
    instances = manifest.instances

    if not instances:
        report = _base_report(0, 0, [], [], [], [], radius, min_match, dry_run)
        report["model_map"] = {}
        report["output"] = str(output_path)
        return report

    # The grid contains instance indices only.  Placements are consumed one at
    # a time by RawManifestReader and are never retained in a list.
    grid: Dict[Tuple[int, int], List[int]] = {}
    for index, instance in enumerate(instances):
        key = (_cell(instance.position[0], radius), _cell(instance.position[2], radius))
        grid.setdefault(key, []).append(index)

    # instance_stats[index][model] contains distance information for all
    # nearby placements of that model.  The vote is added later, once per
    # instance/model pair.
    instance_stats: List[Dict[str, dict]] = [dict() for _ in instances]
    for placement, index, distance in _iter_nearby_placements(
        placements_path, grid, instances, radius
    ):
        model = placement.type
        stats = instance_stats[index].get(model)
        if stats is None:
            stats = _new_stats()
            instance_stats[index][model] = stats
        stats["count"] += 1
        stats["distance_sum"] += distance

    # Aggregate one vote per instance/model.  Distance is the mean over all
    # nearby placement pairs for that model; the vote count is not inflated by
    # multiple objects of the same model near one instance.
    group_info: Dict[str, dict] = {}
    for index, instance in enumerate(instances):
        info = group_info.setdefault(instance.group, {"instances": 0, "models": {}})
        info["instances"] += 1
        for model, stats in instance_stats[index].items():
            model_info = info["models"].setdefault(
                model,
                {"votes": 0, "distance_sum": 0.0, "distance_count": 0},
            )
            model_info["votes"] += 1
            model_info["distance_sum"] += stats["distance_sum"]
            model_info["distance_count"] += stats["count"]

    winners: Dict[str, str] = {}
    unmatched_groups: List[str] = []
    ties: List[str] = []
    single_instance_groups: List[str] = []
    for group in sorted(group_info):
        info = group_info[group]
        if info["instances"] == 1:
            single_instance_groups.append(group)
        models = info["models"]
        if not models:
            unmatched_groups.append(group)
            continue
        most_votes = max(model["votes"] for model in models.values())
        tied = sorted(
            model for model, model_info in models.items() if model_info["votes"] == most_votes
        )
        if len(tied) > 1:
            ties.append(group)
        winners[group] = min(
            tied,
            key=lambda model: (
                models[model]["distance_sum"] / models[model]["distance_count"],
                model,
            ),
        )

    verified = 0
    for index, instance in enumerate(instances):
        selected = winners.get(instance.group)
        if selected is not None and selected in instance_stats[index]:
            verified += 1

    # A verified pair is every nearby placement of the selected model for an
    # instance.  A second streaming pass avoids retaining millions of placement
    # records merely to calculate these vertical statistics.
    offsets: List[float] = []
    if winners:
        for placement, index, _distance in _iter_nearby_placements(
            placements_path, grid, instances, radius
        ):
            instance = instances[index]
            if winners.get(instance.group) == placement.type:
                offsets.append(placement.position[1] - instance.position[1])

    report = _base_report(
        len(instances),
        verified,
        unmatched_groups,
        ties,
        single_instance_groups,
        offsets,
        radius,
        min_match,
        dry_run,
    )
    model_map = {group: winners[group] for group in sorted(winners)}
    _ModelMapAdapter.validate_python(model_map)
    report["model_map"] = model_map
    if report["success"] and not dry_run:
        write_json(output_path, model_map)
        report["written"] = True
    report["output"] = str(output_path)
    return report
