"""Build a texture/material survey from A3 models and unpacked archives."""

from __future__ import annotations

import math
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

from material_common import (
    GamePathResolver,
    canonical_model_path,
    canonical_path,
    check_output_dir,
    command_prefix,
    load_json,
    safe_output_path,
    sha256_file,
    source_text_path,
    write_json_atomic,
    write_marker,
)
from resolve import ResolvedModel
from rvmat_parse import Stage, _procedural_colour, parse_rvmat

TOOL_VERSION = "1.1.0"


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InputModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ModelRow(InputModel):
    model: str
    status: Literal["ok", "failed", "missing"]
    material_slots: list[str] = Field(default_factory=list)

    @field_validator("model")
    @classmethod
    def _model_path(cls, value: str) -> str:
        return canonical_model_path(value)


class ModelsInput(InputModel):
    schema_version: Literal[1]
    models: list[ModelRow]


class SurveyStage(ContractModel):
    index: int = Field(ge=0)
    kind: Literal["texture", "procedural", "empty"]
    game_path: Optional[str] = None
    procedural_kind: Optional[str] = None
    colour: Optional[list[FiniteFloat]] = Field(
        default=None, min_length=4, max_length=4
    )
    tex_gen: Optional[str] = None

    @field_validator("game_path")
    @classmethod
    def _game_path(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return canonical_path(value, suffix=".paa")


class SurveySlot(ContractModel):
    """One slot-texture identity associated with a chosen rvmat."""

    texture: Optional[str] = None
    constant: Optional[list[FiniteFloat]] = Field(
        default=None, min_length=4, max_length=4
    )
    slot_names: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)

    @field_validator("texture")
    @classmethod
    def _texture(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return canonical_path(value, suffix=".paa")

    @field_validator("models")
    @classmethod
    def _models(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]


class SurveySlotOnly(SurveySlot):
    """A resolved slot colour whose material has no usable rvmat."""

    ambiguous: bool = False
    candidates: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("candidates")
    @classmethod
    def _candidates(cls, values: list[str]) -> list[str]:
        return [canonical_path(value, suffix=".paa") for value in values]


class SurveyEntry(ContractModel):
    game_path: str
    shader: Optional[str]
    stages: list[SurveyStage]
    models: list[str]
    slots: list[SurveySlot] = Field(default_factory=list)
    ambiguous: bool = False
    candidates: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    source_size: Optional[int] = Field(default=None, ge=0)
    source_sha256: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    tool_version: Optional[str] = None
    text: Optional[str] = None

    @field_validator("game_path")
    @classmethod
    def _rvmat_path(cls, value: str) -> str:
        return canonical_path(value, suffix=".rvmat")

    @field_validator("models")
    @classmethod
    def _models(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]

    @field_validator("candidates")
    @classmethod
    def _candidates(cls, values: list[str]) -> list[str]:
        return [canonical_path(value, suffix=".rvmat") for value in values]


class SurveyMissing(ContractModel):
    rvmat: str
    models: list[str]
    candidates: list[str] = []
    notes: list[str] = []

    @field_validator("rvmat")
    @classmethod
    def _filename(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value:
            raise ValueError("missing rvmat name must be a plain filename")
        return value.lower()

    @field_validator("models")
    @classmethod
    def _models(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]


class SurveyMissingSlotTexture(ContractModel):
    name: str
    models: list[str] = Field(default_factory=list)
    candidates: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _filename(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value:
            raise ValueError("missing slot texture name must be a plain filename")
        return value.lower()

    @field_validator("models")
    @classmethod
    def _models(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]

    @field_validator("candidates")
    @classmethod
    def _candidates(cls, values: list[str]) -> list[str]:
        return [canonical_path(value, suffix=".paa") for value in values]


class SurveySlotIssue(ContractModel):
    model: str
    slot: str
    message: str

    @field_validator("model")
    @classmethod
    def _model(cls, value: str) -> str:
        return canonical_model_path(value)


class SurveyCounts(ContractModel):
    rvmats: int = Field(ge=0)
    by_shader: dict[str, int]
    textures: int = Field(ge=0)
    by_suffix: dict[str, int]
    missing: int = Field(ge=0)
    ambiguous: int = Field(ge=0)
    # Slot lookups are counted separately from rvmat-stage texture references.
    slot_textures: int = Field(default=0, ge=0)
    missing_slot_textures: int = Field(default=0, ge=0)
    ambiguous_slot_textures: int = Field(default=0, ge=0)
    slot_only: int = Field(default=0, ge=0)
    slot_only_constants: int = Field(default=0, ge=0)


class Survey(ContractModel):
    schema_version: Literal[1] = 1
    counts: SurveyCounts
    cfgconvert_version: str
    rvmats: list[SurveyEntry]
    missing_rvmats: list[SurveyMissing]
    missing_slot_textures: list[SurveyMissingSlotTexture] = Field(default_factory=list)
    slot_only: list[SurveySlotOnly] = Field(default_factory=list)
    slot_issues: list[SurveySlotIssue]
    no_material: list[str]
    empty_slots: list[str] = Field(default_factory=list)

    @field_validator("no_material", "empty_slots")
    @classmethod
    def _model_lists(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]

    @model_validator(mode="after")
    def _counts_match(self):
        expected = _survey_counts(
            self.rvmats,
            self.missing_rvmats,
            self.missing_slot_textures,
            self.slot_only,
        )
        if self.counts != expected:
            raise ValueError("survey counts do not match its entries")
        return self


@dataclass(frozen=True)
class MaterialSlot:
    kind: Literal["material", "no_material", "invalid"]
    texture: Optional[str] = None
    rvmat: Optional[str] = None
    issue: Optional[str] = None
    raw: str = ""
    # A generated colour such as "#(argb,8,8,3)color(0.5,0.5,0.5,1.0,co)" in the texture part.
    procedural: Optional[str] = None


@dataclass(frozen=True)
class Lookup:
    game_path: Optional[str]
    candidates: tuple[str, ...]
    chosen: Optional[ResolvedModel]

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1


_SUFFIXES = ("_co", "_ca", "_nohq", "_no", "_smdi", "_as", "_mc", "_mask")


def texture_suffix(game_path: str) -> str:
    stem = game_path.rsplit("/", 1)[-1]
    stem = stem[: -len(".paa")] if stem.lower().endswith(".paa") else stem
    for suffix in _SUFFIXES:
        if stem.lower().endswith(suffix):
            return suffix
    return "other"


def _survey_counts(
    entries: Sequence[SurveyEntry],
    missing: Sequence[SurveyMissing],
    missing_slot_textures: Sequence[SurveyMissingSlotTexture] = (),
    slot_only: Sequence[SurveySlotOnly] = (),
) -> SurveyCounts:
    shaders: Counter[str] = Counter(entry.shader or "unknown" for entry in entries)
    textures = {
        stage.game_path
        for entry in entries
        for stage in entry.stages
        if stage.kind == "texture" and stage.game_path is not None
    }
    suffixes: Counter[str] = Counter(texture_suffix(path) for path in textures)
    slot_textures = {
        slot.texture
        for entry in entries
        for slot in entry.slots
        if slot.texture is not None
    }
    slot_textures.update(
        record.texture for record in slot_only if record.texture is not None
    )
    # As with rvmat ambiguity, count affected chosen rows rather than candidates.
    ambiguous_slot_rows = sum(
        any(note.startswith("ambiguous slot texture ") for note in entry.notes)
        for entry in entries
    ) + sum(record.ambiguous for record in slot_only)
    return SurveyCounts(
        rvmats=len(entries),
        by_shader=dict(sorted(shaders.items())),
        textures=len(textures),
        by_suffix=dict(sorted(suffixes.items())),
        missing=len(missing),
        ambiguous=sum(entry.ambiguous for entry in entries),
        slot_textures=len(slot_textures),
        missing_slot_textures=len(missing_slot_textures),
        ambiguous_slot_textures=ambiguous_slot_rows,
        slot_only=len(slot_only),
        slot_only_constants=sum(record.constant is not None for record in slot_only),
    )


def _strip_blender_suffix(value: str) -> str:
    return re.sub(r"\.\d{3}$", "", value.strip())


def _slot_filename(value: str, extension: str) -> str:
    value = _strip_blender_suffix(value)
    if (
        not value
        or "/" in value
        or "\\" in value
        or value in {".", ".."}
        or re.match(r"^[A-Za-z]:", value)
    ):
        raise ValueError("material slot must contain file names only")
    if not value.lower().endswith(extension):
        raise ValueError(f"material slot must name a {extension} file")
    return value


def parse_slot_name(slot: str) -> MaterialSlot:
    """Parse an A3 material slot, including Blender suffix and missing parts."""

    raw = slot.strip()
    if re.fullmatch(r"P3D:\s*no material(?:\.\d{3})?", raw, flags=re.IGNORECASE):
        return MaterialSlot(kind="no_material", raw=raw)
    if not raw[:4].casefold() == "p3d:":
        return MaterialSlot(kind="invalid", issue="slot does not start with P3D:", raw=raw)
    body = raw[4:].strip()
    parts = body.split("::")
    if len(parts) > 2:
        return MaterialSlot(kind="invalid", issue="too many slot separators", raw=raw)
    texture_part = _strip_blender_suffix(parts[0])
    procedural = texture_part if texture_part.startswith("#(") else None
    try:
        # Real models also have slots with an empty texture part ("P3D:  :: rock.rvmat") and
        # slots whose texture is a generated colour; both still name an rvmat.
        texture = None if procedural or not texture_part else _slot_filename(parts[0], ".paa")
        rvmat = (
            _slot_filename(parts[1], ".rvmat")
            if len(parts) == 2 and parts[1].strip()
            else None
        )
    except ValueError as error:
        return MaterialSlot(kind="invalid", issue=str(error), raw=raw)
    return MaterialSlot(
        kind="material",
        texture=texture,
        rvmat=rvmat,
        issue=None if rvmat else "rvmat not named",
        raw=raw,
        procedural=procedural,
    )


def _slot_name(raw: str) -> str:
    """Remove Blender suffixes without changing the original slot spelling."""

    value = raw.strip()
    if not value[:4].casefold() == "p3d:":
        return value
    parts = value[4:].split("::")
    # Each part retains its leading/trailing whitespace and the original '::'
    # separators.  Only a numeric suffix immediately before that whitespace is
    # removed.
    normalized = [re.sub(r"\.\d{3}(?=\s*$)", "", part) for part in parts]
    return "P3D:" + "::".join(normalized)


def _slot_constant(slot: MaterialSlot) -> Optional[list[float]]:
    if slot.procedural is None:
        return None
    kind, colour = _procedural_colour(slot.procedural)
    if kind is None or colour is None or kind.casefold() != "co":
        return None
    return colour


def _slot_identity(
    texture: Optional[str], constant: Optional[list[float]]
) -> tuple[str, Any]:
    if constant is not None:
        return ("constant", tuple(constant))
    if texture is not None:
        return ("texture", texture)
    return ("empty", None)


def _folder_parts(game_path: str) -> list[str]:
    return game_path.rsplit("/", 1)[0].split("/") if "/" in game_path else []


def _common_folder_prefix(left: str, right: str) -> int:
    left_parts = _folder_parts(left)
    right_parts = _folder_parts(right)
    count = 0
    for left_part, right_part in zip(left_parts, right_parts):
        if left_part.casefold() != right_part.casefold():
            break
        count += 1
    return count


class ArchiveIndex:
    """Index rvmat and PAA filenames in one walk of the unpacked archives."""

    def __init__(self, root: Path):
        self.resolver = GamePathResolver(Path(root))
        self._indexes: dict[str, dict[str, list[tuple[str, ResolvedModel]]]] = {
            ".rvmat": {},
            ".paa": {},
        }
        # Keep the Round 1 attribute available to callers that inspected it.
        self._rvmats = self._indexes[".rvmat"]
        self._paas = self._indexes[".paa"]
        by_game_path: dict[str, dict[str, ResolvedModel]] = {
            ".rvmat": {},
            ".paa": {},
        }
        # UnpackedResolver owns archive discovery; reuse its initialized archive
        # map while enumerating both filename indexes.
        for prefix, archive_folder in self.resolver.archive_folders():
            for path in archive_folder.rglob("*"):
                if path.is_symlink() or not path.is_file():
                    continue
                extension = path.suffix.casefold()
                if extension not in by_game_path:
                    continue
                relative = path.relative_to(archive_folder).as_posix()
                game_path = canonical_path(
                    prefix.rstrip("\\/") + "/" + relative, suffix=extension
                )
                resolved = self.resolver.resolve(game_path)
                if resolved is not None:
                    by_game_path[extension][game_path] = resolved
        for extension, paths in by_game_path.items():
            for game_path, resolved in sorted(paths.items()):
                filename = game_path.rsplit("/", 1)[-1].casefold()
                self._indexes[extension].setdefault(filename, []).append(
                    (game_path, resolved)
                )
            for candidates in self._indexes[extension].values():
                candidates.sort(key=lambda item: item[0])

    def game_paths(self, extension: Optional[str] = None) -> set[str]:
        # No argument retains the Round 1 rvmat-only helper contract.
        extension = extension or ".rvmat"
        extension = extension.casefold()
        if not extension.startswith("."):
            extension = "." + extension
        return {
            game_path
            for candidates in self._indexes[extension].values()
            for game_path, _resolved in candidates
        }

    def all_game_paths(self) -> set[str]:
        return {
            game_path
            for index in self._indexes.values()
            for candidates in index.values()
            for game_path, _resolved in candidates
        }

    def lookup(
        self, filename: str, model: str, extension: str = ".rvmat"
    ) -> Lookup:
        extension = extension.casefold()
        if not extension.startswith("."):
            extension = "." + extension
        if extension not in self._indexes:
            raise ValueError(f"unsupported archive index extension: {extension}")
        model = canonical_model_path(model)
        candidates = sorted(
            self._indexes[extension].get(filename.casefold(), []),
            key=lambda item: item[0],
        )
        if not candidates:
            return Lookup(game_path=None, candidates=(), chosen=None)
        chosen_game, chosen = candidates[0]
        best_score = _common_folder_prefix(model, chosen_game)
        for game_path, item in candidates[1:]:
            score = _common_folder_prefix(model, game_path)
            if score > best_score:
                chosen_game, chosen, best_score = game_path, item, score
        return Lookup(
            game_path=chosen_game,
            candidates=tuple(game_path for game_path, _item in candidates),
            chosen=chosen,
        )

    def lookup_paa(self, filename: str, model: str) -> Lookup:
        return self.lookup(filename, model, ".paa")


def _load_models(path: Path) -> ModelsInput:
    try:
        return ModelsInput.model_validate(load_json(path))
    except Exception as error:
        raise ValueError(f"invalid models manifest {path}: {error}") from error


def _request_keys(value: str) -> set[str]:
    return {value.strip().replace("\\", "/").casefold()}


def _known_keys(value: str) -> set[str]:
    keys = _request_keys(value)
    normalized = value.strip().replace("\\", "/")
    if "/" in normalized:
        keys.add(normalized.rsplit("/", 1)[-1].casefold())
    return keys


def _select_models(
    rows: list[ModelRow],
    only: Optional[Sequence[str]],
    limit: Optional[int],
    index: Optional[ArchiveIndex] = None,
) -> list[ModelRow]:
    if only:
        requested: set[str] = set()
        known: set[str] = set()
        for row in rows:
            known.update(_known_keys(row.model))
            for raw_slot in row.material_slots:
                slot = parse_slot_name(raw_slot)
                if slot.rvmat:
                    known.update(_known_keys(slot.rvmat))
                known.update(_known_keys(raw_slot))
        if index is not None:
            for game_path in index.all_game_paths():
                known.update(_known_keys(game_path))
        requested_values = [_request_keys(value) for value in only]
        unknown = [
            value
            for value, keys in zip(only, requested_values)
            if not keys & known
        ]
        if unknown:
            raise ValueError(f"--only names unknown models or rvmats: {sorted(unknown)}")
        for keys in requested_values:
            requested.update(keys)
        selected = []
        for row in rows:
            row_keys = _known_keys(row.model)
            for raw_slot in row.material_slots:
                slot = parse_slot_name(raw_slot)
                row_keys.update(_known_keys(raw_slot))
                if slot.texture and index is not None:
                    chosen_texture = index.lookup_paa(slot.texture, row.model).game_path
                    if chosen_texture is not None:
                        row_keys.update(_known_keys(chosen_texture))
                if slot.rvmat:
                    row_keys.update(_known_keys(slot.rvmat))
                    if index is not None:
                        chosen = index.lookup(slot.rvmat, row.model).game_path
                        if chosen is not None:
                            row_keys.update(_known_keys(chosen))
            if row_keys & requested:
                selected.append(row)
        rows = selected
    rows = sorted(rows, key=lambda row: row.model)
    return rows if limit is None else rows[:limit]


def _filter_slots(
    rows: list[ModelRow], only: Sequence[str], index: ArchiveIndex
) -> list[ModelRow]:
    requested: set[str] = set()
    for value in only:
        requested.update(_request_keys(value))
    filtered: list[ModelRow] = []
    for row in rows:
        if _known_keys(row.model) & requested:
            filtered.append(row)
            continue
        slots: list[str] = []
        for raw_slot in row.material_slots:
            slot = parse_slot_name(raw_slot)
            keys = _known_keys(raw_slot)
            if slot.texture:
                chosen_texture = index.lookup_paa(slot.texture, row.model).game_path
                if chosen_texture is not None:
                    keys.update(_known_keys(chosen_texture))
            if slot.rvmat:
                keys.update(_known_keys(slot.rvmat))
                chosen = index.lookup(slot.rvmat, row.model).game_path
                if chosen is not None:
                    keys.update(_known_keys(chosen))
            if keys & requested:
                slots.append(raw_slot)
        if slots or not row.material_slots:
            filtered.append(row.model_copy(update={"material_slots": slots}))
    return filtered


def _existing_survey(path: Path) -> Optional[Survey]:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return Survey.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid existing survey {path}: {error}") from error


def _safe_shader(value: Optional[str]) -> Optional[str]:
    if value is not None and (
        value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value)
    ):
        return None
    return value


def _shader_diagnostic(value: Optional[str]) -> Optional[str]:
    if value is None:
        return "missing PixelShaderID"
    if _safe_shader(value) is None:
        return "invalid PixelShaderID"
    return None


def _cached_text_matches(
    out_dir: Path, relative: Optional[str], old: Optional[SurveyEntry]
) -> bool:
    if relative is None or old is None:
        return False
    try:
        path = safe_output_path(out_dir, relative)
        if not path.is_file() or path.is_symlink():
            return False
        parsed = parse_rvmat(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return False
    return _safe_shader(parsed.shader) == old.shader and [
        _stage_to_survey(stage) for stage in parsed.stages
    ] == old.stages


def _stage_to_survey(stage: Stage) -> SurveyStage:
    return SurveyStage(
        index=stage.index,
        kind=stage.kind,
        game_path=stage.game_path,
        procedural_kind=stage.procedural_kind,
        colour=stage.colour,
        tex_gen=stage.tex_gen,
    )


def _base_slots(base: dict[str, Any]) -> list[SurveySlot]:
    records = base.get("slots", {})
    ordered = sorted(
        records.items(), key=lambda item: (item[0][0], str(item[0][1]))
    )
    return [
        SurveySlot(
            texture=record["texture"],
            constant=record["constant"],
            slot_names=sorted(record["slot_names"]),
            models=sorted(record["models"]),
        )
        for _identity, record in ordered
    ]


def _slot_only_records(
    usage: dict[tuple[str, Any], dict[str, Any]],
) -> list[SurveySlotOnly]:
    ordered = sorted(
        usage.items(), key=lambda item: (item[0][0], str(item[0][1]))
    )
    return [
        SurveySlotOnly(
            texture=record["texture"],
            constant=record["constant"],
            slot_names=sorted(record["slot_names"]),
            models=sorted(record["models"]),
            ambiguous=record["ambiguous"],
            candidates=sorted(record["candidates"]),
            notes=sorted(record["notes"]),
        )
        for _identity, record in ordered
    ]


def _entry_from_parsed(
    base: dict[str, Any], parsed: Any, *, text: Optional[str]
) -> SurveyEntry:
    notes = list(base["notes"])
    diagnostic = _shader_diagnostic(parsed.shader)
    if diagnostic is not None:
        notes.append(diagnostic)
    return SurveyEntry(
        game_path=base["game_path"],
        shader=_safe_shader(parsed.shader),
        stages=[_stage_to_survey(stage) for stage in parsed.stages],
        models=base["models"],
        slots=_base_slots(base),
        ambiguous=base["ambiguous"],
        candidates=base["candidates"],
        notes=sorted(set(notes)),
        source_size=base["source_size"],
        source_sha256=base["source_sha256"],
        tool_version=TOOL_VERSION,
        text=text,
    )


def _command_for(prefix: list[str], destination: Path, source: Path) -> list[str]:
    return [*prefix, "-txt", "-dst", str(destination), str(source)]


def run_survey(
    models_path: Path,
    unpacked_root: Path,
    output: Path,
    cfgconvert_cmd: str,
    *,
    only: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
    force: bool = False,
    dry_run: bool = False,
    max_failure_ratio: float = 0.05,
) -> dict:
    """Resolve slots, convert distinct rvmats, and write a validated survey."""

    models_path = Path(models_path)
    unpacked_root = Path(unpacked_root)
    output = Path(output)
    if not unpacked_root.is_dir():
        raise ValueError(f"unpacked root is not a directory: {unpacked_root}")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
    ):
        raise ValueError("limit must be a non-negative integer")
    if not math.isfinite(max_failure_ratio) or not 0.0 <= max_failure_ratio <= 1.0:
        raise ValueError("maximum failure ratio must be between 0 and 1")
    out_dir = output.parent
    if output.resolve() == models_path.resolve():
        raise ValueError("survey output must not overwrite the models manifest")
    input_names = [output.name]
    if models_path.parent.resolve() == out_dir.resolve():
        input_names.append(models_path.name)
    check_output_dir(out_dir, unpacked_root, extra_root_files=input_names)
    prefix = command_prefix(cfgconvert_cmd, "CfgConvert")
    models = _load_models(models_path)
    index = ArchiveIndex(unpacked_root)
    rows = _select_models(
        [row for row in models.models if row.status == "ok"], only, limit, index=index
    )
    if only:
        rows = _filter_slots(rows, only, index)
    existing = _existing_survey(output)
    usages: dict[str, dict[str, Any]] = {}
    slot_only_usage: dict[tuple[str, Any], dict[str, Any]] = {}
    missing_usage: dict[str, dict[str, Any]] = {}
    missing_slot_usage: dict[str, dict[str, Any]] = {}
    no_material: set[str] = set()
    empty_slots: set[str] = set()
    slot_issues: list[SurveySlotIssue] = []
    for row in rows:
        if not row.material_slots:
            empty_slots.add(row.model)
        for raw_slot in row.material_slots:
            slot = parse_slot_name(raw_slot)
            if slot.kind == "no_material":
                no_material.add(row.model)
                continue
            if slot.kind == "invalid" or slot.issue:
                slot_issues.append(
                    SurveySlotIssue(
                        model=row.model,
                        slot=slot.texture or slot.rvmat or "invalid slot",
                        message=slot.issue or "invalid material slot",
                    )
                )

            # Resolve the slot colour independently of the rvmat lookup.  A
            # texture-only slot still contributes to the missing-texture index.
            slot_constant = _slot_constant(slot)
            texture_lookup: Optional[Lookup] = None
            if slot.texture:
                texture_lookup = index.lookup_paa(slot.texture, row.model)
                if texture_lookup.chosen is None or texture_lookup.game_path is None:
                    key = slot.texture.casefold()
                    record = missing_slot_usage.setdefault(
                        key,
                        {
                            "name": slot.texture.lower(),
                            "models": set(),
                            "notes": {"missing slot texture"},
                        },
                    )
                    record["models"].add(row.model)
            if slot.procedural is not None and slot_constant is None:
                slot_issues.append(
                    SurveySlotIssue(
                        model=row.model,
                        slot=_slot_name(raw_slot),
                        message="generated slot colour is not a decodable CO colour",
                    )
                )

            is_default_rvmat = bool(
                slot.rvmat
                and slot.rvmat.rsplit("/", 1)[-1].casefold() == "default.rvmat"
            )
            lookup = (
                index.lookup(slot.rvmat, row.model)
                if slot.rvmat and not is_default_rvmat
                else None
            )
            if lookup is None or lookup.chosen is None or lookup.game_path is None:
                if slot.rvmat and not is_default_rvmat:
                    key = slot.rvmat.casefold()
                    record = missing_usage.setdefault(
                        key,
                        {
                            "rvmat": slot.rvmat.lower(),
                            "models": set(),
                            "notes": {"missing rvmat"},
                        },
                    )
                    record["models"].add(row.model)

                texture_path = (
                    texture_lookup.game_path if texture_lookup is not None else None
                )
                if texture_path is not None or slot_constant is not None:
                    identity = _slot_identity(texture_path, slot_constant)
                    slot_only_record = slot_only_usage.setdefault(
                        identity,
                        {
                            "texture": texture_path,
                            "constant": slot_constant,
                            "slot_names": set(),
                            "models": set(),
                            "candidates": set(),
                            "ambiguous": False,
                            "notes": set(),
                        },
                    )
                    slot_only_record["slot_names"].add(_slot_name(raw_slot))
                    slot_only_record["models"].add(row.model)
                    if texture_lookup is not None and texture_lookup.ambiguous:
                        slot_only_record["ambiguous"] = True
                        slot_only_record["candidates"].update(
                            texture_lookup.candidates
                        )
                        slot_only_record["notes"].add(
                            f"ambiguous slot texture {slot.texture}; "
                            f"{len(texture_lookup.candidates)} candidates; "
                            f"chosen {texture_path}"
                        )
                continue

            key = lookup.game_path
            record = usages.setdefault(
                key,
                {
                    "game_path": key,
                    "models": set(),
                    "candidates": set(),
                    "slots": {},
                    "ambiguous": False,
                    "notes": set(),
                },
            )
            record["models"].add(row.model)
            record["candidates"].update(lookup.candidates)
            if lookup.ambiguous:
                record["ambiguous"] = True
                record["notes"].add(
                    f"ambiguous rvmat {slot.rvmat}; {len(lookup.candidates)} candidates; "
                    f"chosen {key}"
                )

            texture_path = (
                texture_lookup.game_path if texture_lookup is not None else None
            )
            # Empty and unresolved textures share the required -|<rvmat> material identity.
            identity = _slot_identity(texture_path, slot_constant)
            slot_record = record["slots"].setdefault(
                identity,
                {
                    "texture": texture_path,
                    "constant": slot_constant,
                    "slot_names": set(),
                    "models": set(),
                },
            )
            slot_record["slot_names"].add(_slot_name(raw_slot))
            slot_record["models"].add(row.model)
            if texture_lookup is not None and texture_lookup.ambiguous:
                record["notes"].add(
                    f"ambiguous slot texture {slot.texture}; "
                    f"{len(texture_lookup.candidates)} candidates; chosen {texture_path}"
                )
            elif slot.texture and texture_lookup is not None and texture_path is None:
                record["notes"].add(f"missing slot texture {slot.texture}")

    if (only or limit is not None) and existing is not None and not force:
        old_identities = {entry.game_path.casefold() for entry in existing.rvmats}
        old_identities.update(record.rvmat.casefold() for record in existing.missing_rvmats)
        old_identities.update(
            "slot:" + record.name.casefold()
            for record in existing.missing_slot_textures
        )
        old_models = set(existing.no_material) | set(existing.empty_slots)
        old_models.update(issue.model for issue in existing.slot_issues)
        for entry in existing.rvmats:
            old_models.update(entry.models)
            for slot in entry.slots:
                old_models.update(slot.models)
                identity = _slot_identity(slot.texture, slot.constant)
                old_identities.add(
                    f"{entry.game_path}|{identity[0]}:{identity[1]}"
                )
        for record in [*existing.missing_rvmats, *existing.missing_slot_textures]:
            old_models.update(record.models)
        for record in existing.slot_only:
            old_models.update(record.models)
            identity = _slot_identity(record.texture, record.constant)
            old_identities.add(f"slot-only:{identity[0]}:{identity[1]}")
        old_identities.update("model:" + model for model in old_models)
        new_identities = set(usages) | set(missing_usage)
        new_identities.update("slot:" + key for key in missing_slot_usage)
        new_identities.update(
            "slot-only:" + identity[0] + ":" + str(identity[1])
            for identity in slot_only_usage
        )
        new_identities.update(
            f"{game_path}|{identity[0]}:{identity[1]}"
            for game_path, record in usages.items()
            for identity in record["slots"]
        )
        new_identities.update("model:" + row.model for row in rows)
        if old_identities - new_identities:
            raise ValueError("refusing to overwrite a survey with a partial run")

    existing_by_path = {entry.game_path: entry for entry in existing.rvmats} if existing else {}
    entries: list[SurveyEntry] = []
    jobs: list[dict[str, Any]] = []
    cached = 0
    for game_path in sorted(usages):
        base = usages[game_path]
        source = index.resolver.resolve(game_path)
        base.update(
            {
                "models": sorted(base["models"]),
                "candidates": sorted(base["candidates"]),
                "notes": sorted(base["notes"]),
            }
        )
        if source is None:
            base["notes"].append("missing rvmat source")
            entries.append(
                SurveyEntry(
                    game_path=game_path,
                    shader=None,
                    stages=[],
                    models=base["models"],
                    slots=_base_slots(base),
                    ambiguous=base["ambiguous"],
                    candidates=base["candidates"],
                    notes=sorted(set(base["notes"])),
                )
            )
            continue
        source_size = source.source.stat().st_size
        source_sha256 = sha256_file(source.source)
        base["source_size"] = source_size
        base["source_sha256"] = source_sha256
        text_relative = source_text_path(game_path)
        old = existing_by_path.get(game_path)
        if (
            not force
            and old is not None
            and old.source_size == source_size
            and old.source_sha256 == source_sha256
            and old.tool_version == TOOL_VERSION
            and old.text == text_relative
            and _cached_text_matches(out_dir, text_relative, old)
        ):
            cached_notes = list(base["notes"])
            if old.shader is None:
                diagnostic = (
                    "invalid PixelShaderID"
                    if "invalid PixelShaderID" in old.notes
                    else "missing PixelShaderID"
                )
                cached_notes.append(diagnostic)
            entries.append(
                old.model_copy(
                    update={
                        "models": base["models"],
                        "slots": _base_slots(base),
                        "ambiguous": base["ambiguous"],
                        "candidates": base["candidates"],
                        "notes": sorted(set(cached_notes)),
                    }
                )
            )
            cached += 1
            continue
        jobs.append(
            {
                "base": base,
                "source": source.source,
                "text_relative": text_relative,
                "source_size": source_size,
                "source_sha256": source_sha256,
            }
        )

    slot_only = _slot_only_records(slot_only_usage)
    commands = [
        _command_for(
            prefix,
            safe_output_path(out_dir, job["text_relative"]),
            job["source"],
        )
        for job in jobs
    ]
    if dry_run:
        return {
            "command": "survey",
            "rvmats": len(usages),
            "missing_rvmats": len(missing_usage),
            "missing_slot_textures": len(missing_slot_usage),
            "slot_only": len(slot_only),
            "slot_only_constants": sum(
                record.constant is not None for record in slot_only
            ),
            "to_convert": len(jobs),
            "cached": cached,
            "commands": commands,
            "dry_run": True,
            "failure_ratio": 0.0,
            "max_failure_ratio": max_failure_ratio,
            "exit_code": 0,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    write_marker(out_dir, input_names)
    conversion_failures = 0
    for job in jobs:
        base = job["base"]
        destination = safe_output_path(out_dir, job["text_relative"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.unlink(missing_ok=True)
        command = _command_for(prefix, destination, job["source"])
        return_code = 0
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            return_code = completed.returncode
        except OSError as error:
            conversion_failures += 1
            base["notes"].append(f"could not start CfgConvert: {type(error).__name__}")
            entries.append(
                SurveyEntry(
                    game_path=base["game_path"],
                    shader=None,
                    stages=[],
                    models=base["models"],
                    slots=_base_slots(base),
                    ambiguous=base["ambiguous"],
                    candidates=base["candidates"],
                    notes=sorted(set(base["notes"])),
                    source_size=job["source_size"],
                    source_sha256=job["source_sha256"],
                    tool_version=TOOL_VERSION,
                )
            )
            continue
        if not destination.is_file():
            conversion_failures += 1
            base["notes"].append(f"CfgConvert produced no text (exit code {return_code})")
            entries.append(
                SurveyEntry(
                    game_path=base["game_path"],
                    shader=None,
                    stages=[],
                    models=base["models"],
                    slots=_base_slots(base),
                    ambiguous=base["ambiguous"],
                    candidates=base["candidates"],
                    notes=sorted(set(base["notes"])),
                    source_size=job["source_size"],
                    source_sha256=job["source_sha256"],
                    tool_version=TOOL_VERSION,
                )
            )
            continue
        try:
            parsed = parse_rvmat(destination.read_text(encoding="utf-8", errors="replace"))
            entry = _entry_from_parsed(base, parsed, text=job["text_relative"])
        except Exception as error:
            conversion_failures += 1
            base["notes"].append(f"CfgConvert output could not be parsed: {type(error).__name__}")
            entry = SurveyEntry(
                game_path=base["game_path"],
                shader=None,
                stages=[],
                models=base["models"],
                slots=_base_slots(base),
                ambiguous=base["ambiguous"],
                candidates=base["candidates"],
                notes=sorted(set(base["notes"])),
                source_size=job["source_size"],
                source_sha256=job["source_sha256"],
                tool_version=TOOL_VERSION,
            )
        entries.append(entry)

    missing = [
        SurveyMissing(
            rvmat=record["rvmat"],
            models=sorted(record["models"]),
            candidates=[],
            notes=sorted(record["notes"]),
        )
        for _key, record in sorted(missing_usage.items())
    ]
    missing_slots = [
        SurveyMissingSlotTexture(
            name=record["name"],
            models=sorted(record["models"]),
            candidates=[],
            notes=sorted(record["notes"]),
        )
        for _key, record in sorted(missing_slot_usage.items())
    ]
    survey = Survey(
        counts=_survey_counts(entries, missing, missing_slots, slot_only),
        cfgconvert_version=TOOL_VERSION,
        rvmats=sorted(entries, key=lambda entry: entry.game_path),
        missing_rvmats=missing,
        missing_slot_textures=missing_slots,
        slot_only=slot_only,
        slot_issues=sorted(slot_issues, key=lambda issue: (issue.model, issue.slot)),
        no_material=sorted(no_material),
        empty_slots=sorted(empty_slots),
    )
    write_json_atomic(output, survey.model_dump(mode="json"))
    failure_ratio = conversion_failures / len(jobs) if jobs else 0.0
    exit_code = int(failure_ratio > max_failure_ratio)
    return {
        "command": "survey",
        "rvmats": len(entries),
        "missing_rvmats": len(missing),
        "missing_slot_textures": len(missing_slots),
        "slot_only": len(slot_only),
        "slot_only_constants": sum(
            record.constant is not None for record in slot_only
        ),
        "to_convert": len(jobs),
        "cached": cached,
        "counts": survey.counts.model_dump(mode="json"),
        "output": output.name,
        "dry_run": False,
        "failure_ratio": failure_ratio,
        "max_failure_ratio": max_failure_ratio,
        "exit_code": exit_code,
    }
