"""Tests for the parts of build_full_terrain.py that do not need Unreal.

The engine part (level, import, proxies, material, save) is proven by the headless editor
run described in docs/WORKPLAN.md (slice B4b), not here. These cover argument parsing and
the manifest checks, and that the script agrees with the Python tools on the encoding and
the proxy arithmetic.
"""

import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parent
SCRIPT = REPO / "ChernarusUE5" / "Content" / "Python" / "build_full_terrain.py"
sys.path.insert(0, str(TOOLS / "03_coord_transform"))
import config  # noqa: E402


@pytest.fixture(scope="module")
def script():
    saved = sys.modules.get("unreal")
    sys.modules["unreal"] = SimpleNamespace()
    try:
        return runpy.run_path(str(SCRIPT), init_globals={"BUILD_FULL_TERRAIN_IMPORT_ONLY": True})
    finally:
        if saved is not None:
            sys.modules["unreal"] = saved
        else:
            sys.modules.pop("unreal", None)


def manifest(**changes):
    value = {
        "schema_version": 1,
        "height_encoding": config.HEIGHT_ENCODING_ID,
        "scale_ue": [750.0, 750.0, config.LANDSCAPE_Z_SCALE],
        "quads": 2079,
    }
    value.update(changes)
    return value


def write(tmp_path, value):
    (tmp_path / "landscape_manifest.json").write_text(json.dumps(value), encoding="utf-8")
    return tmp_path


def test_constants_match_the_python_tools(script):
    assert script["EXPECTED_ENCODING"] == config.HEIGHT_ENCODING_ID
    assert script["EXPECTED_Z_SCALE"] == config.LANDSCAPE_Z_SCALE
    assert script["QUADS_PER_COMPONENT"] == 63
    # The full map is 33 x 33 components; with 4 per proxy that is 9 x 9 = 81 proxies.
    components = (config.LANDSCAPE_FULL_MAP_SIZE - 1) // script["QUADS_PER_COMPONENT"]
    assert components == 33


def test_parse_args_defaults_and_flags(script):
    parse = script["parse_args"]
    options = parse(["C:/x/landscape"])
    assert options["landscape_dir"] == "C:/x/landscape"
    assert options["grid_size"] == 4 and options["material"] and options["save"]
    assert options["streamed"] is False
    options = parse(
        ["dir", "--grid-size", "8", "--no-save", "--no-material", "--streamed", "--save-level", "/Game/Maps/T"]
    )
    assert options["grid_size"] == 8 and not options["save"] and not options["material"]
    assert options["streamed"] is True and options["save_level"] == "/Game/Maps/T"


@pytest.mark.parametrize(
    "argv",
    [[], ["dir", "--grid-size", "0"], ["dir", "--grid-size", "17"], ["dir", "--grid-size", "abc"], ["dir", "--nope"], ["a", "b"], ["dir", "--grid-size"]],
)
def test_parse_args_rejects_bad_input(script, argv):
    with pytest.raises(SystemExit):
        script["parse_args"](argv)


def test_load_manifest_accepts_the_current_encoding(script, tmp_path):
    assert script["load_manifest"](write(tmp_path, manifest()))["quads"] == 2079


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 2},
        {"height_encoding": "ue-landscape-z200-mid32768-v1"},  # the old, clipping encoding
        {"scale_ue": [750.0, 750.0, 200.0]},
        {"quads": 2080},
    ],
)
def test_load_manifest_refuses_stale_or_inconsistent_exports(script, tmp_path, changes):
    with pytest.raises(SystemExit):
        script["load_manifest"](write(tmp_path, manifest(**changes)))
