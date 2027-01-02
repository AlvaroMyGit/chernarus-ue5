"""Pack BaseColor, DirectX normal and ORM images from a material survey."""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import numpy as np
from PIL import Image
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
    safe_output_path,
    texture_png_path,
    write_marker,
    write_validated_json,
)
from paa_convert import (
    StatusCounts,
    TextureEntry,
    TexturesManifest,
    convert_textures,
    output_map_pair,
)
from texture_index import (
    Survey,
    SurveyEntry,
    SurveySlot,
    SurveySlotOnly,
    SurveyStage,
    parse_slot_name,
    texture_suffix,
)

# These are deliberately assumptions, not verified DayZ channel contracts.
# Claude can change them after inspecting the editor result.
NORMAL_X_CHANNEL = 0
NORMAL_Y_CHANNEL = 1
NORMAL_Z_CHANNEL = 2  # The source Z channel is not needed when rebuilding Z.
NORMAL_Y_SIGN = 1.0
SMDI_AO_CHANNEL: Optional[int] = 0
SMDI_GLOSS_CHANNEL = 1
SMDI_METALLIC_CHANNEL = 2
SMDI_GLOSS_INVERTED = True


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MappingStage(ContractModel):
    stage: Optional[int] = Field(default=None, ge=0)
    kind: Optional[str] = None
    source: Optional[Literal["slot"]] = None

    @model_validator(mode="before")
    @classmethod
    def _stage_shorthand(cls, value):
        if isinstance(value, int) and not isinstance(value, bool):
            return {"stage": value}
        return value

    @model_validator(mode="after")
    def _one_selector(self):
        selectors = [self.stage is not None, self.kind is not None, self.source is not None]
        if sum(selectors) != 1:
            raise ValueError("a mapping role needs exactly one of stage, kind, or source")
        return self


class ConstantMapping(ContractModel):
    constant: list[FiniteFloat] = Field(min_length=4, max_length=4)


class MissingPolicy(ContractModel):
    base_color: Union[Literal["null"], ConstantMapping, None] = "null"
    normal: Union[Literal["null"], ConstantMapping, None] = "null"
    specular: Union[Literal["null"], ConstantMapping, None] = "null"


class ProceduralPolicy(ContractModel):
    base_color: Literal["constant", "skip"] = "constant"
    normal: Literal["constant", "skip"] = "constant"
    specular: Literal["constant", "skip"] = "constant"


class ShaderMapping(ContractModel):
    base_color: Optional[MappingStage] = None
    normal: Optional[MappingStage] = None
    specular: Optional[MappingStage] = None
    alpha: Literal["opaque", "cutout", "blend"] = "opaque"
    two_sided: bool = False
    procedural: ProceduralPolicy = Field(default_factory=ProceduralPolicy)
    missing: MissingPolicy = Field(default_factory=MissingPolicy)

    @model_validator(mode="after")
    def _slot_source_is_base_color_only(self):
        for role in ("normal", "specular"):
            selector = getattr(self, role)
            if selector is not None and selector.source is not None:
                raise ValueError(f"source 'slot' is valid for base_color only: {role}")
        return self


def _with_inherited_missing(
    shader_map: ShaderMapping, default: Optional[ShaderMapping]
) -> ShaderMapping:
    """Merge missing policies by role without losing explicit JSON nulls."""

    if default is None:
        return shader_map
    default_missing = default.missing
    if "missing" not in shader_map.model_fields_set:
        return shader_map.model_copy(update={"missing": default_missing})
    explicit = shader_map.missing.model_fields_set
    values = {
        role: getattr(default_missing, role)
        for role in ("base_color", "normal", "specular")
    }
    for role in explicit:
        values[role] = getattr(shader_map.missing, role)
    merged = MissingPolicy.model_validate(values)
    return shader_map.model_copy(update={"missing": merged})


class MappingDocument(ContractModel):
    schema_version: Literal[1] = 1
    shaders: dict[str, ShaderMapping] = Field(default_factory=dict)
    default: Optional[ShaderMapping] = None

    @model_validator(mode="after")
    def _inherit_default_missing(self):
        if self.default is None:
            return self
        shaders = {
            name: _with_inherited_missing(shader, self.default)
            for name, shader in self.shaders.items()
        }
        return self.model_copy(update={"shaders": shaders})


class MapValue(ContractModel):
    png: Optional[str] = None
    constant: Optional[list[FiniteFloat]] = Field(
        default=None, min_length=4, max_length=4
    )

    @field_validator("png")
    @classmethod
    def _png(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = canonical_path(value)
        if not normalized.startswith("textures/") or not normalized.endswith(".png"):
            raise ValueError("material PNG must be a safe textures path")
        return normalized

    @model_validator(mode="after")
    def _one_value(self):
        if (self.png is None) == (self.constant is None):
            raise ValueError("a map value needs exactly one of png or constant")
        return self


class MaterialEntry(ContractModel):
    shader: str = Field(min_length=1)
    rvmat: Optional[str]
    slot_texture: Optional[str]
    slot_names: list[str]
    base_color: Optional[MapValue]
    normal: Optional[MapValue]
    orm: Optional[MapValue]
    alpha: Literal["opaque", "cutout", "blend"]
    two_sided: bool
    notes: list[str]
    models: list[str]

    @field_validator("rvmat")
    @classmethod
    def _rvmat(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return canonical_path(value, suffix=".rvmat")

    @field_validator("slot_texture")
    @classmethod
    def _slot_texture(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return canonical_path(value, suffix=".paa")

    @field_validator("models")
    @classmethod
    def _models(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]


def _constant_text(values: Sequence[float]) -> str:
    return ",".join(str(float(value)) for value in values)


def _normalize_material_key(key: str, entry: MaterialEntry) -> str:
    if key.count("|") != 1:
        raise ValueError("material key must contain one slot/rvmat separator")
    slot_part, rvmat_part = key.split("|")
    if entry.rvmat is None:
        if rvmat_part != "-":
            raise ValueError("slot-only material key must end in '|-'")
    else:
        rvmat_part = canonical_path(rvmat_part, suffix=".rvmat")
        if rvmat_part != entry.rvmat:
            raise ValueError("material key rvmat does not match its entry")
    if slot_part == "-":
        if entry.slot_texture is not None:
            raise ValueError("empty material key requires a null slot_texture")
        if entry.rvmat is None:
            raise ValueError("slot-only material keys need a texture or constant")
        return f"-|{rvmat_part}"
    if slot_part.casefold().startswith("const:"):
        raw_values = slot_part.split(":", 1)[1].split(",")
        if len(raw_values) != 4:
            raise ValueError("constant material key needs four channels")
        try:
            values = [float(value) for value in raw_values]
        except ValueError as error:
            raise ValueError("constant material key has an invalid channel") from error
        if not all(math.isfinite(value) for value in values):
            raise ValueError("constant material key has a non-finite channel")
        if entry.slot_texture is not None:
            raise ValueError("constant material key requires a null slot_texture")
        return f"const:{_constant_text(values)}|{rvmat_part}"
    texture = canonical_path(slot_part, suffix=".paa")
    if texture != entry.slot_texture:
        raise ValueError("material key texture does not match its slot_texture")
    return f"{texture}|{rvmat_part}"


class MaterialsManifest(ContractModel):
    schema_version: Literal[2] = 2
    materials: dict[str, MaterialEntry]
    no_material: list[str]

    @field_validator("materials")
    @classmethod
    def _material_keys(cls, values: dict[str, MaterialEntry]) -> dict[str, MaterialEntry]:
        result: dict[str, MaterialEntry] = {}
        for key, entry in values.items():
            normalized = _normalize_material_key(key, entry)
            if normalized in result:
                raise ValueError("materials manifest contains duplicate material identities")
            result[normalized] = entry
        return result

    @field_validator("no_material")
    @classmethod
    def _no_material(cls, values: list[str]) -> list[str]:
        return [canonical_model_path(value) for value in values]


class LegacyMaterialsManifest(ContractModel):
    """Read-only v1 input used to protect existing output during a v2 run."""

    schema_version: Literal[1] = 1
    materials: dict[str, Any]
    no_material: list[str]


@dataclass
class RoleChoice:
    stage: Optional[SurveyStage] = None
    source: Optional[str] = None
    source_slot: bool = False
    value: Optional[MapValue] = None
    notes: list[str] = field(default_factory=list)


@dataclass
class MaterialPlan:
    entry: SurveyEntry
    choices: dict[str, RoleChoice]
    notes: list[str]
    shader: str
    alpha: str
    two_sided: bool
    slot: Optional[SurveySlot] = None


def _rgba(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGBA"), dtype=np.uint8)


def pack_base_color(image: Image.Image) -> Image.Image:
    """Keep RGB unchanged and retain alpha only when it is not constant."""

    array = _rgba(image)
    alpha = array[..., 3]
    if alpha.size and np.all(alpha == alpha.flat[0]):
        return Image.fromarray(array[..., :3], mode="RGB")
    return Image.fromarray(array, mode="RGBA")


def _encode_normal(array: np.ndarray) -> np.ndarray:
    encoded = np.rint(np.clip((array + 1.0) * 0.5, 0.0, 1.0) * 255.0)
    return encoded.astype(np.uint8)


def decode_normal(image: Image.Image, *, flip_green: bool = False) -> Image.Image:
    """Decode the assumed source channels and rebuild a DirectX tangent normal."""

    rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    x = rgb[..., NORMAL_X_CHANNEL] * 2.0 - 1.0
    y = rgb[..., NORMAL_Y_CHANNEL] * 2.0 - 1.0
    y *= NORMAL_Y_SIGN
    if flip_green:
        y = -y
    # Referencing the named source Z choice documents that it is intentionally
    # discarded; the output Z is reconstructed from X and Y below.
    _source_z = rgb[..., NORMAL_Z_CHANNEL]
    del _source_z
    length = np.sqrt(x * x + y * y)
    scale = np.maximum(1.0, length)
    x = x / scale
    y = y / scale
    z = np.sqrt(np.maximum(0.0, 1.0 - x * x - y * y))
    return Image.fromarray(_encode_normal(np.stack((x, y, z), axis=-1)), mode="RGB")


def pack_orm(image: Image.Image) -> Image.Image:
    """Pack the assumed SMDI AO, gloss and metallic channels into ORM."""

    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    if SMDI_AO_CHANNEL is None:
        ao = np.full(rgb.shape[:2], 255, dtype=np.uint8)
    else:
        ao = rgb[..., SMDI_AO_CHANNEL]
    gloss = rgb[..., SMDI_GLOSS_CHANNEL]
    roughness = 255 - gloss if SMDI_GLOSS_INVERTED else gloss
    metallic = rgb[..., SMDI_METALLIC_CHANNEL]
    return Image.fromarray(np.stack((ao, roughness, metallic), axis=-1), mode="RGB")


def pack_orm_constant(colour: Sequence[float]) -> list[float]:
    """Pack a normalized procedural colour through the image ORM path.

    The RGB channels are quantized exactly as a 1x1 RGB image would be, then
    returned in the normalized constant representation used by materials.json.
    Alpha is metadata and is retained unchanged.
    """

    if len(colour) != 4:
        raise ValueError("an ORM constant needs four channels")
    rgb = tuple(
        int(round(max(0.0, min(1.0, float(value))) * 255.0))
        for value in colour[:3]
    )
    packed = pack_orm(Image.new("RGB", (1, 1), rgb))
    ao, roughness, metallic = packed.getpixel((0, 0))
    return [ao / 255.0, roughness / 255.0, metallic / 255.0, float(colour[3])]


def _write_png_atomic(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".png", dir=str(path.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        image.save(temporary, format="PNG")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _load_survey(path: Path) -> Survey:
    try:
        return Survey.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid survey {path}: {error}") from error


def _load_mapping(path: Path) -> MappingDocument:
    try:
        return MappingDocument.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid mapping {path}: {error}") from error


def _load_materials(
    path: Path,
) -> Optional[Union[MaterialsManifest, LegacyMaterialsManifest]]:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload.get("schema_version") == 1:
            return LegacyMaterialsManifest.model_validate(payload)
        return MaterialsManifest.model_validate(payload)
    except Exception as error:
        raise ValueError(f"invalid existing materials manifest {path}: {error}") from error


def _load_textures(path: Path) -> Optional[TexturesManifest]:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return TexturesManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as error:
        raise ValueError(f"invalid existing textures manifest {path}: {error}") from error


def _request_keys(value: str) -> set[str]:
    return {value.strip().replace("\\", "/").casefold()}


def _known_keys(value: str) -> set[str]:
    keys = _request_keys(value)
    normalized = value.strip().replace("\\", "/")
    if "/" in normalized:
        keys.add(normalized.rsplit("/", 1)[-1].casefold())
    return keys


def _slot_only_keys(record: SurveySlotOnly) -> set[str]:
    keys: set[str] = set()
    if record.texture is not None:
        keys.update(_known_keys(record.texture))
    for model in record.models:
        keys.update(_known_keys(model))
    for slot_name in record.slot_names:
        keys.update(_known_keys(slot_name))
        parsed = parse_slot_name(slot_name)
        if parsed.texture is not None:
            keys.update(_known_keys(parsed.texture))
        if parsed.rvmat is not None:
            keys.update(_known_keys(parsed.rvmat))
    return keys


def _select_entries(
    survey: Survey, only: Optional[Sequence[str]], limit: Optional[int]
) -> tuple[list[SurveyEntry], set[str]]:
    entries = list(survey.rvmats)
    model_keys: dict[str, set[str]] = {}
    rvmat_models: dict[str, set[str]] = {}

    def add_model(model: str) -> None:
        model_keys.setdefault(model, set()).update(_known_keys(model))

    for entry in entries:
        rvmat_models.setdefault(entry.game_path, set()).update(entry.models)
        for model in entry.models:
            add_model(model)
    for record in survey.missing_rvmats:
        rvmat_models.setdefault(record.rvmat, set()).update(record.models)
        for model in record.models:
            add_model(model)
    for record in survey.missing_slot_textures:
        for model in record.models:
            add_model(model)
    for record in survey.slot_only:
        for model in record.models:
            add_model(model)
    for issue in survey.slot_issues:
        add_model(issue.model)
    for model in [*survey.no_material, *survey.empty_slots]:
        add_model(model)

    if not only:
        selected_models = set(model_keys)
        entries.sort(key=lambda entry: entry.game_path)
        limited = entries if limit is None else entries[:limit]
        if limit is not None:
            selected_models = {
                model for entry in limited for model in entry.models
            }
        return limited, selected_models

    requested: set[str] = set()
    known: set[str] = set()
    for keys in model_keys.values():
        known.update(keys)
    for rvmat in rvmat_models:
        known.update(_known_keys(rvmat))
    for record in survey.slot_only:
        known.update(_slot_only_keys(record))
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

    requested_models = {
        model for model, keys in model_keys.items() if keys & requested
    }
    selected_models = set(requested_models)
    selected = []
    for entry in entries:
        keys = _known_keys(entry.game_path)
        for model in entry.models:
            keys.update(_known_keys(model))
        if keys & requested or any(model in requested_models for model in entry.models):
            selected.append(entry)
            selected_models.update(entry.models)
    for rvmat, models in rvmat_models.items():
        if _known_keys(rvmat) & requested:
            selected_models.update(models)
    entries = sorted(selected, key=lambda entry: entry.game_path)
    limited = entries if limit is None else entries[:limit]
    if limit is not None:
        selected_models = {
            model for entry in limited for model in entry.models
        }
    return limited, selected_models


def _slot_only_key(slot: SurveySlotOnly) -> str:
    if slot.constant is not None:
        return "const:" + _constant_text(slot.constant) + "|-"
    if slot.texture is not None:
        return slot.texture + "|-"
    raise ValueError("a slot-only record needs a texture or constant")


def _select_slot_only(
    survey: Survey,
    only: Optional[Sequence[str]],
    limit: Optional[int],
    selected_models: set[str],
) -> tuple[list[SurveySlotOnly], set[str]]:
    records = list(survey.slot_only)
    if only:
        requested: set[str] = set()
        for value in only:
            requested.update(_request_keys(value))
        selected = []
        for record in records:
            keys = _slot_only_keys(record)
            if keys & requested or any(
                model in selected_models for model in record.models
            ):
                selected.append(record)
        records = selected
    records.sort(key=_slot_only_key)
    if limit is not None:
        records = records[:limit]
    # Only the records that are kept widen the set of selected models; a record
    # cut off by --limit must not pull its model into the manifest's no_material.
    return records, selected_models | {
        model for record in records for model in record.models
    }


def _shader_mapping(
    entry: SurveyEntry, mapping: MappingDocument
) -> tuple[ShaderMapping, bool, list[str]]:
    shader = entry.shader or "unknown"
    for name, value in mapping.shaders.items():
        if name.casefold() == shader.casefold():
            return _with_inherited_missing(value, mapping.default), True, []
    if mapping.default is not None:
        return mapping.default, False, [f"unmapped shader class '{shader}'; using default mapping"]
    return ShaderMapping(), False, [f"unmapped shader class '{shader}'; using suffix defaults"]


def _missing_choice(
    policy, note: Optional[str] = None, role: Optional[str] = None
) -> RoleChoice:
    if isinstance(policy, ConstantMapping):
        constant = (
            pack_orm_constant(policy.constant)
            if role == "specular"
            else policy.constant
        )
        return RoleChoice(
            value=MapValue(constant=constant), notes=[note] if note else []
        )
    return RoleChoice(notes=[note] if note else [])


def _suffix_stage(entry: SurveyEntry, role: str) -> Optional[SurveyStage]:
    suffixes = {
        "base_color": {"_co", "_ca"},
        "normal": {"_nohq", "_no"},
        "specular": {"_smdi"},
    }[role]
    for stage in entry.stages:
        if stage.kind == "texture" and stage.game_path and texture_suffix(stage.game_path) in suffixes:
            return stage
    return None


def _role_choice(
    entry: SurveyEntry,
    role: str,
    shader_map: ShaderMapping,
    *,
    role_present: bool,
    notes: list[str],
    slot: Optional[SurveySlot] = None,
) -> RoleChoice:
    selector = getattr(shader_map, role)
    if role_present and selector is None:
        return RoleChoice()
    if role_present and selector.source == "slot":
        if role != "base_color":
            notes.append(f"source 'slot' is not valid for {role}")
            return RoleChoice()
        if slot is not None:
            if slot.constant is not None:
                return RoleChoice(
                    value=MapValue(constant=slot.constant), source_slot=True
                )
            if slot.texture is not None:
                return RoleChoice(source=slot.texture, source_slot=True)
        policy = shader_map.missing.base_color
        return _missing_choice(
            policy,
            "slot texture is missing or empty; using missing policy",
            role,
        )
    if role_present:
        if selector.source is not None:
            notes.append(f"unsupported source '{selector.source}' for {role}")
            return RoleChoice()
        if selector.stage is not None:
            stage = next((item for item in entry.stages if item.index == selector.stage), None)
            if stage is None:
                notes.append(f"mapped stage index {selector.stage} is out of range")
                return RoleChoice()
        else:
            wanted = selector.kind.casefold()
            stage = next(
                (
                    item
                    for item in entry.stages
                    if item.kind == "procedural"
                    and item.procedural_kind
                    and item.procedural_kind.casefold() == wanted
                ),
                None,
            )
            if stage is None:
                notes.append(f"mapped procedural kind '{selector.kind}' was not found")
                return RoleChoice()
    else:
        stage = _suffix_stage(entry, role)
        if stage is None:
            policy = getattr(shader_map.missing, role)
            return _missing_choice(
                policy, f"no {role} texture; using missing policy", role
            )

    if stage.kind == "empty":
        policy = getattr(shader_map.missing, role)
        return _missing_choice(
            policy, f"mapped stage {stage.index} is empty", role
        )
    if stage.kind == "procedural":
        policy = getattr(shader_map.procedural, role)
        if policy == "skip":
            notes.append(f"procedural stage {stage.index} skipped")
            return RoleChoice(stage=stage)
        if stage.colour is None:
            notes.append(f"procedural stage {stage.index} has no decodable colour")
            return RoleChoice(stage=stage)
        constant = (
            pack_orm_constant(stage.colour)
            if role == "specular"
            else stage.colour
        )
        return RoleChoice(
            stage=stage,
            value=MapValue(constant=constant),
        )
    return RoleChoice(stage=stage, source=stage.game_path)


def _plan_material(
    entry: SurveyEntry, mapping: MappingDocument, slot: Optional[SurveySlot] = None
) -> MaterialPlan:
    shader_map, specific, notes = _shader_mapping(entry, mapping)
    choices: dict[str, RoleChoice] = {}
    for role in ("base_color", "normal", "specular"):
        present = role in shader_map.model_fields_set
        if specific and not present:
            notes.append(f"missing mapping key '{role}'")
        choices[role] = _role_choice(
            entry, role, shader_map, role_present=present, notes=notes, slot=slot
        )
        notes.extend(choices[role].notes)
    selected_stages = {
        choice.stage.index for choice in choices.values() if choice.stage is not None
    }
    for stage in entry.stages:
        if stage.kind == "procedural":
            notes.append(
                f"procedural stage {stage.index} ({stage.procedural_kind or 'unknown'})"
            )
        elif stage.kind == "texture" and stage.index not in selected_stages:
            notes.append(f"unmapped texture stage {stage.index}: {stage.game_path}")
    return MaterialPlan(
        entry=entry,
        choices=choices,
        notes=sorted(set(notes + list(entry.notes))),
        shader=entry.shader or "unknown",
        alpha=shader_map.alpha,
        two_sided=shader_map.two_sided,
        slot=slot,
    )


def _material_key(plan: MaterialPlan) -> str:
    slot = plan.slot
    if slot is None or (slot.texture is None and slot.constant is None):
        slot_part = "-"
    elif slot.constant is not None:
        slot_part = "const:" + _constant_text(slot.constant)
    else:
        slot_part = slot.texture
    return f"{slot_part}|{plan.entry.game_path}"


def _material_entry(
    plan: MaterialPlan, textures: dict[str, TextureEntry]
) -> MaterialEntry:
    notes = list(plan.notes)
    values: dict[str, Optional[MapValue]] = {}
    for role in ("base_color", "normal", "specular"):
        choice = plan.choices[role]
        if choice.source is not None:
            texture = textures.get(choice.source)
            if texture is None or texture.status != "ok" or texture.png is None:
                notes.append(f"{role} source conversion failed: {choice.source}")
                values[role] = None
            else:
                values[role] = MapValue(png=texture_png_path(choice.source, role))
        else:
            values[role] = choice.value
    slot = plan.slot
    alpha = plan.alpha
    two_sided = plan.two_sided
    if (
        slot is not None
        and slot.constant is not None
        and plan.choices["base_color"].source_slot  # only when the slot colour is the base colour
    ):
        alpha = "blend" if slot.constant[3] < 1.0 else "opaque"
        if alpha == "blend":
            two_sided = False  # only a translucent constant is forced one sided
    return MaterialEntry(
        shader=plan.shader,
        rvmat=plan.entry.game_path,
        slot_texture=slot.texture if slot is not None else None,
        slot_names=list(slot.slot_names) if slot is not None else [],
        base_color=values["base_color"],
        normal=values["normal"],
        orm=values["specular"],
        alpha=alpha,
        two_sided=two_sided,
        notes=sorted(set(notes)),
        models=list(slot.models) if slot is not None else plan.entry.models,
    )


def _slot_only_alpha(
    slot: SurveySlotOnly,
    textures: dict[str, TextureEntry],
    out_dir: Path,
) -> tuple[str, bool, list[str]]:
    if slot.constant is not None:
        alpha = "blend" if slot.constant[3] < 1.0 else "opaque"
        return alpha, False, []
    texture = textures.get(slot.texture) if slot.texture is not None else None
    if texture is None or texture.status != "ok" or texture.png is None:
        return "opaque", False, []
    try:
        source_path = safe_output_path(out_dir, texture.png)
        if not source_path.is_file() or source_path.is_symlink():
            return "opaque", False, []
        with Image.open(source_path) as image:
            minimum_alpha = image.convert("RGBA").getchannel("A").getextrema()[0]
    except Exception as error:
        return (
            "opaque",
            False,
            [f"could not read slot texture alpha: {type(error).__name__}"],
        )
    if minimum_alpha >= 250:
        return "opaque", False, []
    filename = slot.texture.rsplit("/", 1)[-1].casefold()
    alpha = "blend" if "glass" in filename else "cutout"
    return alpha, True, []


def _pack_slot_only_base_colors(
    records: Sequence[SurveySlotOnly],
    out_dir: Path,
    textures: dict[str, TextureEntry],
) -> dict[str, str]:
    errors: dict[str, str] = {}
    sources = sorted(
        {record.texture for record in records if record.texture is not None}
    )
    for source in sources:
        texture = textures.get(source)
        if texture is None or texture.status != "ok" or texture.png is None:
            continue
        try:
            source_path = safe_output_path(out_dir, texture.png)
            with Image.open(source_path) as image:
                packed = pack_base_color(image)
            output_path = safe_output_path(
                out_dir, texture_png_path(source, "base_color")
            )
            _write_png_atomic(packed, output_path)
        except Exception as error:
            errors[source] = f"could not pack base_color: {type(error).__name__}"
    return errors


def _slot_only_material_entry(
    slot: SurveySlotOnly,
    textures: dict[str, TextureEntry],
    out_dir: Path,
    pack_errors: dict[str, str],
) -> MaterialEntry:
    notes = ["no rvmat: slot texture only", *slot.notes]
    base_color: Optional[MapValue] = None
    if slot.constant is not None:
        base_color = MapValue(constant=slot.constant)
    elif slot.texture is not None:
        texture = textures.get(slot.texture)
        if texture is None or texture.status != "ok" or texture.png is None:
            notes.append(f"base_color source conversion failed: {slot.texture}")
        elif slot.texture in pack_errors:
            notes.append(pack_errors[slot.texture])
        else:
            base_color = MapValue(
                png=texture_png_path(slot.texture, "base_color")
            )
    alpha, two_sided, alpha_notes = _slot_only_alpha(slot, textures, out_dir)
    notes.extend(alpha_notes)
    return MaterialEntry(
        shader="none",
        rvmat=None,
        slot_texture=slot.texture,
        slot_names=list(slot.slot_names),
        base_color=base_color,
        normal=MapValue(constant=[0.5, 0.5, 1.0, 1.0]),
        orm=None,
        alpha=alpha,
        two_sided=two_sided,
        notes=sorted(set(notes)),
        models=list(slot.models),
    )


def _pack_plan(
    plan: MaterialPlan,
    out_dir: Path,
    textures: dict[str, TextureEntry],
    *,
    flip_green: bool,
) -> None:
    for role, choice in plan.choices.items():
        if choice.source is None:
            continue
        texture = textures.get(choice.source)
        if texture is None or texture.status != "ok" or texture.png is None:
            continue
        source_path = safe_output_path(out_dir, texture.png)
        output_relative = texture_png_path(choice.source, role)
        output_path = safe_output_path(out_dir, output_relative)
        try:
            with Image.open(source_path) as image:
                if role == "base_color":
                    packed = pack_base_color(image)
                elif role == "normal":
                    packed = decode_normal(image, flip_green=flip_green)
                else:
                    packed = pack_orm(image)
            _write_png_atomic(packed, output_path)
        except Exception as error:
            choice.source = None
            choice.value = None
            choice.notes.append(f"could not pack {role}: {type(error).__name__}")
            plan.notes.append(choice.notes[-1])


def _input_names_outside(out_dir: Path, *paths: Path) -> tuple[str, ...]:
    try:
        resolved_out = out_dir.resolve()
    except OSError:
        return ()
    return tuple(
        path.name
        for path in paths
        if path.parent.resolve() == resolved_out
    )


def run_convert(
    survey_path: Path,
    mapping_path: Path,
    unpacked_root: Path,
    out_dir: Path,
    imagetopaa_cmd: str,
    *,
    only: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
    jobs: int = 4,
    force: bool = False,
    dry_run: bool = False,
    flip_green: bool = False,
    max_failure_ratio: float = 0.05,
) -> dict:
    """Convert selected survey textures and write both validated manifests."""

    survey_path = Path(survey_path)
    mapping_path = Path(mapping_path)
    unpacked_root = Path(unpacked_root)
    out_dir = Path(out_dir)
    if not unpacked_root.is_dir():
        raise ValueError(f"unpacked root is not a directory: {unpacked_root}")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
    ):
        raise ValueError("limit must be a non-negative integer")
    if not math.isfinite(max_failure_ratio) or not 0.0 <= max_failure_ratio <= 1.0:
        raise ValueError("maximum failure ratio must be between 0 and 1")
    input_paths = {survey_path.resolve(), mapping_path.resolve()}
    for filename in ("materials.json", "textures_manifest.json"):
        if (out_dir / filename).resolve() in input_paths:
            raise ValueError("convert output must not overwrite an input manifest")
    extra_names = _input_names_outside(out_dir, survey_path, mapping_path)
    check_output_dir(out_dir, unpacked_root, extra_root_files=extra_names)
    survey = _load_survey(survey_path)
    mapping = _load_mapping(mapping_path)
    selected, selected_models = _select_entries(survey, only, limit)
    slot_only_records, selected_models = _select_slot_only(
        survey, only, limit, selected_models
    )
    slot_only_constants = sum(
        record.constant is not None for record in slot_only_records
    )
    # A rvmat can be used with several slot textures.  Keep one plan per
    # identity while sharing the rvmat's normal and ORM choices.
    plans = [
        _plan_material(entry, mapping, slot)
        for entry in selected
        for slot in (entry.slots or [None])
    ]
    existing_materials = _load_materials(out_dir / "materials.json")
    existing_textures = _load_textures(out_dir / "textures_manifest.json")
    if (only or limit is not None) and not force and existing_materials is not None:
        old_identities = set(existing_materials.materials)
        new_identities = {_material_key(plan) for plan in plans}
        new_identities.update(_slot_only_key(record) for record in slot_only_records)
        old_models = set(existing_materials.no_material) - selected_models
        if old_identities - new_identities or old_models:
            raise ValueError("refusing to overwrite a materials manifest with a partial run")

    resolver = GamePathResolver(unpacked_root)
    source_roles: dict[str, set[str]] = {}
    for plan in plans:
        for stage in plan.entry.stages:
            if stage.kind == "texture" and stage.game_path:
                source_roles.setdefault(stage.game_path, set())
        output_roles = {"base_color": "bc", "normal": "n", "specular": "orm"}
        for role, choice in plan.choices.items():
            if choice.source is not None:
                source_roles.setdefault(choice.source, set()).add(output_roles[role])
    for record in slot_only_records:
        if record.texture is not None:
            source_roles.setdefault(record.texture, set()).add("bc")
    jobs_to_convert: list[dict] = []
    for game_path in sorted(source_roles):
        resolved = resolver.resolve(game_path)
        roles = source_roles[game_path]
        primary, maps = output_map_pair(roles or ["other"])
        jobs_to_convert.append(
            {
                "game_path": game_path,
                "source": resolved.source if resolved is not None else None,
                "output_map": primary,
                "output_maps": maps,
            }
        )
    existing_by_source = (
        {entry.source: entry for entry in existing_textures.textures}
        if existing_textures is not None
        else {}
    )
    if (only or limit is not None) and existing_textures is not None and not force:
        old_sources = set(existing_by_source)
        new_sources = {job["game_path"] for job in jobs_to_convert}
        if old_sources - new_sources:
            raise ValueError("refusing to overwrite a textures manifest with a partial run")
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_marker(out_dir, extra_names)
    conversion = convert_textures(
        jobs_to_convert,
        existing_by_source,
        out_dir,
        imagetopaa_cmd,
        jobs_count=jobs,
        force=force,
        dry_run=dry_run,
    )
    if dry_run:
        return {
            "command": "convert",
            "materials": len(plans) + len(slot_only_records),
            "slot_only": len(slot_only_records),
            "slot_only_constants": slot_only_constants,
            "textures": len(jobs_to_convert),
            "to_convert": conversion["to_convert"],
            "cached": conversion["cached"],
            "commands": conversion["commands"],
            "dry_run": True,
            "exit_code": 0,
        }

    texture_entries = conversion["entries"]
    textures = {entry.source: entry for entry in texture_entries}
    for plan in plans:
        _pack_plan(plan, out_dir, textures, flip_green=flip_green)
    pack_errors = _pack_slot_only_base_colors(
        slot_only_records, out_dir, textures
    )
    material_rows = {
        _material_key(plan): _material_entry(plan, textures) for plan in plans
    }
    for record in slot_only_records:
        material_rows[_slot_only_key(record)] = _slot_only_material_entry(
            record, textures, out_dir, pack_errors
        )
    no_material = (
        survey.no_material
        if not only and limit is None
        else [model for model in survey.no_material if model in selected_models]
    )
    materials = MaterialsManifest(materials=material_rows, no_material=no_material)
    counts = StatusCounts(
        ok=sum(entry.status == "ok" for entry in texture_entries),
        failed=sum(entry.status == "failed" for entry in texture_entries),
        missing=sum(entry.status == "missing" for entry in texture_entries),
    )
    textures_manifest = TexturesManifest(counts=counts, textures=texture_entries)
    write_validated_json(
        out_dir / "textures_manifest.json",
        textures_manifest,
        schema_name="textures_manifest.schema.json",
    )
    write_validated_json(
        out_dir / "materials.json",
        materials,
        schema_name="materials.schema.json",
    )
    denominator = len(texture_entries)
    failure_ratio = (counts.failed + counts.missing) / denominator if denominator else 0.0
    exit_code = int(failure_ratio > max_failure_ratio)
    return {
        "command": "convert",
        "materials": len(material_rows),
        "slot_only": len(slot_only_records),
        "slot_only_constants": slot_only_constants,
        "textures": denominator,
        "to_convert": conversion["to_convert"],
        "cached": conversion["cached"],
        "status_counts": counts.model_dump(mode="json"),
        "failure_ratio": failure_ratio,
        "max_failure_ratio": max_failure_ratio,
        "commands": conversion["commands"],
        "exit_code": exit_code,
        "dry_run": False,
    }
