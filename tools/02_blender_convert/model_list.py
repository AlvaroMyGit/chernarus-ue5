"""Build the distinct-model list from version 2 placement shards."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from convert_common import load_json, write_json_atomic
from paths import normalize_model_path


class _InputModel(BaseModel):
    """Input records may carry fields that are irrelevant to this command."""


class ShardIndexEntry(_InputModel):
    file: str
    object_count: int = Field(ge=0)


class ShardsIndexInput(_InputModel):
    schema_version: Literal[2]
    objects_out: int = Field(ge=0)
    shard_count: int = Field(ge=0)
    shards: list[ShardIndexEntry]
    out_of_world: list[ShardIndexEntry] = Field(default_factory=list)
    out_of_world_objects: int = Field(default=0, ge=0)


class PlacementObject(_InputModel):
    type: str = Field(min_length=1)


class PlacementShardInput(_InputModel):
    schema_version: Literal[2]
    objects: list[PlacementObject]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelListRow(ContractModel):
    model: str
    object_count: int = Field(ge=1)

    @field_validator("model")
    @classmethod
    def _check_path(cls, value: str) -> str:
        normalize_model_path(value)
        return value


class ModelsList(ContractModel):
    schema_version: Literal[1] = 1
    object_count: int = Field(ge=0)
    model_count: int = Field(ge=0)
    models: list[ModelListRow]

    @model_validator(mode="after")
    def _counts_match(self):
        if self.model_count != len(self.models):
            raise ValueError("model_count does not match the models array")
        if self.object_count != sum(row.object_count for row in self.models):
            raise ValueError("object_count does not match the model rows")
        return self


def _read_index(shard_dir: Path) -> ShardsIndexInput:
    path = shard_dir / "shards_index.json"
    try:
        return ShardsIndexInput.model_validate(load_json(path))
    except Exception as error:
        raise ValueError(f"invalid shard index {path}: {error}") from error


def _entries(index: ShardsIndexInput) -> list[ShardIndexEntry]:
    return list(index.shards) + list(index.out_of_world)


def _check_index_totals(index: ShardsIndexInput) -> None:
    entries = _entries(index)
    if index.shard_count != len(index.shards):
        raise ValueError("shard_count differs from the index shards array")
    if index.objects_out != sum(entry.object_count for entry in entries):
        raise ValueError("objects_out differs from the indexed shard object counts")
    if index.out_of_world_objects != sum(
        entry.object_count for entry in index.out_of_world
    ):
        raise ValueError("out_of_world_objects differs from the out-of-world shards")


def build_models_list(shard_dir: Path) -> ModelsList:
    """Read every indexed shard and count exact model-path spellings."""

    shard_dir = Path(shard_dir)
    index = _read_index(shard_dir)
    _check_index_totals(index)
    counts: Counter[str] = Counter()
    seen_files: set[str] = set()
    for entry in _entries(index):
        if (
            Path(entry.file).name != entry.file
            or not entry.file
            or "/" in entry.file
            or "\\" in entry.file
        ):
            raise ValueError(f"shard file must be a plain filename: {entry.file!r}")
        if entry.file in seen_files:
            raise ValueError(f"shard is named more than once: {entry.file}")
        seen_files.add(entry.file)
        path = shard_dir / entry.file
        if not path.is_file():
            raise ValueError(f"indexed shard does not exist: {path}")
        try:
            shard = PlacementShardInput.model_validate(load_json(path))
        except Exception as error:
            raise ValueError(f"invalid placement shard {path}: {error}") from error
        if len(shard.objects) != entry.object_count:
            raise ValueError(
                f"object count differs from index for {entry.file}: "
                f"expected {entry.object_count}, got {len(shard.objects)}"
            )
        counts.update(obj.type for obj in shard.objects)
    rows = [
        ModelListRow(model=model, object_count=counts[model])
        for model in sorted(counts)
    ]
    return ModelsList(
        schema_version=1,
        object_count=sum(counts.values()),
        model_count=len(rows),
        models=rows,
    )


def _check_output(input_dir: Path, output: Path) -> None:
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError(f"models list output must be a regular file: {output}")
    if not output.exists():
        return
    try:
        ModelsList.model_validate_json(output.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"refusing to overwrite unrecognized models list: {output}") from error
    index = _read_index(input_dir)
    input_paths = {(input_dir / "shards_index.json").resolve()}
    input_paths.update((input_dir / entry.file).resolve() for entry in _entries(index))
    if output.resolve() in input_paths:
        raise ValueError("models list output must not overwrite an input shard")


def run_list(shard_dir: Path, output: Path, dry_run: bool = False) -> dict:
    """Validate shards, optionally write the list, and return a JSON report."""

    shard_dir = Path(shard_dir)
    output = Path(output)
    models = build_models_list(shard_dir)
    report = {
        "command": "list",
        "models": models.model_count,
        "objects": models.object_count,
        "output": str(output),
        "dry_run": bool(dry_run),
    }
    _check_output(shard_dir, output)
    if dry_run:
        return report
    write_json_atomic(output, models.model_dump(mode="json"))
    return report
