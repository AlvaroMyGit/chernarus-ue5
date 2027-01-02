"""Tests for the parts of import_assets.py that do not need Unreal.

The engine part (master materials, later textures, instances and meshes) is proven by the
headless editor run described in docs/WORKPLAN.md (slice B8), not here. These cover the
argument parsing and the constants the later steps and the import plan rely on.
"""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parent
SCRIPT = REPO / "ChernarusUE5" / "Content" / "Python" / "import_assets.py"


@pytest.fixture(scope="module")
def script():
    saved = sys.modules.get("unreal")
    sys.modules["unreal"] = SimpleNamespace()
    try:
        return runpy.run_path(str(SCRIPT), init_globals={"IMPORT_ASSETS_IMPORT_ONLY": True})
    finally:
        if saved is not None:
            sys.modules["unreal"] = saved
        else:
            sys.modules.pop("unreal", None)


def test_parse_args_defaults_and_flags(script):
    options = script["parse_args"]([])
    assert options == {"master_root": "/Game/Materials/Masters", "masters": True, "replace": False,
                       "plan": None, "png_root": None, "limit": None}
    options = script["parse_args"](["--replace", "--no-masters", "--master-root", "/Game/Test/M"])
    assert options["master_root"] == "/Game/Test/M" and options["masters"] is False and options["replace"] is True


def test_a_plan_turns_the_masters_step_off_unless_asked(script):
    parse = script["parse_args"]
    planned = parse(["--plan", "p.json", "--png-root", "out", "--limit", "40"])
    assert planned["masters"] is False and planned["limit"] == 40
    assert planned["plan"] == "p.json" and planned["png_root"] == "out"
    assert parse(["--plan", "p.json", "--png-root", "out", "--masters"])["masters"] is True


@pytest.mark.parametrize(
    "argv",
    [["--nope"], ["--master-root"], ["--master-root", "Game/M"], ["--master-root", "/Game/M/"], ["--master-root", "/Game/a b"],
     ["--plan", "p.json"], ["--png-root", "out"], ["--limit", "5"],
     ["--plan", "p.json", "--png-root", "out", "--limit", "abc"], ["--plan", "p.json", "--png-root", "out", "--limit", "0"]],
)
def test_parse_args_rejects_bad_input(script, argv):
    with pytest.raises(SystemExit):
        script["parse_args"](argv)


def test_masters_match_the_import_plan_contract(script):
    # docs/briefs/A5-import-plan.md names these masters by alpha mode
    masters = {name: (mode, two_sided) for name, mode, two_sided in script["MASTERS"]}
    assert masters == {
        "M_Chernarus_Opaque": ("BLEND_OPAQUE", False),
        "M_Chernarus_Cutout": ("BLEND_MASKED", True),
        "M_Chernarus_Blend": ("BLEND_TRANSLUCENT", True),
    }


def test_parameters_follow_the_three_roles(script):
    roles = ("BaseColor", "Normal", "ORM")
    assert script["TEXTURE_PARAMETERS"] == tuple(r + "Tex" for r in roles)
    assert set(script["VECTOR_PARAMETERS"]) == {r + "Const" for r in roles}
    assert script["SCALAR_PARAMETERS"] == tuple("Use" + r + "Tex" for r in roles)


def test_constant_defaults_use_the_materials_json_encoding(script):
    defaults = script["VECTOR_PARAMETERS"]
    assert defaults["NormalConst"] == (0.5, 0.5, 1.0, 1.0)  # a flat normal as a colour
    ao, roughness, metallic, alpha = defaults["ORMConst"]
    assert (ao, metallic, alpha) == (1.0, 0.0, 1.0) and 0.0 < roughness < 1.0
    assert all(len(v) == 4 for v in defaults.values())


def plan_dict(**changes):
    value = {
        "schema_version": 1,
        "textures": [
            {"png": "textures/a_bc.png", "asset_path": "/Game/Textures/a_bc", "kind": "bc", "srgb": True, "compression": "default"},
            {"png": "textures/b_n.png", "asset_path": "/Game/Textures/b_n", "kind": "n", "srgb": False, "compression": "normalmap"},
            {"png": "textures/c_orm.png", "asset_path": "/Game/Textures/c_orm", "kind": "orm", "srgb": False, "compression": "masks"},
        ],
        "materials": [
            {"key": "k1", "asset_path": "/Game/Materials/Instances/MI_a", "master": "M_Chernarus_Opaque", "two_sided": False,
             "shader": "Super", "base_color": {"texture": "/Game/Textures/a_bc"}, "normal": {"constant": [0.5, 0.5, 1.0, 1.0]},
             "orm": {"default": True}},
            {"key": "k2", "asset_path": "/Game/Materials/Instances/MI_b", "master": "M_Chernarus_Cutout", "two_sided": True,
             "shader": "TreeAdv", "base_color": {"texture": "/Game/Textures/b_n"}, "normal": {"default": True}, "orm": None},
        ],
        "meshes": [],
        "summary": {"problems": []},
    }
    value.update(changes)
    return value


def test_load_plan_accepts_a_good_plan_and_refuses_bad_ones(script, tmp_path):
    import json

    def write(value):
        path = tmp_path / "plan.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    assert script["load_plan"](write(plan_dict()))["schema_version"] == 1
    with pytest.raises(SystemExit):
        script["load_plan"](write(plan_dict(schema_version=2)))
    broken = plan_dict()
    del broken["meshes"]
    with pytest.raises(SystemExit):
        script["load_plan"](write(broken))
    with pytest.raises(SystemExit, match="collision"):
        script["load_plan"](write(plan_dict(summary={"problems": ["asset path collision: /Game/Textures/a_bc"]})))
    # unmatched slots are reported by the plan but do not stop the import
    assert script["load_plan"](write(plan_dict(summary={"problems": ["model x slot 1: no material entry matched"]})))


def test_select_plan_limits_materials_and_their_textures(script):
    plan = plan_dict()
    textures, materials = script["select_plan"](plan, None)
    assert len(textures) == 3 and len(materials) == 2
    textures, materials = script["select_plan"](plan, 1)
    assert [m["key"] for m in materials] == ["k1"]
    assert [t["asset_path"] for t in textures] == ["/Game/Textures/a_bc"]


def test_split_asset_path_and_role_tables(script):
    assert script["split_asset_path"]("/Game/Textures/x/y_bc") == ("/Game/Textures/x", "y_bc")
    assert set(script["ROLE_PARAMETERS"]) == {"base_color", "normal", "orm"}
    for texture_name, const_name, use_name in script["ROLE_PARAMETERS"].values():
        assert texture_name in script["TEXTURE_PARAMETERS"] and const_name in script["VECTOR_PARAMETERS"]
        assert use_name in script["SCALAR_PARAMETERS"]
    assert set(script["COMPRESSION"]) == {"default", "normalmap", "masks"}
