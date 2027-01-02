"""Build the south-up cell material table and its north-up 16-bit preview."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_HERE = Path(__file__).resolve().parent
_MATERIALS_DIR = _HERE.parent / "05_materials"
if str(_MATERIALS_DIR) not in sys.path:
    sys.path.insert(0, str(_MATERIALS_DIR))

from material_common import (  # noqa: E402
    safe_output_path,
    validate_json_schema,
    write_json_atomic,
)
from ground_layers import (  # noqa: E402
    LAYER_ID_PATTERN,
    GroundLayers,
    normalize_material_name,
    parse_ground_material_name,
)

TOOL_VERSION = "1.0.0"
CELL_LAYERS_FILENAME = "cell_layers.json"
CELL_PNG_FILENAME = "cell_layers.png"
MARKER_FILENAME = ".ground_cells_pipeline.json"
CELL_ORIENTATION = "row 0 = south edge, column 0 = west edge"
PNG_ORIENTATION = "north-up; row 0 = north"
INVALID_PNG_VALUE = 65535


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class MaterialRow(ContractModel):
    name: str = Field(min_length=1)
    layers: list[Optional[str]] = Field(min_length=6, max_length=6)

    @field_validator("layers")
    @classmethod
    def _layer_ids(cls, values: list[Optional[str]]) -> list[Optional[str]]:
        for value in values:
            if value is not None and re.fullmatch(LAYER_ID_PATTERN, value) is None:
                raise ValueError("invalid layer id")
        return values


class CellIssue(ContractModel):
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    material_index: int = Field(ge=0)
    name: str
    reason: Literal["empty", "unparsable", "index", "unknown_layer"]
    layer: Optional[str] = None

    @field_validator("layer")
    @classmethod
    def _layer_id(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and re.fullmatch(LAYER_ID_PATTERN, value) is None:
            raise ValueError("invalid layer id")
        return value


class CellLayers(ContractModel):
    schema_version: Literal[1] = 1
    tool_version: str = Field(min_length=1)
    grid_size: int = Field(gt=0)
    grid_shape: list[int] = Field(min_length=2, max_length=2)
    cell_size_m: int = Field(gt=0)
    orientation: str
    row_major: bool
    png_orientation: str
    invalid_png_value: int
    a9_tile_grid: int = Field(gt=0)
    cells_per_tile: int = Field(gt=0)
    materials: list[MaterialRow]
    grid: list[list[int]]
    issues: list[CellIssue]

    @field_validator("orientation")
    @classmethod
    def _orientation(cls, value: str) -> str:
        if value != CELL_ORIENTATION:
            raise ValueError("incorrect cell grid orientation")
        return value

    @field_validator("png_orientation")
    @classmethod
    def _png_orientation(cls, value: str) -> str:
        if value != PNG_ORIENTATION:
            raise ValueError("incorrect cell PNG orientation")
        return value

    @field_validator("invalid_png_value")
    @classmethod
    def _invalid_value(cls, value: int) -> int:
        if value != INVALID_PNG_VALUE:
            raise ValueError("invalid cell PNG sentinel")
        return value

    @model_validator(mode="after")
    def _grid_consistency(self):
        if self.grid_shape != [self.grid_size, self.grid_size]:
            raise ValueError("cell grid shape does not match grid_size")
        if not self.row_major:
            raise ValueError("cell grid must be row-major")
        if len(self.grid) != self.grid_size:
            raise ValueError("cell grid has the wrong row count")
        names = [entry.name for entry in self.materials]
        if len(names) != len(set(names)):
            raise ValueError("cell material names must be unique")
        for row in self.grid:
            if len(row) != self.grid_size:
                raise ValueError("cell grid has the wrong column count")
            for index in row:
                if index < -1 or index >= len(self.materials):
                    raise ValueError("cell grid index is outside the material table")
        for issue in self.issues:
            if issue.row >= self.grid_size or issue.column >= self.grid_size:
                raise ValueError("cell issue is outside the grid")
        return self


def _display_name(value: str) -> str:
    try:
        return normalize_material_name(value)
    except ValueError:
        normalized = value.replace("\\", "/")
        if (
            not normalized
            or normalized.startswith("/")
            or re.match(r"^[A-Za-z]:", normalized)
            or "\x00" in normalized
            or any(part in ("", ".", "..") for part in normalized.split("/"))
        ):
            return "<invalid path>"
        return normalized


def _load_known_layers(path: Optional[Path]) -> Optional[set[str]]:
    if path is None:
        return None
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        document = GroundLayers.model_validate(payload)
    except Exception as error:
        raise ValueError(f"invalid ground layers manifest {path}: {error}") from error
    return {entry.id for entry in document.layers}


def _owned_json(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(value, dict) and value.get("schema_version") == 1


def _check_cells_output(out_dir: Path) -> None:
    if out_dir.is_symlink():
        raise ValueError("cell output directory must not be a symlink")
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError("cell output must be a directory")
    if not out_dir.exists():
        return
    entries = list(out_dir.iterdir())
    if not entries or all(
        path.name == ".gitkeep" and path.is_file() and not path.is_symlink()
        for path in entries
    ):
        return
    if not _owned_json(out_dir / MARKER_FILENAME) and not _owned_json(
        out_dir / CELL_LAYERS_FILENAME
    ):
        raise ValueError(f"refusing to overwrite unrecognized cell output: {out_dir}")
    allowed = {
        CELL_LAYERS_FILENAME,
        CELL_PNG_FILENAME,
        MARKER_FILENAME,
        ".gitkeep",
    }
    for path in out_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"cell output contains a symlink: {path.name}")
        relative = path.relative_to(out_dir).as_posix()
        if path.is_dir():
            raise ValueError(f"cell output contains an unrecognized folder: {relative}")
        if not path.is_file() or relative not in allowed:
            if path.name.startswith(".") and path.suffix.lower() in {".png", ".tmp"}:
                continue
            raise ValueError(f"cell output contains an unrecognized file: {relative}")


def _write_compact_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                + "\n"
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_cell_png(out_dir: Path, grid: list[list[int]]) -> None:
    values = np.asarray(grid, dtype=np.int64)
    values = np.where(values < 0, INVALID_PNG_VALUE, values)
    if values.max(initial=0) > INVALID_PNG_VALUE:
        raise ValueError("too many cell materials for a 16-bit preview")
    # The source grid is south-up; PNG row zero is north, so reverse rows only.
    north_up = np.ascontiguousarray(np.flipud(values).astype(np.uint16))
    image = Image.fromarray(north_up, mode="I;16")
    destination = safe_output_path(out_dir, CELL_PNG_FILENAME)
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
        image.close()
        if temporary.exists():
            temporary.unlink()


def _write_cell_manifest(out_dir: Path, document: CellLayers) -> None:
    payload = document.model_dump(mode="json")
    schema_path = _HERE.parent / "schemas" / "cell_layers.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validate_json_schema(payload, schema)
    _write_compact_json(safe_output_path(out_dir, CELL_LAYERS_FILENAME), payload)


def run_cells(
    terrain_manifest: Path,
    material_index: Path,
    out_dir: Path,
    layers_json: Optional[Path] = None,
    *,
    grid_size: int = 256,
    cell_size_m: int = 60,
    a9_tile_grid: int = 32,
    cells_per_tile: int = 8,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Write cell material indices without changing their south-up JSON order."""

    for label, value in (
        ("grid size", grid_size),
        ("cell size", cell_size_m),
        ("A9 tile grid", a9_tile_grid),
        ("cells per tile", cells_per_tile),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label} must be a positive integer")
    if a9_tile_grid * cells_per_tile != grid_size:
        raise ValueError(
            f"A9 tile grid ({a9_tile_grid}) x cells per tile ({cells_per_tile}) must equal the grid size ({grid_size})"
        )
    terrain_manifest = Path(terrain_manifest)
    material_index = Path(material_index)
    out_dir = Path(out_dir)
    try:
        manifest_payload = json.loads(terrain_manifest.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid terrain manifest {terrain_manifest}: {error}") from error
    if not isinstance(manifest_payload, dict) or not isinstance(
        manifest_payload.get("materials"), list
    ):
        raise ValueError("terrain manifest needs a materials list")
    material_names = manifest_payload["materials"]
    if any(not isinstance(value, str) for value in material_names):
        raise ValueError("terrain manifest material names must be strings")
    material_metadata = manifest_payload.get("material_index")
    if isinstance(material_metadata, dict):
        orientation = material_metadata.get("npy_orientation")
        if orientation is not None and "south" not in str(orientation).casefold():
            raise ValueError("material index must be south-up")
    try:
        source_grid = np.load(material_index, allow_pickle=False)
    except Exception as error:
        raise ValueError(f"invalid material index {material_index}: {error}") from error
    if source_grid.shape != (grid_size, grid_size):
        raise ValueError(
            f"material index shape {source_grid.shape} does not match {(grid_size, grid_size)}"
        )
    if not np.issubdtype(source_grid.dtype, np.integer) or np.issubdtype(
        source_grid.dtype, np.bool_
    ):
        raise ValueError("material index must contain integers")
    if np.any(source_grid < 0):
        raise ValueError("material index cannot contain negative values")
    known_layers = _load_known_layers(layers_json)
    _check_cells_output(out_dir)

    # Parse each distinct source name once, retaining invalid names for diagnostics.
    parsed_by_source: list[dict[str, Any]] = []
    valid_by_name: dict[str, list[Optional[str]]] = {}
    for raw_name in material_names:
        if raw_name == "":
            parsed_by_source.append({"error": "empty", "name": ""})
            continue
        try:
            normalized = normalize_material_name(raw_name)
            ids = parse_ground_material_name(normalized)
        except ValueError:
            parsed_by_source.append(
                {"error": "unparsable", "name": _display_name(raw_name)}
            )
            continue
        parsed_by_source.append({"error": None, "name": normalized, "layers": ids})
        valid_by_name[normalized] = ids

    ordered_names = sorted(valid_by_name)
    if len(ordered_names) >= INVALID_PNG_VALUE:
        raise ValueError("too many distinct cell materials for a 16-bit preview")
    table_index = {name: index for index, name in enumerate(ordered_names)}
    materials = [
        MaterialRow(name=name, layers=valid_by_name[name]) for name in ordered_names
    ]

    grid: list[list[int]] = []
    issues: list[CellIssue] = []
    for row in range(grid_size):
        output_row: list[int] = []
        for column in range(grid_size):
            source_index = int(source_grid[row, column])
            if source_index >= len(parsed_by_source):
                output_row.append(-1)
                issues.append(
                    CellIssue(
                        row=row,
                        column=column,
                        material_index=source_index,
                        name="<index>",
                        reason="index",
                    )
                )
                continue
            parsed = parsed_by_source[source_index]
            if parsed["error"] is not None:
                output_row.append(-1)
                issues.append(
                    CellIssue(
                        row=row,
                        column=column,
                        material_index=source_index,
                        name=parsed["name"],
                        reason=parsed["error"],
                    )
                )
                continue
            name = parsed["name"]
            output_row.append(table_index[name])
            if known_layers is not None:
                unknown = [value for value in parsed["layers"] if value is not None and value not in known_layers]
                if unknown:
                    issues.append(
                        CellIssue(
                            row=row,
                            column=column,
                            material_index=source_index,
                            name=name,
                            reason="unknown_layer",
                            layer=unknown[0],
                        )
                    )
        grid.append(output_row)

    document = CellLayers(
        tool_version=TOOL_VERSION,
        grid_size=grid_size,
        grid_shape=[grid_size, grid_size],
        cell_size_m=cell_size_m,
        orientation=CELL_ORIENTATION,
        row_major=True,
        png_orientation=PNG_ORIENTATION,
        invalid_png_value=INVALID_PNG_VALUE,
        a9_tile_grid=a9_tile_grid,
        cells_per_tile=cells_per_tile,
        materials=materials,
        grid=grid,
        issues=issues,
    )
    if dry_run:
        return {
            "command": "cells",
            "exit_code": 0,
            "dry_run": True,
            "cells": grid_size * grid_size,
            "materials": len(materials),
            "issues": len(issues),
            "outputs": [CELL_LAYERS_FILENAME, CELL_PNG_FILENAME],
        }

    _check_cells_output(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        safe_output_path(out_dir, MARKER_FILENAME),
        {"schema_version": 1, "files": [CELL_LAYERS_FILENAME, CELL_PNG_FILENAME]},
    )
    _write_cell_png(out_dir, grid)
    _write_cell_manifest(out_dir, document)
    return {
        "command": "cells",
        "exit_code": 0,
        "dry_run": False,
        "cells": grid_size * grid_size,
        "materials": len(materials),
        "issues": len(issues),
        "outputs": [CELL_LAYERS_FILENAME, CELL_PNG_FILENAME],
    }
