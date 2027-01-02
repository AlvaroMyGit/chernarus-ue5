"""Cross-check CLE instances against streamed raw WRP placements.

The placement stream is never accumulated.  A small horizontal grid contains
instance indices, and each placement only visits the grid cells intersecting
its search radius.  Votes are per instance and model, so a model with several
nearby objects still receives only one vote from that instance.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from pydantic import TypeAdapter

_EXTRACT_DIR = Path(__file__).resolve().parents[1] / "01_extract"
if str(_EXTRACT_DIR) not in sys.path:
    sys.path.insert(0, str(_EXTRACT_DIR))

from common import write_json
from raw_stream import RawManifestReader

from cle_models import LootInstance, LootInstancesManifest


_ModelMapAdapter = TypeAdapter(Dict[str, str])
_NUMBER = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)


def _validate_model_map(value) -> Dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("model map must be a flat JSON object with string values")
    for group, model in value.items():
        if not isinstance(group, str) or not isinstance(model, str) or not model:
            raise ValueError("model map values must be non-empty strings")
    return _ModelMapAdapter.validate_python(value)


def _check_output_safety(
    output_path: Path, instances_path: Path, placements_path: Path
) -> None:
    """Refuse input aliases and invalid existing outputs before reading inputs."""

    output_resolved = output_path.resolve()
    for input_path in (instances_path, placements_path):
        if output_resolved == input_path.resolve():
            raise ValueError(f"refusing to overwrite input with output: {output_path}")
        try:
            if output_path.exists() and input_path.exists() and output_path.samefile(input_path):
                raise ValueError(f"refusing to overwrite input with output: {output_path}")
        except OSError:
            # Resolved-path comparison above still covers missing paths.  A
            # permission or stat failure is handled by the subsequent read.
            pass

    if output_path.is_symlink():
        raise ValueError(f"refusing to overwrite output symlink: {output_path}")
    if not output_path.exists():
        return
    if not output_path.is_file():
        raise ValueError(f"output must be a file: {output_path}")
    try:
        existing = json.loads(output_path.read_text(encoding="utf-8"))
        _validate_model_map(existing)
    except (OSError, ValueError, TypeError) as error:
        raise ValueError(
            f"{output_path}: existing output is not a valid model map: {error}"
        ) from error


def _plain_float(value, message: str) -> float:
    if isinstance(value, str) and not _NUMBER.fullmatch(value.strip()):
        raise ValueError(message)
    try:
        return float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(message) from error


def _positive_radius(value: float) -> float:
    message = "radius must be a positive finite number"
    result = _plain_float(value, message)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(message)
    return result


def _match_threshold(value: float) -> float:
    message = "min-match must be between 0 and 1"
    result = _plain_float(value, message)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError(message)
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
    model_names: Optional[Dict[str, str]] = None,
) -> Iterator[Tuple[object, int, float]]:
    """Stream each nearby placement/instance pair exactly once."""

    reader = RawManifestReader(placements_path)
    try:
        for placement in reader:
            if not all(math.isfinite(value) for value in placement.position):
                raise ValueError(f"{placements_path}: placement {placement.id!r}: non-finite position")
            model_key = placement.type.casefold()
            if model_names is not None:
                # Record spelling for every placement, not only nearby ones:
                # the first spelling in the file is the output contract.
                model_names.setdefault(model_key, placement.type)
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
    # This must precede _load_instances and RawManifestReader, including for a
    # dry run.  In particular, an output alias can never truncate an input.
    _check_output_safety(output_path, instances_path, placements_path)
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

    # Keys are case-folded model identities.  The separate spelling map keeps
    # the first spelling encountered in the placements file for output.
    instance_stats: List[Dict[str, dict]] = [dict() for _ in instances]
    model_names: Dict[str, str] = {}
    for placement, index, distance in _iter_nearby_placements(
        placements_path, grid, instances, radius, model_names
    ):
        model_key = placement.type.casefold()
        stats = instance_stats[index].get(model_key)
        if stats is None:
            stats = _new_stats()
            instance_stats[index][model_key] = stats
        stats["count"] += 1
        stats["distance_sum"] += distance

    # Aggregate one vote per instance/model.  Distance is the mean over all
    # nearby placement pairs for that model; the vote count is not inflated by
    # multiple objects of the same model near one instance.
    group_info: Dict[str, dict] = {}
    for index, instance in enumerate(instances):
        info = group_info.setdefault(instance.group, {"instances": 0, "models": {}})
        info["instances"] += 1
        for model_key, stats in instance_stats[index].items():
            model_info = info["models"].setdefault(
                model_key,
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
            placements_path, grid, instances, radius, model_names
        ):
            instance = instances[index]
            if winners.get(instance.group) == placement.type.casefold():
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
    model_map = {
        group: model_names[winners[group]]
        for group in sorted(winners)
    }
    _validate_model_map(model_map)
    report["model_map"] = model_map
    if report["success"] and not dry_run:
        write_json(output_path, model_map)
        report["written"] = True
    report["output"] = str(output_path)
    return report
