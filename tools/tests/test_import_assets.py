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
    assert options == {"master_root": "/Game/Materials/Masters", "masters": True, "replace": False}
    options = script["parse_args"](["--replace", "--no-masters", "--master-root", "/Game/Test/M"])
    assert options == {"master_root": "/Game/Test/M", "masters": False, "replace": True}


@pytest.mark.parametrize(
    "argv",
    [["--nope"], ["--master-root"], ["--master-root", "Game/M"], ["--master-root", "/Game/M/"], ["--master-root", "/Game/a b"]],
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
