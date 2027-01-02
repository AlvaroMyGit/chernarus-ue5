"""Synthetic acceptance checks for the offline Unreal import plan."""

import hashlib
import json
import runpy
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1]
MATERIALS_DIR = TOOLS_DIR / "05_materials"
REPO = TOOLS_DIR.parent
sys.path.insert(0, str(MATERIALS_DIR))

import import_plan

MODEL = "dz/synthetic/alpha.p3d"
SLOT_A = "P3D: wall_co.paa :: wall.rvmat"
SLOT_B = "P3D: roof_co.paa :: roof.rvmat"
KEY_A = "dz/synthetic/wall_co.paa|dz/synthetic/wall.rvmat"
KEY_B = "dz/synthetic/roof_co.paa|dz/synthetic/roof.rvmat"
RV_A = "dz/synthetic/wall.rvmat"
RV_B = "dz/synthetic/roof.rvmat"
PNG_A = "textures/dz/synthetic/wall_co_bc.png"
PNG_B = "textures/dz/synthetic/roof_co_bc.png"
DEFAULT_SENTINEL = object()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def write_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (1, 1), (10, 20, 30, 40)).save(path)


def model_row(model: str, slots: list[str], status: str = "ok", fbx=DEFAULT_SENTINEL) -> dict:
    if fbx is DEFAULT_SENTINEL:
        fbx = (
            "fbx/" + model.replace("\\", "/")[:-4].lower() + ".fbx"
            if status == "ok"
            else None
        )
    return {"model": model, "status": status, "fbx": fbx, "material_slots": slots}


def material(
    key: str,
    rvmat: str,
    slot_names: list[str],
    *,
    models: list[str] | None = None,
    base_color=None,
    normal=None,
    orm=None,
    alpha: str = "opaque",
    two_sided: bool = False,
) -> tuple[str, dict]:
    return key, {
        "rvmat": rvmat,
        "slot_texture": None,
        "slot_names": slot_names,
        "base_color": base_color,
        "normal": normal,
        "orm": orm,
        "alpha": alpha,
        "two_sided": two_sided,
        "shader": "Synthetic",
        "notes": [],
        "models": [MODEL] if models is None else models,
    }


def texture_row(source: str, maps: list[str], status: str = "ok") -> dict:
    ok = status == "ok"
    return {
        "source": source,
        "status": status,
        "message": None if ok else "synthetic missing source",
        "png": "source_png/" + source[:-4] + ".png" if ok else None,
        "source_size": 1 if ok else None,
        "source_sha256": "0" * 64 if ok else None,
        "tool_version": "synthetic",
        "output_map": maps[0],
        "output_maps": maps,
    }


def default_materials() -> list[tuple[str, dict]]:
    # Reverse the slot order in the input mapping to prove that it is irrelevant.
    return [
        material(
            KEY_B,
            RV_B,
            [SLOT_B],
            base_color={"png": PNG_B},
            alpha="cutout",
            two_sided=True,
        ),
        material(KEY_A, RV_A, [SLOT_A], base_color={"png": PNG_A}),
    ]


def make_case(
    tmp_path: Path,
    *,
    models: list[dict] | None = None,
    materials: list[tuple[str, dict]] | None = None,
    texture_rows: list[dict] | None = None,
    png_paths: set[str] | None = None,
    fbx_paths: set[str] | None = None,
) -> dict:
    default_materials_input = materials is None
    if models is None:
        models = [model_row(MODEL, [SLOT_A, SLOT_B])]
    if materials is None:
        materials = default_materials()
    material_map = dict(materials)
    if texture_rows is None:
        texture_rows = (
            [
                texture_row("dz/synthetic/wall_co.paa", ["bc"]),
                texture_row("dz/synthetic/roof_co.paa", ["bc"]),
            ]
            if default_materials_input
            else []
        )
    models_dir = tmp_path / "models"
    materials_dir = tmp_path / "a4"
    models_path = models_dir / "models_manifest.json"
    write_json(models_path, {"schema_version": 1, "models": models})
    write_json(
        materials_dir / "materials.json",
        {"schema_version": 2, "materials": material_map, "no_material": []},
    )
    write_json(
        materials_dir / "textures_manifest.json",
        {
            "schema_version": 1,
            "counts": {"ok": len(texture_rows), "failed": 0, "missing": 0},
            "textures": texture_rows,
        },
    )
    if png_paths is None:
        png_paths = {
            entry[role]["png"]
            for entry in material_map.values()
            for role in ("base_color", "normal", "orm")
            if entry.get(role) is not None and entry[role].get("png") is not None
        }
    if fbx_paths is None:
        fbx_paths = {
            row["fbx"] for row in models if row["status"] == "ok" and row["fbx"] is not None
        }
    for relative in png_paths:
        write_png(materials_dir.joinpath(*relative.split("/")))
    for relative in fbx_paths:
        path = models_dir.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic fbx")
    return {
        "models": models_path,
        "materials_dir": materials_dir,
        "models_dir": models_dir,
        "models_rows": models,
        "material_map": material_map,
    }


def load_assemble_script():
    """Load the B4 helper without running its editor entry point."""

    script = REPO / "ChernarusUE5" / "Content" / "Python" / "assemble_world.py"
    saved = sys.modules.get("unreal")
    sys.modules.pop("unreal", None)
    try:
        return runpy.run_path(str(script), init_globals={"ASSEMBLE_WORLD_IMPORT_ONLY": True})
    finally:
        if saved is not None:
            sys.modules["unreal"] = saved
        else:
            sys.modules.pop("unreal", None)


@pytest.fixture(scope="module")
def assemble_script():
    return load_assemble_script()


def test_acceptance_1_slots_follow_manifest_order(tmp_path):
    suffixed_a = "P3D: wall_co.paa.001 :: wall.rvmat.002"
    suffixed_b = "P3D: roof_co.paa.003 :: roof.rvmat.004"
    case = make_case(
        tmp_path, models=[model_row(MODEL, [suffixed_a, suffixed_b])]
    )
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    assert plan["meshes"][0]["slots"] == [KEY_A, KEY_B]
    assert [row["key"] for row in plan["materials"]] == sorted([KEY_A, KEY_B])
    assert plan["summary"]["problems"] == []


def test_acceptance_2_no_material_unmatched_and_ambiguous_slots(tmp_path):
    ambiguous_slot = "P3D: shared_co.paa :: shared.rvmat"
    key_one = "dz/synthetic/one_co.paa|dz/synthetic/one.rvmat"
    key_two = "dz/synthetic/two_co.paa|dz/synthetic/two.rvmat"
    materials = [
        material(key_two, "dz/synthetic/two.rvmat", [ambiguous_slot]),
        material(key_one, "dz/synthetic/one.rvmat", [ambiguous_slot]),
    ]
    case = make_case(
        tmp_path,
        models=[
            model_row(
                MODEL,
                [
                    "P3D: no material.045",
                    "P3D: absent_co.paa :: absent.rvmat",
                    ambiguous_slot,
                ],
            )
        ],
        materials=materials,
        png_paths=set(),
    )
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    slots = plan["meshes"][0]["slots"]
    assert slots[:2] == [None, None]
    assert slots[2] == sorted([key_one, key_two])[0]
    problems = plan["summary"]["problems"]
    assert not any("slot 0" in problem for problem in problems)
    assert any("no material entry matched" in problem for problem in problems)
    assert any(
        "ambiguous" in problem and key_one in problem and key_two in problem
        for problem in problems
    )


def test_acceptance_3_asset_paths_hash_cap_collision_and_mesh_reuse(tmp_path, assemble_script):
    assert import_plan.texture_asset_path(
        "textures/dz/synthetic/A B!_co_bc.png"
    ) == "/Game/Textures/dz/synthetic/a_b__co_bc"
    long_rvmat = "dz/synthetic/" + "Long Name!" * 8 + ".rvmat"
    long_key = "dz/synthetic/wall_co.paa|" + long_rvmat
    material_path = import_plan.material_asset_path(long_key)
    assert material_path.endswith("_" + hashlib.sha1(long_key.encode()).hexdigest()[:8])
    assert len(material_path.rsplit("/", 1)[-1]) <= 60
    assert " " not in material_path and "!" not in material_path

    collision_a = "textures/dz/synthetic/a b_co_bc.png"
    collision_b = "textures/dz/synthetic/a#b_co_bc.png"
    materials = [
        material(KEY_A, RV_A, [SLOT_A], base_color={"png": collision_a}),
        material(KEY_B, RV_B, [SLOT_B], base_color={"png": collision_b}),
    ]
    case = make_case(tmp_path, materials=materials)
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    assert len(plan["textures"]) == 2
    assert len({row["asset_path"] for row in plan["textures"]}) == 1
    assert any("texture asset path collision" in problem for problem in plan["summary"]["problems"])
    assert plan["meshes"][0]["asset_path"] == assemble_script["mesh_asset_path"](MODEL)

    raw_model = "DZ\\Synthetic\\Alpha.P3D"
    spelling_case = make_case(
        tmp_path / "spelling", models=[model_row(raw_model, [SLOT_A, SLOT_B])]
    )
    spelling_plan = import_plan.build_import_plan(
        spelling_case["models"], spelling_case["materials_dir"]
    )
    assert spelling_plan["meshes"][0]["model"] == raw_model
    assert spelling_plan["meshes"][0]["asset_path"] == assemble_script["mesh_asset_path"](
        raw_model
    )
    assert spelling_plan["meshes"][0]["slots"] == [KEY_A, KEY_B]


def test_acceptance_4_roles_alpha_and_two_sided(tmp_path):
    color_png = "textures/dz/synthetic/color_bc.png"
    constant = [0.1, 0.2, 0.3, 1.0]
    orm_constant = [0.4, 0.5, 0.6, 1.0]
    keys = [
        "dz/synthetic/opaque_co.paa|dz/synthetic/opaque.rvmat",
        "dz/synthetic/cutout_co.paa|dz/synthetic/cutout.rvmat",
        "dz/synthetic/blend_co.paa|dz/synthetic/blend.rvmat",
    ]
    slots = [
        "P3D: opaque_co.paa :: opaque.rvmat",
        "P3D: cutout_co.paa :: cutout.rvmat",
        "P3D: blend_co.paa :: blend.rvmat",
    ]
    materials = [
        material(
            keys[0],
            "dz/synthetic/opaque.rvmat",
            [slots[0]],
            base_color={"png": color_png},
            normal={"constant": constant},
        ),
        material(
            keys[1],
            "dz/synthetic/cutout.rvmat",
            [slots[1]],
            orm={"constant": orm_constant},
            alpha="cutout",
            two_sided=True,
        ),
        material(keys[2], "dz/synthetic/blend.rvmat", [slots[2]], alpha="blend"),
    ]
    case = make_case(
        tmp_path,
        models=[model_row(MODEL, slots)],
        materials=materials,
        png_paths={color_png},
    )
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    rows = {row["key"]: row for row in plan["materials"]}
    opaque = rows[keys[0]]
    assert opaque["base_color"] == {
        "texture": import_plan.texture_asset_path(color_png)
    }
    assert opaque["normal"] == {"constant": constant}
    assert opaque["orm"] == {"default": True}
    assert opaque["master"] == "M_Chernarus_Opaque"
    assert rows[keys[1]]["master"] == "M_Chernarus_Cutout"
    assert rows[keys[1]]["orm"] == {"constant": orm_constant}
    assert rows[keys[1]]["two_sided"] is True
    assert rows[keys[2]]["master"] == "M_Chernarus_Blend"
    assert rows[keys[2]]["base_color"] == {"default": True}


def test_acceptance_5_only_used_pngs_and_texture_settings(tmp_path):
    source = "dz/synthetic/pack.paa"
    pngs = {
        "base_color": "textures/dz/synthetic/pack_bc.png",
        "normal": "textures/dz/synthetic/pack_n.png",
        "orm": "textures/dz/synthetic/pack_orm.png",
    }
    key = "dz/synthetic/pack_co.paa|dz/synthetic/pack.rvmat"
    materials = [
        material(
            key,
            "dz/synthetic/pack.rvmat",
            [SLOT_A],
            base_color={"png": pngs["base_color"]},
            normal={"png": pngs["normal"]},
            orm={"png": pngs["orm"]},
        )
    ]
    unused_png = "textures/dz/synthetic/unused_bc.png"
    rows = [texture_row(source, ["bc", "n", "orm"]), texture_row("dz/synthetic/unused.paa", ["bc"])]
    case = make_case(
        tmp_path,
        models=[model_row(MODEL, [SLOT_A])],
        materials=materials,
        texture_rows=rows,
        png_paths=set(pngs.values()) | {unused_png},
    )
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    assert {row["png"] for row in plan["textures"]} == set(pngs.values())
    assert unused_png not in {row["png"] for row in plan["textures"]}
    by_kind = {row["kind"]: row for row in plan["textures"]}
    assert by_kind["bc"]["srgb"] is True
    assert by_kind["bc"]["compression"] == "default"
    assert by_kind["n"]["srgb"] is False
    assert by_kind["n"]["compression"] == "normalmap"
    assert by_kind["orm"]["srgb"] is False
    assert by_kind["orm"]["compression"] == "masks"


def test_acceptance_6_determinism_schema_and_missing_files(tmp_path):
    case = make_case(tmp_path / "good")
    output = tmp_path / "good" / "out" / "import_plan.json"
    first = import_plan.run_import_plan(
        case["models"], case["materials_dir"], output, max_problem_ratio=1.0
    )
    first_bytes = output.read_bytes()
    second = import_plan.run_import_plan(
        case["models"], case["materials_dir"], output, max_problem_ratio=1.0
    )
    assert first["exit_code"] == second["exit_code"] == 0
    assert output.read_bytes() == first_bytes
    plan = json.loads(output.read_text(encoding="utf-8"))
    schema = json.loads((TOOLS_DIR / "schemas" / "import_plan.schema.json").read_text())
    jsonschema.validate(plan, schema)

    missing = make_case(tmp_path / "missing", png_paths=set(), fbx_paths=set())
    missing_plan = import_plan.build_import_plan(missing["models"], missing["materials_dir"])
    problems = missing_plan["summary"]["problems"]
    assert any("missing PNG" in problem for problem in problems)
    assert any("missing FBX" in problem for problem in problems)
    report = import_plan.run_import_plan(
        missing["models"],
        missing["materials_dir"],
        tmp_path / "missing" / "out" / "import_plan.json",
        max_problem_ratio=0.0,
    )
    assert report["exit_code"] == 1


def test_acceptance_7_cli_script_from_own_folder_and_dry_run(tmp_path):
    case = make_case(tmp_path)
    output = tmp_path / "dry" / "import_plan.json"
    result = subprocess.run(
        [
            sys.executable,
            "import_plan.py",
            "--models-manifest",
            str(case["models"]),
            "--materials-dir",
            str(case["materials_dir"]),
            "--output",
            str(output),
            "--dry-run",
        ],
        cwd=MATERIALS_DIR,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["dry_run"] is True
    assert not output.exists()


def test_slot_only_materials_from_a4_round_3(tmp_path):
    """`<texture>|-` and `const:...|-` keys (rvmat null) are planned and matched like the others."""
    tex_slot = "P3D: plain_co.paa :: default.rvmat"
    const_slot = "P3D: #(argb,8,8,3)color(0.5,0.5,0.5,1.0,co) :: missing.rvmat"
    tex_key = "dz/synthetic/plain_co.paa|-"
    const_key = "const:0.5,0.5,0.5,1.0|-"
    png = "textures/dz/synthetic/plain_co_bc.png"
    tex_name, tex_entry = material(tex_key, None, [tex_slot], base_color={"png": png}, alpha="cutout")
    const_name, const_entry = material(const_key, None, [const_slot], base_color={"constant": [0.5, 0.5, 0.5, 1.0]})
    case = make_case(
        tmp_path,
        models=[model_row(MODEL, [tex_slot, const_slot])],
        materials=[(const_name, const_entry), (tex_name, tex_entry)],
        texture_rows=[texture_row("dz/synthetic/plain_co.paa", ["bc"])],
    )
    plan = import_plan.build_import_plan(case["models"], case["materials_dir"])
    assert plan["meshes"][0]["slots"] == [tex_key, const_key]
    assert not plan["summary"]["problems"]
    rows = {row["key"]: row for row in plan["materials"]}
    assert rows[tex_key]["master"] == "M_Chernarus_Cutout"
    assert rows[tex_key]["asset_path"].startswith("/Game/Materials/Instances/MI_plain_co_")
    assert rows[const_key]["asset_path"].startswith("/Game/Materials/Instances/MI_const_")
    assert rows[const_key]["base_color"] == {"constant": [0.5, 0.5, 0.5, 1.0]}
    jsonschema.validate(plan, json.loads((TOOLS_DIR / "schemas" / "import_plan.schema.json").read_text()))


def test_a_bar_material_key_needs_a_slot_and_a_null_rvmat(tmp_path):
    name, entry = material("-|-", None, ["P3D: x"])
    case = make_case(tmp_path, models=[model_row(MODEL, ["P3D: x"])], materials=[(name, entry)], texture_rows=[])
    with pytest.raises(ValueError, match="null rvmat"):
        import_plan.build_import_plan(case["models"], case["materials_dir"])
    name, entry = material("dz/synthetic/x_co.paa|-", "dz/synthetic/x.rvmat", ["P3D: x"])
    case = make_case(tmp_path / "two", models=[model_row(MODEL, ["P3D: x"])], materials=[(name, entry)], texture_rows=[])
    with pytest.raises(ValueError, match="null rvmat"):
        import_plan.build_import_plan(case["models"], case["materials_dir"])
