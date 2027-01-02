"""Tests for the pure parts of assemble_world.py and its dry-run path.

The engine part (spawning actors, instancing) is proven by the headless editor run
described in docs/contracts/ue_asset_paths.md, not here. These tests cover what does
not need Unreal: asset paths, index and shard validation, the rotation check, the
argument parser, and a dry run against a stand-in ``unreal`` module.
"""

import json
import math
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ChernarusUE5" / "Content" / "Python" / "assemble_world.py"
IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1]


def load_script(fake_unreal=None):
    """The script's namespace, without running main()."""
    saved = sys.modules.get("unreal")
    if fake_unreal is not None:
        sys.modules["unreal"] = fake_unreal
    else:
        sys.modules.pop("unreal", None)
    try:
        return runpy.run_path(str(SCRIPT), init_globals={"ASSEMBLE_WORLD_IMPORT_ONLY": True})
    finally:
        if saved is not None:
            sys.modules["unreal"] = saved
        else:
            sys.modules.pop("unreal", None)


@pytest.fixture(scope="module")
def script():
    return load_script()


def obj(identifier, model, matrix=None, position=(100.0, 200.0, 300.0), scale=(1.0, 1.0, 1.0)):
    return {
        "id": identifier,
        "type": model,
        "position": list(position),
        "orientation_ue5": list(matrix if matrix is not None else IDENTITY),
        "scale": list(scale),
    }


def write_shards(folder, shards):
    """shards: list of (row, col, [objects]). Returns the folder."""
    entries = []
    for row, col, objects in shards:
        name = "shard_%02d_%02d.json" % (row, col)
        (folder / name).write_text(
            json.dumps({"schema_version": 2, "shard": {"row": row, "col": col, "size_m": 480}, "objects": objects}),
            encoding="utf-8",
        )
        entries.append({
            "file": name, "row": row, "col": col, "object_count": len(objects),
            "bounds_ue_cm": {"x_min": 0, "x_max": 100, "y_min": 200, "y_max": 400},
        })
    index = {
        "schema_version": 2, "shard_count": len(entries), "shards": entries,
        "objects_out": sum(e["object_count"] for e in entries),
    }
    (folder / "shards_index.json").write_text(json.dumps(index), encoding="utf-8")
    return folder


# ----------------------------------------------------------------- asset paths
@pytest.mark.parametrize("model, expected", [
    ("dz\\structures\\residential\\sheds\\shed_m1.p3d", "/Game/Meshes/dz/structures/residential/sheds/shed_m1"),
    ("DZ\\Plants\\Tree\\T_PiceaAbies_3f.p3d", "/Game/Meshes/dz/plants/tree/t_piceaabies_3f"),
    ("dz/rocks/rock_1.p3d", "/Game/Meshes/dz/rocks/rock_1"),
    ("\\dz\\water\\a-b_c.p3d", "/Game/Meshes/dz/water/a-b_c"),
    ("dz\\structures\\roads\\parts\\asf1_1 1000.p3d", "/Game/Meshes/dz/structures/roads/parts/asf1_1_1000"),
])
def test_mesh_asset_path(script, model, expected):
    assert script["mesh_asset_path"](model) == expected


def test_mesh_asset_path_uses_the_given_root(script):
    assert script["mesh_asset_path"]("dz\\a\\b.p3d", "/Game/Other/") == "/Game/Other/dz/a/b"


@pytest.mark.parametrize("model", ["dz\\a\\c!.p3d", "dz\\\\c.p3d", "", "dz\\a.b\\c.p3d",
                                   "dz\\caf\u00e9\\m.p3d", "dz\\a\u00b2\\m.p3d"])
def test_mesh_asset_path_rejects_names_unreal_cannot_hold(script, model):
    assert script["mesh_asset_path"](model) is None


def test_mesh_asset_path_is_the_same_for_every_casing(script):
    assert script["mesh_asset_path"]("DZ\\Plants\\X.p3d") == script["mesh_asset_path"]("dz\\plants\\x.P3D")


# ------------------------------------------------------------------- rotations
def test_axes_are_the_rows(script):
    matrix = [0, 1, 0, -1, 0, 0, 0, 0, 1]
    assert script["axes_of"](obj(1, "m", matrix)) == ([0, 1, 0], [-1, 0, 0], [0, 0, 1])


def test_identity_and_quarter_turn_are_proper(script):
    check = script["is_proper_rotation"]
    assert check(script["axes_of"](obj(1, "m")))
    assert check(script["axes_of"](obj(1, "m", [0, 1, 0, -1, 0, 0, 0, 0, 1])))


def test_mirror_is_improper(script):
    assert not script["is_proper_rotation"](script["axes_of"](obj(1, "m", [-1, 0, 0, 0, 1, 0, 0, 0, 1])))


def test_scaled_or_skewed_axes_are_improper(script):
    check = script["is_proper_rotation"]
    assert not check(script["axes_of"](obj(1, "m", [2, 0, 0, 0, 1, 0, 0, 0, 1])))
    s = math.sqrt(0.5)
    assert not check(script["axes_of"](obj(1, "m", [1, 0, 0, s, s, 0, 0, 0, 1])))


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_values_are_improper(script, bad):
    assert not script["is_proper_rotation"](script["axes_of"](obj(1, "m", [bad, 0, 0, 0, 1, 0, 0, 0, 1])))


# ------------------------------------------------------------ grouping, centres
def test_group_by_model_folds_case_and_keeps_order(script):
    groups = script["group_by_model"]([obj(1, "DZ\\A.p3d"), obj(2, "dz\\b.p3d"), obj(3, "dz\\a.P3D"), obj(4, "dz\\a.p3d")])
    assert list(groups) == ["dz\\a.p3d", "dz\\b.p3d"]
    assert [o["id"] for o in groups["dz\\a.p3d"]] == [1, 3, 4]
    assert [o["id"] for o in groups["dz\\b.p3d"]] == [2]


def test_shard_center_and_label(script):
    assert script["shard_center"]({"bounds_ue_cm": {"x_min": 0, "x_max": 100, "y_min": 200, "y_max": 400}}) == (50.0, 300.0)
    assert script["shard_label"](5, 13) == "Shard_05_13"


# ------------------------------------------------------------ index and shards
def test_a_valid_index_and_shard_load(script, tmp_path):
    write_shards(tmp_path, [(1, 2, [obj(1, "dz\\a.p3d"), obj(2, "dz\\a.p3d")]), (1, 3, [obj(3, "dz\\b.p3d")])])
    index = script["load_index"](tmp_path)
    entries = script["select_entries"](index, [])
    assert [(e["row"], e["col"]) for e in entries] == [(1, 2), (1, 3)]
    assert len(script["load_shard"](tmp_path, entries[0])["objects"]) == 2


def test_only_selects_and_unknown_shard_fails(script, tmp_path):
    write_shards(tmp_path, [(1, 2, [obj(1, "m")]), (1, 3, [obj(2, "m")])])
    index = script["load_index"](tmp_path)
    assert [e["col"] for e in script["select_entries"](index, ["01_03"])] == [3]
    with pytest.raises(SystemExit, match="no such shard: 09_09"):
        script["select_entries"](index, ["09_09"])


def test_index_checks(script, tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "m")])])
    path = tmp_path / "shards_index.json"
    good = json.loads(path.read_text(encoding="utf-8"))

    for change, message in [
        ({"schema_version": 1}, "unsupported shards_index schema_version"),
        ({"shard_count": 2}, "shard_count"),
        ({"objects_out": 5}, "do not add up"),
    ]:
        path.write_text(json.dumps({**good, **change}), encoding="utf-8")
        with pytest.raises(SystemExit, match=message):
            script["load_index"](tmp_path)


def test_missing_index_is_a_clean_error(script, tmp_path):
    with pytest.raises(SystemExit, match="cannot read shards_index.json"):
        script["load_index"](tmp_path)


def test_shard_checks(script, tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "m")])])
    entry = script["load_index"](tmp_path)["shards"][0]
    path = tmp_path / entry["file"]
    good = json.loads(path.read_text(encoding="utf-8"))

    for change, message in [
        ({"schema_version": 1}, "unsupported schema_version"),
        ({"shard": {"row": 4, "col": 0, "size_m": 480}}, "row/col differ"),
        ({"objects": []}, "index says 1"),
    ]:
        path.write_text(json.dumps({**good, **change}), encoding="utf-8")
        with pytest.raises(SystemExit, match=message):
            script["load_shard"](tmp_path, entry)


# ------------------------------------------------------------------- arguments
def test_parse_args_defaults_and_flags(script):
    options = script["parse_args"](["shards", "--only", "01_02", "--only", "03_04", "--new-map", "--replace",
                                    "--dry-run", "--mesh-root", "/Game/X", "--save-level", "/Game/Maps/T"])
    assert options["shard_dir"] == "shards"
    assert options["only"] == ["01_02", "03_04"]
    assert options["new_map"] and options["replace"] and options["dry_run"]
    assert options["mesh_root"] == "/Game/X" and options["save_level"] == "/Game/Maps/T"
    assert script["parse_args"](["shards"])["mesh_root"] == "/Game/Meshes"


@pytest.mark.parametrize("argv, message", [
    ([], "usage"),
    (["a", "b"], "unexpected argument b"),
    (["a", "--nope"], "unknown option --nope"),
    (["a", "--only"], "needs a value"),
    (["a", "--only", "1-2"], "needs RR_CC"),
    (["a", "--only", "x_y"], "needs RR_CC"),
    (["a", "--only", "1_2"], "needs RR_CC"),
    (["a", "--only", "\u00b2\u00b2_01"], "needs RR_CC"),
])
def test_parse_args_errors(script, argv, message):
    with pytest.raises(SystemExit, match=message):
        script["parse_args"](argv)


# ------------------------------------------------------- dry run, stand-in engine
class FakeStaticMesh:
    pass


def fake_unreal(existing_assets=()):
    logs = []
    return SimpleNamespace(
        StaticMesh=FakeStaticMesh,
        EditorAssetLibrary=SimpleNamespace(
            does_asset_exist=lambda path: path in existing_assets,
            load_asset=lambda path: FakeStaticMesh() if path in existing_assets or path.startswith("/Engine/") else None
        ),
        log=logs.append,
        logs=logs,
    )


def run_main(fake, argv):
    namespace = load_script(fake)
    namespace["main"](argv)
    return fake.logs


def test_dry_run_reports_models_with_and_without_assets(tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "dz\\a\\x.p3d"), obj(2, "dz\\a\\x.p3d"), obj(3, "dz\\a\\y.p3d")])])
    logs = run_main(fake_unreal({"/Game/Meshes/dz/a/x"}), [str(tmp_path), "--dry-run"])
    text = "\n".join(logs)
    assert "1 shards, 3 objects, 2 distinct models (dry run)" in text
    assert "1 models have an asset, 1 use the placeholder, 0 records cannot be placed" in text
    assert logs[-1].endswith("RESULT PASS (dry run)")


def test_dry_run_fails_on_an_improper_rotation(tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "dz\\a.p3d"), obj(2, "dz\\a.p3d", [-1, 0, 0, 0, 1, 0, 0, 0, 1])])])
    fake = fake_unreal()
    with pytest.raises(SystemExit, match="1 records cannot be placed"):
        run_main(fake, [str(tmp_path), "--dry-run"])
    assert fake.logs[-1].endswith("RESULT FAIL (dry run)")


def test_a_missing_placeholder_is_an_error(tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "dz\\a.p3d")])])
    fake = fake_unreal()
    fake.EditorAssetLibrary.load_asset = lambda path: None
    fake.EditorAssetLibrary.does_asset_exist = lambda path: False
    with pytest.raises(SystemExit, match="placeholder mesh"):
        run_main(fake, [str(tmp_path), "--dry-run"])


def test_without_the_engine_the_script_refuses_to_run(tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "dz\\a.p3d")])])
    namespace = load_script(None)
    with pytest.raises(SystemExit, match="needs the Unreal editor"):
        namespace["main"]([str(tmp_path), "--dry-run"])


# ------------------------------------------------- record checks, asset groups
@pytest.mark.parametrize("change, message", [
    ({"position": [1.0, 2.0]}, "position must hold 3 numbers"),
    ({"scale": [1.0, 1.0, 1.0, 1.0]}, "scale must hold 3 numbers"),
    ({"orientation_ue5": [1, 0, 0]}, "orientation_ue5 must hold 9 numbers"),
    ({"position": [1.0, math.nan, 0.0]}, "not a finite number"),
    ({"scale": [1.0, math.inf, 1.0]}, "not a finite number"),
    ({"scale": ["1", 1.0, 1.0]}, "not a finite number"),
    ({"orientation_ue5": [2, 0, 0, 0, 1, 0, 0, 0, 1]}, "not a proper rotation"),
])
def test_record_problem(script, change, message):
    record = {**obj(1, "dz\\a.p3d"), **change}
    assert message in script["record_problem"](record)


def test_a_good_record_has_no_problem(script):
    assert script["record_problem"](obj(1, "dz\\a.p3d")) is None


def test_record_problem_survives_missing_fields(script):
    assert script["record_problem"]({"id": 1}) == "position must hold 3 numbers"


def test_spellings_of_one_model_share_one_asset_group(script):
    objects = [obj(1, "DZ\\A\\B.p3d"), obj(2, "dz/a/b"), obj(3, "dz\\a\\c.p3d"), obj(4, "dz\\bad!name.p3d")]
    groups = script["asset_groups"](objects, "/Game/Meshes")
    assert [(path, len(members)) for path, _, members in groups] == [
        ("/Game/Meshes/dz/a/b", 2), ("/Game/Meshes/dz/a/c", 1), (None, 1)]
    assert sorted(groups[0][1]) == ["dz/a/b", "dz\\a\\b.p3d"]


def test_models_without_a_valid_path_stay_separate(script):
    groups = script["asset_groups"]([obj(1, "dz\\x!y.p3d"), obj(2, "dz\\z!w.p3d")], "/Game/Meshes")
    assert [path for path, _, _ in groups] == [None, None]


# A mirror (here Y, scale -1) is stored in one instance matrix. The engine hands it
# back as a negative scale on X with flipped X and Y axes. Both describe the same
# basis, so both must pass, and the scaled axes are what the check compares.
def test_basis_problems_accept_a_mirror_the_engine_reports_differently(script):
    record = obj(1, "m", scale=(1.0, -1.0, 1.0))
    as_recorded = (((1, 0, 0), (0, 1, 0), (0, 0, 1)), (1.0, -1.0, 1.0))
    as_flipped = (((-1, 0, 0), (0, -1, 0), (0, 0, 1)), (-1.0, 1.0, 1.0))
    assert script["basis_problems"](*as_recorded, record) == []
    assert script["basis_problems"](*as_flipped, record) == []


def test_basis_problems_catch_a_mirror_that_was_lost(script):
    record = obj(1, "m", scale=(1.0, -1.0, 1.0))
    assert len(script["basis_problems"](((1, 0, 0), (0, 1, 0), (0, 0, 1)), (1.0, 1.0, 1.0), record)) == 1


def test_basis_problems_catch_a_wrong_axis_and_a_wrong_scale(script):
    record = obj(1, "m", scale=(2.0, 1.0, 1.0))
    assert script["basis_problems"](((1, 0, 0), (0, 1, 0), (0, 0, 1)), (2.0, 1.0, 1.0), record) == []
    assert len(script["basis_problems"](((0, 1, 0), (1, 0, 0), (0, 0, 1)), (2.0, 1.0, 1.0), record)) == 2
    assert len(script["basis_problems"](((1, 0, 0), (0, 1, 0), (0, 0, 1)), (1.0, 1.0, 1.0), record)) == 1


def test_duplicate_shard_cells_in_the_index_are_refused(script, tmp_path):
    write_shards(tmp_path, [(1, 2, [obj(1, "m")]), (1, 3, [obj(2, "m")])])
    path = tmp_path / "shards_index.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    index["shards"][1]["col"] = 2
    path.write_text(json.dumps(index), encoding="utf-8")
    with pytest.raises(SystemExit, match="twice"):
        script["load_index"](tmp_path)


def test_a_space_becomes_an_underscore_and_is_not_a_collision_by_itself(script):
    assert script["asset_collisions"](["dz\\a\\b 1.p3d", "dz\\a\\b 2.p3d", "DZ/A/B 1"]) == {}


def test_two_different_models_on_one_asset_path_are_reported(script):
    found = script["asset_collisions"](["dz\\a\\b 1.p3d", "dz\\a\\b_1.p3d"])
    assert found == {"/Game/Meshes/dz/a/b_1": ["dz/a/b 1", "dz/a/b_1"]}


def test_main_refuses_colliding_models(tmp_path):
    write_shards(tmp_path, [(0, 0, [obj(1, "dz\\a\\b 1.p3d"), obj(2, "dz\\a\\b_1.p3d")])])
    with pytest.raises(SystemExit, match="share an asset path"):
        run_main(fake_unreal(), [str(tmp_path), "--dry-run"])
