#!/usr/bin/env python3
"""Build a validated, Unreal-free import plan from the A3 and A4 manifests."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import re
import runpy
import sys
from itertools import combinations
from pathlib import Path
from typing import Any, Optional, Sequence

from material_common import (
    SCHEMAS_DIR,
    canonical_model_path,
    canonical_path,
    load_json,
    safe_output_path,
    texture_png_path,
    validate_json_schema,
    write_validated_json,
)
from paths import symlink_ancestor
from texture_index import _slot_name, parse_slot_name

SCHEMA_VERSION = 1
MATERIAL_ASSET_NAME_LIMIT = 60
MASTER_MATERIALS = {
    "opaque": "M_Chernarus_Opaque",
    "cutout": "M_Chernarus_Cutout",
    "blend": "M_Chernarus_Blend",
}
ROLE_NAMES = ("base_color", "normal", "orm")
ROLE_KINDS = {"base_color": "bc", "normal": "n", "orm": "orm"}
ROLE_PACK_NAMES = {"base_color": "base_color", "normal": "normal", "orm": "specular"}
TEXTURE_SETTINGS = {
    "bc": ("default", True),
    "n": ("normalmap", False),
    "orm": ("masks", False),
}


def _load_mesh_asset_path():
    """Load the contract function without executing the editor script."""

    script = (
        Path(__file__).resolve().parents[2]
        / "ChernarusUE5"
        / "Content"
        / "Python"
        / "assemble_world.py"
    )
    namespace = runpy.run_path(
        str(script), init_globals={"ASSEMBLE_WORLD_IMPORT_ONLY": True}
    )
    return namespace["mesh_asset_path"]


# This is deliberately the B4 function, not a second implementation of its rules.
mesh_asset_path = _load_mesh_asset_path()


def _sanitise_asset_text(value: str) -> str:
    """Make an asset name fragment using the Unreal path character rule."""

    value = value.replace(" ", "_").lower()
    return re.sub(r"[^a-z0-9_/-]", "_", value)


def _checked_sanitised_path(value: str) -> str:
    value = _sanitise_asset_text(value)
    parts = value.split("/")
    if not value or any(
        not part
        or not all((ch.isascii() and ch.isalnum()) or ch in "_-" for ch in part)
        for part in parts
    ):
        raise ValueError("asset path has an empty or invalid component")
    return value


def _normalise_png(value: str) -> str:
    normalized = canonical_path(value, "material PNG", suffix=".png")
    if not normalized.startswith("textures/"):
        raise ValueError("material PNG must be below textures/")
    return normalized


def texture_asset_path(png: str) -> str:
    """Return the Unreal texture path for an A4-relative PNG path."""

    normalized = _normalise_png(png)
    below = normalized[len("textures/") : -len(".png")]
    return "/Game/Textures/" + _checked_sanitised_path(below)


def _kind_from_png(png: str, role: Optional[str] = None) -> Optional[str]:
    stem = png.rsplit("/", 1)[-1][:-4].lower()
    for suffix, kind in (("_bc", "bc"), ("_n", "n"), ("_orm", "orm")):
        if stem.endswith(suffix):
            kind_from_suffix = kind
            if role is not None and kind_from_suffix != ROLE_KINDS[role]:
                raise ValueError(f"PNG suffix does not match its material role: {png}")
            return kind_from_suffix
    if role is None:
        return None
    return ROLE_KINDS[role]


def material_asset_path(key: str, rvmat: Optional[str] = None) -> str:
    """Return a bounded, keyed material-instance asset path."""

    if key.count("|") != 1:
        raise ValueError("material key must contain one rvmat separator")
    slot_part, key_rvmat = key.split("|", 1)
    if rvmat is None:
        rvmat = key_rvmat
    if rvmat in ("", "-"):
        # a slot-only material (round 3 of A4): there is no rvmat, so name it after the
        # slot texture, or "const" for a generated colour; the key hash keeps it unique
        name = "const" if slot_part.casefold().startswith("const:") else slot_part
        stem = name.replace("\\", "/").rsplit("/", 1)[-1]
        stem = re.sub(r"\.paa$", "", stem, flags=re.IGNORECASE)
    else:
        stem = rvmat.replace("\\", "/").rsplit("/", 1)[-1]
        stem = re.sub(r"\.rvmat$", "", stem, flags=re.IGNORECASE)
    stem = _sanitise_asset_text(stem).replace("/", "_") or "material"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    suffix = "_" + digest
    stem_limit = MATERIAL_ASSET_NAME_LIMIT - len("MI_") - len(suffix)
    stem = stem[:stem_limit] or "material"
    return "/Game/Materials/Instances/MI_" + stem + suffix


def _normalise_constant(value: Any) -> list[float]:
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("a material constant must contain four channels")
    if any(
        isinstance(channel, bool)
        or not isinstance(channel, (int, float))
        or not math.isfinite(channel)
        for channel in value
    ):
        raise ValueError("a material constant must contain finite numbers")
    return list(value)


def _normalise_map_value(value: Any) -> Optional[dict]:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("a material map must be null, a PNG object, or a constant object")
    png = value.get("png")
    constant = value.get("constant")
    if png is not None and constant is not None:
        raise ValueError("a material map cannot contain both png and constant")
    if png is not None:
        return {"png": _normalise_png(png)}
    if constant is not None:
        return {"constant": _normalise_constant(constant)}
    raise ValueError("a material map needs png or constant")


def _load_models(path: Path) -> list[dict]:
    document = load_json(path)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("models manifest must have schema_version 1")
    raw_rows = document.get("models")
    if not isinstance(raw_rows, list):
        raise ValueError("models manifest models must be a list")
    rows: list[dict] = []
    seen: set[str] = set()
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise ValueError("each models manifest row must be an object")
        model_input = raw.get("model")
        model = canonical_model_path(model_input)
        status = raw.get("status")
        if status not in {"ok", "failed", "missing"}:
            raise ValueError(f"unsupported model status: {status}")
        slots = raw.get("material_slots", [])
        if not isinstance(slots, list) or any(not isinstance(slot, str) for slot in slots):
            raise ValueError("material_slots must be a list of strings")
        identity = model.casefold()
        if identity in seen:
            raise ValueError("models manifest contains a duplicate model")
        seen.add(identity)
        raw_fbx = raw.get("fbx")
        fbx = None
        if status == "ok" and raw_fbx is not None:
            if not isinstance(raw_fbx, str):
                raise ValueError("an OK model FBX path must be a string")
            fbx = canonical_path(raw_fbx, "FBX path", suffix=".fbx")
            if not fbx.startswith("fbx/"):
                raise ValueError("FBX path must be below fbx/")
        rows.append(
            {
                "model": model_input,
                "model_key": identity,
                "status": status,
                "fbx": fbx,
                "material_slots": list(slots),
            }
        )
    return rows


def _load_materials(materials_dir: Path) -> dict[str, dict]:
    document = load_json(materials_dir / "materials.json")
    if not isinstance(document, dict) or document.get("schema_version") != 2:
        raise ValueError("materials manifest must have schema_version 2")
    raw_materials = document.get("materials")
    if not isinstance(raw_materials, dict):
        raise ValueError("materials manifest materials must be an object")
    result: dict[str, dict] = {}
    for key, raw in raw_materials.items():
        if not isinstance(key, str) or not isinstance(raw, dict) or key.count("|") != 1:
            raise ValueError("each material needs a key and an object value")
        slot_part, key_rvmat = key.split("|", 1)
        if slot_part == "-":
            pass
        elif slot_part.casefold().startswith("const:"):
            raw_values = slot_part.split(":", 1)[1].split(",")
            if len(raw_values) != 4:
                raise ValueError("constant material key needs four channels")
            try:
                values = [float(value) for value in raw_values]
            except ValueError as error:
                raise ValueError("constant material key has an invalid channel") from error
            if not all(math.isfinite(value) for value in values):
                raise ValueError("constant material key has a non-finite channel")
        else:
            canonical_path(slot_part, "material key slot", suffix=".paa")
        if key_rvmat == "-":
            # slot-only material: the entry must say rvmat null, and the key needs a slot part
            if slot_part == "-" or raw.get("rvmat") is not None:
                raise ValueError("a '|-' material key needs a slot texture or constant and a null rvmat")
            rvmat = None
        else:
            key_rvmat_normalized = canonical_path(
                key_rvmat, "material key rvmat", suffix=".rvmat"
            )
            rvmat = canonical_path(
                raw.get("rvmat", key_rvmat), "material rvmat", suffix=".rvmat"
            )
            if rvmat != key_rvmat_normalized:
                raise ValueError("material key and entry rvmat differ")
        models = raw.get("models", [])
        if not isinstance(models, list) or any(not isinstance(model, str) for model in models):
            raise ValueError("material models must be a list of paths")
        slot_names = raw.get("slot_names", [])
        if not isinstance(slot_names, list) or any(
            not isinstance(slot, str) for slot in slot_names
        ):
            raise ValueError("material slot_names must be a list of strings")
        shader = raw.get("shader", "unknown")
        if not isinstance(shader, str) or not shader:
            raise ValueError("material shader must be a non-empty string")
        if shader.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", shader):
            raise ValueError("material shader must not be an absolute path")
        alpha = raw.get("alpha", "opaque")
        if alpha not in MASTER_MATERIALS:
            raise ValueError(f"unsupported material alpha: {alpha}")
        two_sided = raw.get("two_sided", False)
        if not isinstance(two_sided, bool):
            raise ValueError("material two_sided must be boolean")
        result[key] = {
            "key": key,
            "rvmat": rvmat,
            "models": [canonical_model_path(model) for model in models],
            "slot_names": list(slot_names),
            "shader": shader,
            "alpha": alpha,
            "two_sided": two_sided,
            "roles": {role: _normalise_map_value(raw.get(role)) for role in ROLE_NAMES},
        }
    return result


def _load_textures(materials_dir: Path) -> list[dict]:
    document = load_json(materials_dir / "textures_manifest.json")
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("textures manifest must have schema_version 1")
    raw_rows = document.get("textures")
    if not isinstance(raw_rows, list):
        raise ValueError("textures manifest textures must be a list")
    rows: list[dict] = []
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise ValueError("each textures manifest row must be an object")
        source = raw.get("source")
        if source is not None:
            source = canonical_path(source, "texture source", suffix=".paa")
        status = raw.get("status", "ok")
        if status not in {"ok", "failed", "missing"}:
            raise ValueError(f"unsupported texture status: {status}")
        output_maps = raw.get("output_maps")
        if output_maps is None:
            primary = raw.get("output_map")
            output_maps = [primary] if primary is not None else []
        if not isinstance(output_maps, list) or any(
            map_name not in {"bc", "n", "orm", "other"} for map_name in output_maps
        ):
            raise ValueError("texture output_maps contains an unsupported kind")
        png = raw.get("png")
        if png is not None:
            png = canonical_path(png, "texture manifest PNG", suffix=".png")
        rows.append(
            {
                "source": source,
                "status": status,
                "output_maps": list(output_maps),
                "png": png,
            }
        )
    return rows


def _manifest_texture_kinds(rows: Sequence[dict]) -> tuple[dict[str, str], set[str]]:
    kinds: dict[str, str] = {}
    unavailable: set[str] = set()
    for row in rows:
        source = row["source"]
        for map_name in row["output_maps"]:
            if map_name not in {"bc", "n", "orm"} or source is None:
                continue
            role = next(role for role, kind in ROLE_KINDS.items() if kind == map_name)
            expected = texture_png_path(source, ROLE_PACK_NAMES[role])
            if row["status"] == "ok":
                kinds[expected] = map_name
            else:
                unavailable.add(expected)
        png = row["png"]
        if png is not None and png.startswith("textures/"):
            kind = _kind_from_png(png)
            if kind is not None:
                if row["status"] == "ok":
                    kinds[png] = kind
                else:
                    unavailable.add(png)
    return kinds, unavailable


def _select_models(rows: Sequence[dict], only: Optional[Sequence[str]]) -> list[dict]:
    if not only:
        return sorted(rows, key=lambda row: row["model_key"])
    known = {row["model_key"] for row in rows}
    requested: set[str] = set()
    unknown: list[str] = []
    for value in only:
        identity = canonical_model_path(value).casefold()
        if identity not in known:
            unknown.append(value)
        else:
            requested.add(identity)
    if unknown:
        raise ValueError(f"--only names models absent from the manifest: {sorted(unknown)}")
    return sorted(
        (row for row in rows if row["model_key"] in requested),
        key=lambda row: row["model_key"],
    )


def _select_materials(
    materials: dict[str, dict], rows: Sequence[dict], filtered: bool
) -> dict[str, dict]:
    if not filtered:
        return dict(materials)
    selected = {row["model_key"] for row in rows}
    return {
        key: entry
        for key, entry in materials.items()
        if selected.intersection(model.casefold() for model in entry["models"])
    }


def _slot_key(value: str) -> str:
    normalized = _slot_name(value).replace("\\", "/")
    normalized = re.sub(r"^P3D:\s*", "P3D:", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\s*::\s*", "::", normalized)
    return normalized.strip().casefold()


def _slot_index(materials: dict[str, dict]) -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], set[str]] = {}
    for key, entry in materials.items():
        for model in entry["models"]:
            for slot in entry["slot_names"]:
                found.setdefault((model.casefold(), _slot_key(slot)), set()).add(key)
    return {identity: sorted(keys) for identity, keys in found.items()}


def _file_exists(root: Path, relative: Optional[str]) -> bool:
    if relative is None:
        return False
    try:
        path = safe_output_path(root, relative)
    except (OSError, ValueError):
        return False
    return path.is_file() and not path.is_symlink()


def _has_schema(path: Path, version: int, required: Sequence[str] = ()) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        document = load_json(path)
    except (OSError, ValueError, TypeError):
        return False
    return (
        isinstance(document, dict)
        and document.get("schema_version") == version
        and all(name in document for name in required)
    )


def _check_output(output: Path, input_paths: Sequence[Path]) -> None:
    """Refuse foreign destinations while allowing owned manifests and reruns."""

    if symlink_ancestor(output) is not None:
        raise ValueError("output path has a symlinked parent")
    if output.exists():
        if output.is_symlink() or not output.is_file():
            raise ValueError(
                "refusing to overwrite unrecognized output directory; "
                "output must be a regular file"
            )
        if not _has_schema(
            output, SCHEMA_VERSION, ("textures", "materials", "meshes", "summary")
        ):
            raise ValueError("refusing to overwrite an unrecognized output file")
    parent = output.parent
    if not parent.exists():
        return
    if not parent.is_dir():
        raise ValueError("output parent must be a directory")
    if not any(parent.iterdir()):
        return
    recognised = _has_schema(
        output, SCHEMA_VERSION, ("textures", "materials", "meshes", "summary")
    )
    for input_path in input_paths:
        try:
            if input_path.exists() and input_path.parent.resolve() == parent.resolve():
                recognised = True
                break
        except OSError:
            continue
    if not recognised:
        for name, version in (
            ("import_plan.json", SCHEMA_VERSION),
            ("models_manifest.json", 1),
            ("materials.json", 2),
            ("textures_manifest.json", 1),
            (".materials_pipeline.json", 1),
            (".blender_convert.json", 1),
        ):
            if _has_schema(parent / name, version):
                recognised = True
                break
    if not recognised and any(path.name != ".gitkeep" for path in parent.iterdir()):
        raise ValueError("refusing to overwrite unrecognized output directory")


def _validate_plan(plan: dict) -> None:
    schema = load_json(SCHEMAS_DIR / "import_plan.schema.json")
    validate_json_schema(plan, schema)


def _summary(
    textures: Sequence[dict], materials: Sequence[dict], meshes: Sequence[dict], problems: list[str]
) -> dict:
    problems = sorted(problems)
    slot_count = sum(len(mesh["slots"]) for mesh in meshes)
    checks = slot_count + len(meshes) + len(materials) + len(textures)
    ratio = len(problems) / checks if checks else (float(len(problems)) if problems else 0.0)
    return {
        "textures": len(textures),
        "materials": len(materials),
        "meshes": len(meshes),
        "slots": slot_count,
        "problem_count": len(problems),
        "problem_ratio": ratio,
        "problems": problems,
    }


def build_import_plan(
    models_manifest: Path, materials_dir: Path, only: Optional[Sequence[str]] = None
) -> dict:
    """Build and schema-check a plan without writing any files."""

    models_path = Path(models_manifest)
    materials_dir = Path(materials_dir)
    if not materials_dir.is_dir():
        raise ValueError("materials directory is not a directory")
    rows = _load_models(models_path)
    selected_rows = _select_models(rows, only)
    materials = _load_materials(materials_dir)
    texture_rows = _load_textures(materials_dir)
    filtered = bool(only)
    selected_materials = _select_materials(materials, selected_rows, filtered)
    manifest_kinds, unavailable = _manifest_texture_kinds(texture_rows)
    problems: list[str] = []

    material_rows: list[dict] = []
    texture_kinds: dict[str, str] = {}
    for key in sorted(selected_materials):
        entry = selected_materials[key]
        output_roles: dict[str, dict] = {}
        for role in ROLE_NAMES:
            value = entry["roles"][role]
            if value is None:
                output_roles[role] = {"default": True}
                continue
            if "constant" in value:
                output_roles[role] = {"constant": list(value["constant"])}
                continue
            png = value["png"]
            kind = _kind_from_png(png) or manifest_kinds.get(png) or ROLE_KINDS[role]
            if kind != ROLE_KINDS[role]:
                raise ValueError(f"PNG kind does not match its material role: {png}")
            previous = texture_kinds.setdefault(png, kind)
            if previous != kind:
                raise ValueError(f"PNG is used with conflicting kinds: {png}")
            output_roles[role] = {"texture": texture_asset_path(png)}
        material_rows.append(
            {
                "key": key,
                "asset_path": material_asset_path(key, entry["rvmat"] or "-"),
                "master": MASTER_MATERIALS[entry["alpha"]],
                "two_sided": entry["two_sided"],
                "shader": entry["shader"],
                **output_roles,
            }
        )

    textures: list[dict] = []
    for png in sorted(texture_kinds):
        kind = texture_kinds[png]
        compression, srgb = TEXTURE_SETTINGS[kind]
        textures.append(
            {
                "png": png,
                "asset_path": texture_asset_path(png),
                "kind": kind,
                "srgb": srgb,
                "compression": compression,
            }
        )
        if png in unavailable or not _file_exists(materials_dir, png):
            problems.append(f"missing PNG: {png}")

    texture_groups: dict[str, list[str]] = {}
    for texture in textures:
        texture_groups.setdefault(texture["asset_path"], []).append(texture["png"])
    for asset_path, pngs in sorted(texture_groups.items()):
        for left, right in combinations(sorted(pngs), 2):
            problems.append(
                f"texture asset path collision: {asset_path}: {left} + {right}"
            )

    material_groups: dict[str, list[str]] = {}
    for material in material_rows:
        material_groups.setdefault(material["asset_path"], []).append(material["key"])
    for asset_path, keys in sorted(material_groups.items()):
        for left, right in combinations(sorted(keys), 2):
            problems.append(
                f"material asset path collision: {asset_path}: {left} + {right}"
            )

    slot_index = _slot_index(selected_materials)
    meshes: list[dict] = []
    for row in selected_rows:
        if row["status"] != "ok":
            continue
        model = row["model"]
        fbx = row["fbx"]
        if not _file_exists(models_path.parent, fbx):
            if fbx is None:
                problems.append(f"model {model}: FBX path is missing")
            else:
                problems.append(f"model {model}: missing FBX: {fbx}")
        asset_path = mesh_asset_path(model)
        if asset_path is None:
            problems.append(f"model {model}: no valid mesh asset path")
        slots: list[Optional[str]] = []
        for index, raw_slot in enumerate(row["material_slots"]):
            parsed = parse_slot_name(raw_slot)
            candidates = slot_index.get((row["model_key"], _slot_key(raw_slot)), [])
            if parsed.kind == "no_material":
                slots.append(None)
            elif not candidates:
                slots.append(None)
                problems.append(f"model {model} slot {index}: no material entry matched")
            else:
                if len(candidates) > 1:
                    problems.append(
                        f"model {model} slot {index}: ambiguous material entries: "
                        + ", ".join(candidates)
                    )
                slots.append(candidates[0])
        meshes.append(
            {
                "model": model,
                "fbx": fbx,
                "asset_path": asset_path,
                "slots": slots,
            }
        )

    mesh_groups: dict[str, list[str]] = {}
    for mesh in meshes:
        if mesh["asset_path"] is not None:
            mesh_groups.setdefault(mesh["asset_path"], []).append(mesh["model"])
    for asset_path, models in sorted(mesh_groups.items()):
        for left, right in combinations(sorted(models), 2):
            problems.append(
                f"mesh asset path collision: {asset_path}: {left} + {right}"
            )

    meshes.sort(key=lambda mesh: mesh["model"])
    material_rows.sort(key=lambda material: material["key"])
    plan = {
        "schema_version": SCHEMA_VERSION,
        "textures": textures,
        "materials": material_rows,
        "meshes": meshes,
        "summary": _summary(textures, material_rows, meshes, problems),
    }
    _validate_plan(plan)
    return plan


def run_import_plan(
    models_manifest: Path,
    materials_dir: Path,
    output: Path,
    *,
    only: Optional[Sequence[str]] = None,
    max_problem_ratio: float = 0.02,
    dry_run: bool = False,
) -> dict:
    """Build the plan, optionally write it, and return the CLI report."""

    models_path = Path(models_manifest)
    materials_dir = Path(materials_dir)
    output = Path(output)
    if (
        isinstance(max_problem_ratio, bool)
        or not isinstance(max_problem_ratio, (int, float))
        or not math.isfinite(max_problem_ratio)
        or not 0.0 <= max_problem_ratio <= 1.0
    ):
        raise ValueError("maximum problem ratio must be between 0 and 1")
    input_paths = [
        models_path,
        materials_dir / "materials.json",
        materials_dir / "textures_manifest.json",
    ]
    for input_path in input_paths:
        if output.resolve() == input_path.resolve():
            raise ValueError("import plan output must not overwrite an input manifest")
    _check_output(output, input_paths)
    plan = build_import_plan(models_path, materials_dir, only=only)
    ratio = plan["summary"]["problem_ratio"]
    exit_code = int(ratio > max_problem_ratio)
    if not dry_run:
        write_validated_json(output, plan, schema_name="import_plan.schema.json")
    return {
        "command": "import-plan",
        "textures": len(plan["textures"]),
        "materials": len(plan["materials"]),
        "meshes": len(plan["meshes"]),
        "slots": plan["summary"]["slots"],
        "problem_count": plan["summary"]["problem_count"],
        "problem_ratio": ratio,
        "max_problem_ratio": max_problem_ratio,
        "exit_code": exit_code,
        "dry_run": dry_run,
        "output": output.name,
        "plan": plan,
    }


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return build_parser().parse_args(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        lines = [line for line in errors.getvalue().splitlines() if line.strip()]
        message = lines[-1] if lines else "argument parsing failed"
        raise ValueError(message) from error
    except argparse.ArgumentError as error:
        raise ValueError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="import_plan", description=__doc__)
    parser.add_argument("--models-manifest", required=True, type=Path)
    parser.add_argument("--materials-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--only", nargs="+", action="extend", metavar="MODEL")
    parser.add_argument("--max-problem-ratio", type=float, default=0.02)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    try:
        args = _parse_args(argv)
        report = run_import_plan(
            models_manifest=args.models_manifest,
            materials_dir=args.materials_dir,
            output=args.output,
            only=args.only,
            max_problem_ratio=args.max_problem_ratio,
            dry_run=args.dry_run,
        )
        public_report = {key: value for key, value in report.items() if key != "plan"}
        output = json.dumps(public_report, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = " ".join(str(error).splitlines())
        print(f"error: {message}", file=sys.stderr)
        return 2
    print(output)
    return int(report.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
