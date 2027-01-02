"""Stream a WRP into a small, deterministic island census report.

Only distinct-model and per-cell aggregates are retained.  Object records are
never collected or written individually.  The external WRP reader remains the
source of the binary parsing; this module adapts its records and validates the
final report before writing it.
"""

from __future__ import annotations

import json
import math
import os
import runpy
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal, Optional, Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, save_cache
from tiles import load_tiles, resolve_tile
from transform import config
from wrp_dump import in_bbox, load_wrp_class, normalize_bbox, normalize_transform

# The A3 resolver and path normalizer live in a sibling, non-package folder.
_CONVERT_DIR = Path(__file__).resolve().parents[1] / "02_blender_convert"
if str(_CONVERT_DIR) not in sys.path:
    sys.path.insert(0, str(_CONVERT_DIR))

from convert_common import write_json_atomic  # noqa: E402
from model_list import ModelsList  # noqa: E402
from paths import model_key, normalize_model_path  # noqa: E402
from resolve import UnpackedResolver  # noqa: E402

GROUPS = ("vegetation", "roads", "rocks", "structures", "other")
LIST_STATUSES = ("ok", "failed", "absent")
SCHEMA_VERSION = 2


class _ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Extent(_ReportModel):
    min_x: FiniteFloat
    max_x: FiniteFloat
    min_z: FiniteFloat
    max_z: FiniteFloat

    @model_validator(mode="after")
    def _ordered(self):
        if self.min_x > self.max_x or self.min_z > self.max_z:
            raise ValueError("extent minimums must not exceed maximums")
        return self


class ScaleBounds(_ReportModel):
    min: list[FiniteFloat] = Field(min_length=3, max_length=3)
    max: list[FiniteFloat] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def _ordered(self):
        if any(low > high for low, high in zip(self.min, self.max)):
            raise ValueError("scale minimums must not exceed maximums")
        return self


class Summary(_ReportModel):
    object_count: int = Field(ge=0)
    model_count: int = Field(ge=0)
    degenerate_count: int = Field(ge=0)
    mirrored_count: int = Field(ge=0)
    extent: Optional[Extent]
    scale: Optional[ScaleBounds]


class CountRow(_ReportModel):
    models: int = Field(ge=0)
    objects: int = Field(ge=0)


class GroupCounts(_ReportModel):
    vegetation: CountRow
    roads: CountRow
    rocks: CountRow
    structures: CountRow
    other: CountRow


class ModelRow(_ReportModel):
    model: str = Field(min_length=1)
    objects: int = Field(ge=1)
    category: str = Field(min_length=1)
    group: str = Field(min_length=1)
    status: str = Field(min_length=1)
    resolvable: Optional[bool] = None

    @field_validator("group")
    @classmethod
    def _group_is_known(cls, value: str) -> str:
        # Keep in step with the enum in tools/schemas/census.schema.json.
        if value not in GROUPS:
            raise ValueError(f"unknown model group: {value}")
        return value


class UnresolvedRow(_ReportModel):
    category: str = Field(min_length=1)
    models: int = Field(ge=1)
    objects: int = Field(ge=1)


class CellRow(_ReportModel):
    row: int
    col: int
    objects: int = Field(ge=1)


class CellStats(_ReportModel):
    maximum: int = Field(ge=0)
    p50: FiniteFloat = Field(ge=0)
    p95: FiniteFloat = Field(ge=0)
    p99: FiniteFloat = Field(ge=0)
    busiest: list[CellRow] = Field(max_length=20)


class Cells(_ReportModel):
    cell_size_m: FiniteFloat = Field(gt=0)
    non_empty_cells: int = Field(ge=0)
    all: CellStats
    vegetation: CellStats


class TopModel(_ReportModel):
    model: str = Field(min_length=1)
    objects: int = Field(ge=1)


class AssetPathCollision(_ReportModel):
    asset_path: str = Field(min_length=1)
    models: list[str] = Field(min_length=2)


class OtherObjectRow(_ReportModel):
    model: str = Field(min_length=1)
    category: str = Field(min_length=1)
    objects: int = Field(ge=1)


class CensusReport(_ReportModel):
    schema_version: Literal[2] = SCHEMA_VERSION
    summary: Summary
    groups: GroupCounts
    categories: dict[str, CountRow]
    models: list[ModelRow]
    asset_path_collisions: list[AssetPathCollision]
    invalid_asset_names: list[str]
    other_objects: list[OtherObjectRow]
    unresolved_folders: list[UnresolvedRow]
    cells: Cells
    models_per_object_top: list[TopModel]

    @model_validator(mode="after")
    def _counts_match(self):
        if self.summary.model_count != len(self.models):
            raise ValueError("model_count does not match the models array")
        if self.summary.object_count != sum(row.objects for row in self.models):
            raise ValueError("object_count does not match the models array")
        if len(self.models_per_object_top) > 20:
            raise ValueError("models_per_object_top cannot exceed 20 rows")
        return self


def normalize_census_model(value: str) -> str:
    """Return the A3 case/separator-insensitive identity for a model path."""

    return model_key(value)


def category_for_model(value: str) -> str:
    """Return the first three path parts, or two for short paths."""

    parts = normalize_census_model(value).split("/")
    return "/".join(parts[:3] if len(parts) > 3 else parts[:2])


def group_for_model(value: str) -> str:
    """Classify a normalized model path using the census grouping table."""

    parts = normalize_census_model(value).split("/")
    if len(parts) >= 3 and parts[0] == "dz":
        if parts[1] == "plants":
            return "vegetation"
        if parts[1] == "rocks":
            return "rocks"
    is_structure = (
        len(parts) >= 2
        and parts[0] == "dz"
        and parts[1].startswith("structures")
    )
    if is_structure:
        if "roads" in parts[1:-1]:
            return "roads"
        return "structures"
    return "other"


def classify_model(value: str) -> tuple[str, str]:
    """Return ``(category, group)`` for a model path."""

    normalized = normalize_census_model(value)
    return category_for_model(normalized), group_for_model(normalized)


def _load_mesh_asset_path():
    """Load the B4 pure helper without starting its Unreal entry point."""

    script = (
        Path(__file__).resolve().parents[2]
        / "ChernarusUE5"
        / "Content"
        / "Python"
        / "assemble_world.py"
    )
    saved = sys.modules.get("unreal")
    sys.modules.pop("unreal", None)
    try:
        namespace = runpy.run_path(
            str(script), init_globals={"ASSEMBLE_WORLD_IMPORT_ONLY": True}
        )
        return namespace["mesh_asset_path"]
    finally:
        if saved is not None:
            sys.modules["unreal"] = saved
        else:
            sys.modules.pop("unreal", None)


def _asset_path_diagnostics(model_rows: Sequence[dict]) -> tuple[list[dict], list[str]]:
    mesh_asset_path = _load_mesh_asset_path()
    by_path: dict[str, list[str]] = {}
    invalid: list[str] = []
    for row in model_rows:
        model = row["model"]
        asset_path = mesh_asset_path(model)
        if asset_path is None:
            invalid.append(model)
        else:
            by_path.setdefault(asset_path, []).append(model)
    collisions = [
        {"asset_path": asset_path, "models": sorted(models)}
        for asset_path, models in sorted(by_path.items())
        if len(models) > 1
    ]
    return collisions, sorted(invalid)


def _list_model_path(value: str) -> str:
    """Return the lower-case DayZ spelling accepted by the A3 list model."""

    return normalize_model_path(value).lower().replace("/", "\\")


def _build_models_list(
    model_rows: Sequence[dict],
    groups: Sequence[str] = (),
    statuses: Sequence[str] = (),
    resolvable_only: bool = False,
    limit: Optional[int] = None,
) -> ModelsList:
    selected = [
        row
        for row in model_rows
        if (not groups or row["group"] in groups)
        and (not statuses or row["status"] in statuses)
        and (not resolvable_only or row["resolvable"] is True)
    ]
    if limit is not None:
        selected = sorted(
            selected, key=lambda row: (-row["objects"], _list_model_path(row["model"]))
        )[:limit]
    rows = [
        {"model": _list_model_path(row["model"]), "object_count": row["objects"]}
        for row in selected
    ]
    rows.sort(key=lambda row: row["model"])
    return ModelsList.model_validate(
        {
            "schema_version": 1,
            "object_count": sum(row["object_count"] for row in rows),
            "model_count": len(rows),
            "models": rows,
        }
    )


def _checked_list_options(
    models_list: Optional[Path],
    models_manifest: Optional[Path],
    unpacked_root: Optional[Path],
    groups: Optional[Sequence[str]],
    statuses: Optional[Sequence[str]],
    resolvable_only: bool,
    limit: Optional[int],
) -> tuple[tuple[str, ...], tuple[str, ...], bool, Optional[int]]:
    groups = tuple(groups or ())
    statuses = tuple(statuses or ())
    unknown_groups = sorted(set(groups) - set(GROUPS))
    if unknown_groups:
        raise ValueError(f"unknown --list-group value: {unknown_groups[0]}")
    unknown_statuses = sorted(set(statuses) - set(LIST_STATUSES))
    if unknown_statuses:
        raise ValueError(f"unknown --list-status value: {unknown_statuses[0]}")
    if statuses and models_manifest is None:
        raise ValueError("--list-status requires --models-manifest")
    if resolvable_only and unpacked_root is None:
        raise ValueError("--list-resolvable-only requires --unpacked-root")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
    ):
        raise ValueError("--list-limit must be a non-negative integer")
    if (
        models_list is None
        and (groups or statuses or resolvable_only or limit is not None)
    ):
        raise ValueError("list filters require --models-list")
    return groups, statuses, bool(resolvable_only), limit


def percentile(values: Sequence[float], fraction: float) -> float:
    """Return a linearly interpolated percentile of a small count sequence."""

    if not math.isfinite(fraction) or not 0.0 <= fraction <= 1.0:
        raise ValueError("percentile fraction must be between zero and one")
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * weight)


def _checked_cell_size(value: float) -> float:
    if isinstance(value, bool):
        raise ValueError("cell size must be a positive finite number")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("cell size must be a positive finite number") from error
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError("cell size must be a positive finite number")
    return result


def cell_key(x_east_m: float, z_north_m: float, cell_size_m: float) -> tuple[int, int]:
    """Return ``(row, col)`` using the A1 shard axis convention.

    The default size delegates directly to ``config.placement_shard``.  A
    custom size uses the same floor and row/column convention without changing
    the shared coordinate configuration.
    """

    size = _checked_cell_size(cell_size_m)
    if size == config.PLACEMENT_SHARD_SIZE_M:
        return config.placement_shard(x_east_m, z_north_m)
    return (int(z_north_m // size), int(x_east_m // size))


def _cell_stats(counts: Counter) -> dict:
    values = list(counts.values())
    busiest = sorted(
        counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
    )[:20]
    return {
        "maximum": max(values, default=0),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "p99": percentile(values, 0.99),
        "busiest": [
            {"row": row, "col": col, "objects": count}
            for (row, col), count in busiest
        ],
    }


class _Accumulator:
    """Bounded aggregates for one filtered WRP pass."""

    def __init__(self, bbox: Optional[Sequence[float]], cell_size_m: float):
        self.bbox = bbox
        self.cell_size_m = cell_size_m
        self.object_count = 0
        self.degenerate_count = 0
        self.mirrored_count = 0
        self.models: dict[str, dict] = {}
        self.all_cells: Counter = Counter()
        self.vegetation_cells: Counter = Counter()
        self.min_x = math.inf
        self.max_x = -math.inf
        self.min_z = math.inf
        self.max_z = -math.inf
        self.min_scale = [math.inf, math.inf, math.inf]
        self.max_scale = [-math.inf, -math.inf, -math.inf]
        self.scale_seen = False

    def add(self, record, model_name: str) -> None:
        matrix = record["m"]
        if len(matrix) != 12:
            raise ValueError(f"expected a 12-component WRP transform, got {len(matrix)}")
        try:
            values = [float(value) for value in matrix]
        except (TypeError, ValueError) as error:
            raise ValueError("WRP transform contains a non-numeric value") from error
        position = values[9:12]
        if not all(math.isfinite(value) for value in position):
            raise ValueError("WRP object position contains a non-finite value")
        if self.bbox is not None and not in_bbox(position, self.bbox):
            return

        normalized = normalize_census_model(str(model_name))
        category, group = classify_model(normalized)
        self.object_count += 1
        self.min_x = min(self.min_x, position[0])
        self.max_x = max(self.max_x, position[0])
        self.min_z = min(self.min_z, position[2])
        self.max_z = max(self.max_z, position[2])

        # A non-finite axis is degenerate just like a zero axis.  It cannot be
        # normalized, but its finite position still belongs in the census.
        if not all(math.isfinite(value) for value in values[:9]):
            degenerate = True
            scale = None
        else:
            _orientation, scale, degenerate = normalize_transform(values)
            if not all(math.isfinite(value) for value in scale):
                degenerate = True
                scale = None
        if degenerate:
            self.degenerate_count += 1
        else:
            self.mirrored_count += int(scale[0] < 0.0)
            self.scale_seen = True
            for index, value in enumerate(scale):
                self.min_scale[index] = min(self.min_scale[index], value)
                self.max_scale[index] = max(self.max_scale[index], value)

        row = self.models.setdefault(
            normalized,
            {"objects": 0, "category": category, "group": group},
        )
        row["objects"] += 1
        key = cell_key(position[0], position[2], self.cell_size_m)
        self.all_cells[key] += 1
        if group == "vegetation":
            self.vegetation_cells[key] += 1

    def report(
        self,
        statuses: dict[str, str],
        resolver: Optional[UnpackedResolver],
    ) -> dict:
        model_rows = []
        for model in sorted(self.models):
            info = self.models[model]
            resolvable = None if resolver is None else resolver.resolve(model) is not None
            model_rows.append(
                {
                    "model": model,
                    "objects": info["objects"],
                    "category": info["category"],
                    "group": info["group"],
                    "status": statuses.get(model, "absent"),
                    "resolvable": resolvable,
                }
            )

        collisions, invalid_asset_names = _asset_path_diagnostics(model_rows)
        other_objects = sorted(
            (
                {
                    "model": row["model"],
                    "category": row["category"],
                    "objects": row["objects"],
                }
                for row in model_rows
                if row["group"] == "other" and row["objects"] >= 1
            ),
            key=lambda row: (-row["objects"], row["model"]),
        )

        groups = {name: {"models": 0, "objects": 0} for name in GROUPS}
        categories: dict[str, dict] = {}
        unresolved: dict[str, dict] = {}
        for row in model_rows:
            group = groups[row["group"]]
            group["models"] += 1
            group["objects"] += row["objects"]
            category = categories.setdefault(
                row["category"], {"models": 0, "objects": 0}
            )
            category["models"] += 1
            category["objects"] += row["objects"]
            if row["resolvable"] is False:
                folder = unresolved.setdefault(
                    row["category"], {"models": 0, "objects": 0}
                )
                folder["models"] += 1
                folder["objects"] += row["objects"]

        categories = {key: categories[key] for key in sorted(categories)}
        unresolved_folders = [
            {"category": key, **unresolved[key]} for key in sorted(unresolved)
        ]
        top = sorted(model_rows, key=lambda row: (-row["objects"], row["model"]))[:20]
        extent = None
        if self.object_count:
            extent = {
                "min_x": self.min_x,
                "max_x": self.max_x,
                "min_z": self.min_z,
                "max_z": self.max_z,
            }
        scale = None
        if self.scale_seen:
            scale = {"min": self.min_scale, "max": self.max_scale}
        report = {
            "schema_version": SCHEMA_VERSION,
            "summary": {
                "object_count": self.object_count,
                "model_count": len(model_rows),
                "degenerate_count": self.degenerate_count,
                "mirrored_count": self.mirrored_count,
                "extent": extent,
                "scale": scale,
            },
            "groups": groups,
            "categories": categories,
            "models": model_rows,
            "asset_path_collisions": collisions,
            "invalid_asset_names": invalid_asset_names,
            "other_objects": other_objects,
            "unresolved_folders": unresolved_folders,
            "cells": {
                "cell_size_m": self.cell_size_m,
                "non_empty_cells": len(self.all_cells),
                "all": _cell_stats(self.all_cells),
                "vegetation": _cell_stats(self.vegetation_cells),
            },
            "models_per_object_top": [
                {"model": row["model"], "objects": row["objects"]} for row in top
            ],
        }
        return CensusReport.model_validate(report).model_dump(mode="json")


def _load_statuses(path: Optional[Path]) -> dict[str, str]:
    if path is None:
        return {}
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"models manifest not found: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"could not read models manifest: {path}") from error
    if not isinstance(document, dict) or not isinstance(document.get("models"), list):
        raise ValueError("models manifest must contain a models array")
    if "schema_version" in document and document["schema_version"] != 1:
        raise ValueError("unsupported models manifest schema version")
    statuses: dict[str, str] = {}
    for row in document["models"]:
        if not isinstance(row, dict) or "model" not in row or "status" not in row:
            raise ValueError("each models manifest row needs model and status")
        status = row["status"]
        if not isinstance(status, str) or not status:
            raise ValueError("models manifest status must be a non-empty string")
        try:
            key = model_key(row["model"])
        except (TypeError, ValueError) as error:
            raise ValueError(f"invalid model path in models manifest: {row['model']!r}") from error
        if key in statuses and statuses[key] != status:
            raise ValueError(f"conflicting statuses for model: {row['model']!r}")
        statuses[key] = status
    return statuses


def _unpacked_fingerprint(root: Path) -> list[list]:
    """Fingerprint the archive headers (.txt) the resolver indexes.

    Unpacking one more archive adds a header, so the cached report is no longer
    reused. Files added inside an archive folder that already has a header are not
    seen: rerun with --force after that.
    """
    root = Path(root).resolve()
    rows = []
    for path in root.rglob("*.txt"):
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        rows.append([path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns])
    rows.sort()
    return rows


def _make_resolver(path: Optional[Path]) -> Optional[UnpackedResolver]:
    if path is None:
        return None
    try:
        return UnpackedResolver(Path(path))
    except Exception as error:
        raise ValueError(f"could not index unpacked archives: {path}") from error


def _check_existing_output(output: Path) -> None:
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError(f"census output must be a regular file: {output}")
    if not output.exists():
        return
    try:
        document = json.loads(output.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized census output: {output}") from error
    if not isinstance(document, dict) or "schema_version" not in document:
        raise ValueError(f"refusing to overwrite unrecognized census output: {output}")
    if document["schema_version"] != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported census schema version {document['schema_version']!r} "
            f"(need {SCHEMA_VERSION}): {output}"
        )
    try:
        CensusReport.model_validate(document)
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized census output: {output}") from error


def _check_models_list_output(output: Path) -> None:
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError(f"models list output must be a regular file: {output}")
    if not output.exists():
        return
    try:
        ModelsList.model_validate_json(output.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized models list: {output}") from error


def _write_models_list(output: Path, models: ModelsList) -> None:
    validated = ModelsList.model_validate(models.model_dump(mode="json"))
    write_json_atomic(output, validated.model_dump(mode="json"))


def _write_report(output: Path, report: dict) -> None:
    # Validate once more at the I/O boundary, before creating any output.
    validated = CensusReport.model_validate(report).model_dump(mode="json")
    payload = json.dumps(validated, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
    finally:
        if temporary.exists():
            temporary.unlink()


def _run_report(
    source: Path,
    output: Path,
    bbox: Optional[list[float]],
    tile_name: Optional[str],
    cell_size_m: float,
    models_manifest: Optional[Path],
    unpacked_root: Optional[Path],
    dry_run: bool,
    force: bool,
    report: Optional[dict] = None,
    skipped: bool = False,
    list_request: Optional[dict] = None,
    list_models: Optional[ModelsList] = None,
) -> dict:
    list_request = list_request or {}
    models_list = list_request.get("output")
    return {
        "command": "census",
        "source": str(source),
        "output": str(output),
        "bbox": bbox,
        "tile": tile_name,
        "cell_size_m": cell_size_m,
        "models_manifest": str(models_manifest) if models_manifest is not None else None,
        "unpacked_root": str(unpacked_root) if unpacked_root is not None else None,
        "object_count": report["summary"]["object_count"] if report else None,
        "model_count": report["summary"]["model_count"] if report else None,
        "models_list": str(models_list) if models_list is not None else None,
        "models_list_model_count": (
            list_models.model_count if list_models is not None else None
        ),
        "models_list_object_count": (
            list_models.object_count if list_models is not None else None
        ),
        "models_list_empty": (
            list_models.model_count == 0 if list_models is not None else None
        ),
        "list_groups": list(list_request.get("groups", ())),
        "list_statuses": list(list_request.get("statuses", ())),
        "list_resolvable_only": bool(list_request.get("resolvable_only", False)),
        "list_limit": list_request.get("limit"),
        "dry_run": dry_run,
        "force": force,
        "skipped": skipped,
    }


def run_census(
    source: Path,
    output: Path,
    reader_path: Optional[Path] = None,
    models_manifest: Optional[Path] = None,
    unpacked_root: Optional[Path] = None,
    bbox: Optional[Sequence[float]] = None,
    tile_name: Optional[str] = None,
    tiles: Optional[dict] = None,
    cell_size: float = 480.0,
    dry_run: bool = False,
    force: bool = False,
    models_list: Optional[Path] = None,
    list_groups: Optional[Sequence[str]] = None,
    list_statuses: Optional[Sequence[str]] = None,
    list_resolvable_only: bool = False,
    list_limit: Optional[int] = None,
) -> dict:
    """Census one WRP, optionally filtered, and write validated JSON outputs."""

    source = Path(source)
    output = Path(output)
    models_manifest = Path(models_manifest) if models_manifest is not None else None
    unpacked_root = Path(unpacked_root) if unpacked_root is not None else None
    models_list = Path(models_list) if models_list is not None else None
    list_groups, list_statuses, list_resolvable_only, list_limit = _checked_list_options(
        models_list,
        models_manifest,
        unpacked_root,
        list_groups,
        list_statuses,
        list_resolvable_only,
        list_limit,
    )
    list_request = {
        "output": models_list,
        "groups": list_groups,
        "statuses": list_statuses,
        "resolvable_only": list_resolvable_only,
        "limit": list_limit,
    }
    if not source.is_file():
        raise ValueError(f"source WRP not found: {source}")
    if source.resolve() == output.resolve():
        raise ValueError("output must not overwrite the source WRP")
    if models_list is not None:
        protected = {source.resolve(), output.resolve()}
        if models_manifest is not None:
            protected.add(models_manifest.resolve())
        if models_list.resolve() in protected:
            raise ValueError("models list output must not overwrite an input or the report")
    if reader_path is not None and not Path(reader_path).is_dir():
        raise ValueError(f"WRP reader directory not found: {reader_path}")
    if unpacked_root is not None and not unpacked_root.is_dir():
        raise ValueError(f"unpacked root is not a directory: {unpacked_root}")
    cell_size_m = _checked_cell_size(cell_size)
    if tile_name is not None and tiles is None:
        tiles = load_tiles()
    _raw_tile, resolved_bbox = resolve_tile(
        source.stem, tile_name, bbox, False, tiles or {}
    )
    normalized_bbox = normalize_bbox(resolved_bbox)
    if normalized_bbox is not None and not all(
        math.isfinite(value) for value in normalized_bbox
    ):
        raise ValueError("bbox contains a non-finite value")
    _check_existing_output(output)
    if models_list is not None:
        _check_models_list_output(models_list)
    manifest_statuses = _load_statuses(models_manifest)
    resolver = _make_resolver(unpacked_root)

    if dry_run:
        return _run_report(
            source,
            output,
            normalized_bbox,
            tile_name,
            cell_size_m,
            models_manifest,
            unpacked_root,
            True,
            force,
            list_request=list_request,
        )

    cache_path = output.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    cache_key = str(output)
    request = {
        "schema_version": SCHEMA_VERSION,
        "bbox": normalized_bbox,
        "tile": tile_name,
        "cell_size_m": cell_size_m,
        "models_manifest": (
            fingerprint(models_manifest) if models_manifest is not None else None
        ),
        "unpacked_root": (
            str(unpacked_root.resolve()) if unpacked_root is not None else None
        ),
        "unpacked_headers": (
            _unpacked_fingerprint(unpacked_root) if unpacked_root is not None else None
        ),
    }
    entry = cache.get(cache_key)
    if (
        not force
        and entry
        and entry.get("request") == request
        and output.is_file()
        and is_fresh(entry, source)
    ):
        try:
            cached_report = CensusReport.model_validate_json(
                output.read_text(encoding="utf-8")
            ).model_dump(mode="json")
        except Exception:
            cached_report = None
        if cached_report is not None and entry.get("report") == cached_report:
            list_models = None
            if models_list is not None:
                list_models = _build_models_list(
                    cached_report["models"],
                    list_groups,
                    list_statuses,
                    list_resolvable_only,
                    list_limit,
                )
                _write_models_list(models_list, list_models)
            return _run_report(
                source,
                output,
                normalized_bbox,
                tile_name,
                cell_size_m,
                models_manifest,
                unpacked_root,
                False,
                force,
                cached_report,
                skipped=True,
                list_request=list_request,
                list_models=list_models,
            )
    if output.exists() and not force:
        raise ValueError(f"output exists and is not fresh; rerun with --force: {output}")

    try:
        Wrp = load_wrp_class(reader_path)
        world = Wrp.load(
            str(source),
            want_objects=True,
            want_roads=False,
            want_mapinfo=False,
            progress=lambda *args: None,
        )
        accumulator = _Accumulator(normalized_bbox, cell_size_m)
        # Do not copy world.objects: the reader may provide an iterator, and
        # even a list is consumed one record at a time here.
        for record in world.objects:
            try:
                model_name = world.models[int(record["model"])]
            except (KeyError, IndexError, TypeError, ValueError) as error:
                raise ValueError("WRP object has an invalid model index") from error
            accumulator.add(record, model_name)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(f"could not census WRP {source}: {error}") from error

    report = accumulator.report(manifest_statuses, resolver)
    list_models = None
    if models_list is not None:
        list_models = _build_models_list(
            report["models"],
            list_groups,
            list_statuses,
            list_resolvable_only,
            list_limit,
        )
    _write_report(output, report)
    if list_models is not None:
        _write_models_list(models_list, list_models)
    cache[cache_key] = {
        **fingerprint(source),
        "request": request,
        "report": report,
    }
    save_cache(cache_path, cache)
    return _run_report(
        source,
        output,
        normalized_bbox,
        tile_name,
        cell_size_m,
        models_manifest,
        unpacked_root,
        False,
        force,
        report,
        list_request=list_request,
        list_models=list_models,
    )
