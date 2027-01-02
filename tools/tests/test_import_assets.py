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
                       "plan": None, "png_root": None, "limit": None, "dry_run": False, "fbx_root": None}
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
     ["--plan", "p.json"], ["--png-root", "out"], ["--limit", "5"], ["--dry-run"], ["--fbx-root", "fbx"],
     ["--plan", "p.json", "--png-root", "out", "--dry-run", "--masters"],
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
    textures, materials, meshes = script["select_plan"](plan, None)
    assert len(textures) == 3 and len(materials) == 2 and meshes == []
    textures, materials, meshes = script["select_plan"](plan, 1)
    assert [m["key"] for m in materials] == ["k1"]
    assert [t["asset_path"] for t in textures] == ["/Game/Textures/a_bc"]


def test_split_asset_path_and_role_tables(script):
    assert script["split_asset_path"]("/Game/Textures/x/y_bc") == ("/Game/Textures/x", "y_bc")
    assert set(script["ROLE_PARAMETERS"]) == {"base_color", "normal", "orm"}
    for texture_name, const_name, use_name in script["ROLE_PARAMETERS"].values():
        assert texture_name in script["TEXTURE_PARAMETERS"] and const_name in script["VECTOR_PARAMETERS"]
        assert use_name in script["SCALAR_PARAMETERS"]
    assert set(script["COMPRESSION"]) == {"default", "normalmap", "masks"}


# ---- the Unreal-facing functions, against a small fake of the unreal module ---------------

class FakeAsset:
    def __init__(self, path, name=None, properties=None):
        self.path = path
        self.name = name or path.rsplit("/", 1)[-1]
        self.props = dict(properties or {})
        self.scalars, self.vectors, self.textures = {}, {}, {}

    def set_editor_property(self, key, value):
        self.props[key] = value

    def get_editor_property(self, key):
        return self.props.get(key)

    def get_name(self):
        return self.name

    def get_path_name(self):
        return self.path + "." + self.name


class FakeOverrides(FakeAsset):
    def __init__(self):
        super().__init__("overrides", properties={"override_two_sided": False, "two_sided": False})


class FakeWorld:
    """Records what the script does to the project."""

    def __init__(self, existing=()):
        # the Cutout and Blend masters are two sided, the Opaque one is not (as built in step 1)
        self.assets = {path: FakeAsset(path, properties={"two_sided": "Opaque" not in path}) for path in existing}
        self.calls = []
        self.logs = []
        world = self

        class Library:
            @staticmethod
            def does_asset_exist(path):
                return path in world.assets

            @staticmethod
            def delete_asset(path):
                world.calls.append(("delete", path))
                world.assets.pop(path, None)
                return True

            @staticmethod
            def save_asset(path):
                world.calls.append(("save", path))

        class Tools:
            @staticmethod
            def import_asset_tasks(tasks):
                for task in tasks:
                    path = task.props["destination_path"] + "/" + task.props["destination_name"]
                    world.calls.append(("import", path))
                    world.assets[path] = FakeAsset(path)

            @staticmethod
            def create_asset(name, folder, cls, factory):
                path = folder + "/" + name
                world.calls.append(("create", path))
                asset = FakeAsset(path, properties={"base_property_overrides": FakeOverrides()})
                world.assets[path] = asset
                return asset

        class Mel:
            @staticmethod
            def set_material_instance_texture_parameter_value(instance, name, texture):
                instance.textures[name] = texture

            @staticmethod
            def set_material_instance_scalar_parameter_value(instance, name, value):
                instance.scalars[name] = value

            @staticmethod
            def set_material_instance_vector_parameter_value(instance, name, value):
                instance.vectors[name] = value

            @staticmethod
            def get_material_instance_texture_parameter_value(instance, name):
                return instance.textures.get(name)

            @staticmethod
            def get_material_instance_scalar_parameter_value(instance, name):
                return instance.scalars.get(name, 0.0)

            @staticmethod
            def get_material_instance_vector_parameter_value(instance, name):
                return instance.vectors.get(name)

            @staticmethod
            def clear_all_material_instance_parameters(instance):
                world.calls.append(("clear", instance.path))
                instance.scalars.clear()
                instance.vectors.clear()
                instance.textures.clear()

            @staticmethod
            def update_material_instance(instance):
                world.calls.append(("update", instance.path))

        class Task(FakeAsset):
            def __init__(self):
                super().__init__("task")

        self.namespace = dict(
            EditorAssetLibrary=Library,
            AssetToolsHelpers=SimpleNamespace(get_asset_tools=lambda: Tools),
            AssetImportTask=Task,
            MaterialEditingLibrary=Mel,
            MaterialInstanceConstant=object,
            MaterialInstanceConstantFactoryNew=lambda: object(),
            LinearColor=lambda *channels: SimpleNamespace(r=channels[0], g=channels[1], b=channels[2], a=channels[3]),
            TextureCompressionSettings=SimpleNamespace(TC_DEFAULT="default", TC_NORMALMAP="normalmap", TC_MASKS="masks"),
            load_asset=lambda path: world.assets.get(path),
            log=lambda message: world.logs.append(message),
        )

    def verbs(self, *names):
        return [call for call in self.calls if call[0] in names]


@pytest.fixture
def world(script, monkeypatch):
    def make(existing=()):
        fake = FakeWorld(existing)
        for key, value in fake.namespace.items():
            monkeypatch.setattr(script["unreal"], key, value, raising=False)
        return fake

    return make


PLAN_TEXTURES = [
    {"png": "textures/a_bc.png", "asset_path": "/Game/Textures/a_bc", "kind": "bc", "srgb": True, "compression": "default"},
    {"png": "textures/b_n.png", "asset_path": "/Game/Textures/b_n", "kind": "n", "srgb": False, "compression": "normalmap"},
]
MASTER_PATHS = ["/Game/Materials/Masters/" + name for name in ("M_Chernarus_Opaque", "M_Chernarus_Cutout", "M_Chernarus_Blend")]


def plan_materials():
    return [
        {"key": "k1", "asset_path": "/Game/Materials/Instances/MI_a", "master": "M_Chernarus_Opaque", "two_sided": False,
         "base_color": {"texture": "/Game/Textures/a_bc"}, "normal": {"constant": [0.5, 0.5, 1.0, 1.0]}, "orm": {"default": True}},
        {"key": "k2", "asset_path": "/Game/Materials/Instances/MI_b", "master": "M_Chernarus_Opaque", "two_sided": True,
         "base_color": {"texture": "/Game/Textures/b_n"}, "normal": None, "orm": None},
    ]


def write_pngs(root):
    for entry in PLAN_TEXTURES:
        target = root / entry["png"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"png")


def test_import_textures_skips_existing_and_never_deletes(script, world, tmp_path):
    write_pngs(tmp_path)
    fake = world(existing=["/Game/Textures/a_bc"])
    imported, skipped, problems = script["import_textures"](PLAN_TEXTURES, tmp_path, replace=False)
    assert (imported, skipped, problems) == (1, 1, [])
    assert fake.verbs("import") == [("import", "/Game/Textures/b_n")]
    assert not fake.verbs("delete")


def test_import_textures_with_replace_overwrites_in_place(script, world, tmp_path):
    write_pngs(tmp_path)
    fake = world(existing=["/Game/Textures/a_bc", "/Game/Textures/b_n"])
    imported, skipped, problems = script["import_textures"](PLAN_TEXTURES, tmp_path, replace=True)
    assert (imported, skipped, problems) == (2, 0, [])
    assert len(fake.verbs("import")) == 2
    assert not fake.verbs("delete")  # a texture that instances use must not be deleted
    assert fake.assets["/Game/Textures/b_n"].props["srgb"] is False


def test_import_textures_reports_a_missing_png_without_importing_it(script, world, tmp_path):
    fake = world()
    imported, skipped, problems = script["import_textures"](PLAN_TEXTURES, tmp_path, replace=False)
    assert imported == 0 and len(problems) == 2 and "missing PNG" in problems[0]
    assert not fake.verbs("import", "create")


def test_create_instances_skips_existing_without_replace(script, world):
    fake = world(existing=MASTER_PATHS + ["/Game/Materials/Instances/MI_a", "/Game/Textures/a_bc", "/Game/Textures/b_n"])
    created, skipped, problems = script["create_instances"](plan_materials(), "/Game/Materials/Masters", replace=False)
    assert (created, skipped, problems) == (1, 1, [])
    assert fake.verbs("create") == [("create", "/Game/Materials/Instances/MI_b")]
    assert not fake.verbs("delete", "clear")


def test_create_instances_replace_updates_in_place(script, world):
    fake = world(existing=MASTER_PATHS + ["/Game/Materials/Instances/MI_a", "/Game/Textures/a_bc", "/Game/Textures/b_n"])
    fake.assets["/Game/Materials/Instances/MI_a"].set_editor_property("base_property_overrides", FakeOverrides())
    created, skipped, problems = script["create_instances"](plan_materials(), "/Game/Materials/Masters", replace=True)
    assert (created, skipped, problems) == (2, 0, [])
    assert not fake.verbs("delete")  # meshes will reference the instance: it must be kept
    assert ("clear", "/Game/Materials/Instances/MI_a") in fake.calls
    assert fake.verbs("create") == [("create", "/Game/Materials/Instances/MI_b")]


def test_create_instances_sets_roles_and_the_two_sided_override_only_when_needed(script, world):
    fake = world(existing=MASTER_PATHS + ["/Game/Textures/a_bc", "/Game/Textures/b_n"])
    script["create_instances"](plan_materials(), "/Game/Materials/Masters", replace=False)
    first = fake.assets["/Game/Materials/Instances/MI_a"]
    assert first.textures["BaseColorTex"] is fake.assets["/Game/Textures/a_bc"] and first.scalars["UseBaseColorTex"] == 1.0
    assert first.vectors["NormalConst"].b == 1.0 and first.scalars["UseNormalTex"] == 0.0
    assert "ORMTex" not in first.textures and "UseORMTex" not in first.scalars  # default role: master's own
    assert first.props["base_property_overrides"].props["override_two_sided"] is False
    second = fake.assets["/Game/Materials/Instances/MI_b"]  # the Opaque master is one sided, the plan wants two
    assert second.props["base_property_overrides"].props["override_two_sided"] is True
    assert second.props["base_property_overrides"].props["two_sided"] is True


def test_create_instances_refuses_when_a_master_is_missing(script, world):
    world(existing=MASTER_PATHS[:2])
    with pytest.raises(SystemExit, match="masters"):
        script["create_instances"](plan_materials(), "/Game/Materials/Masters", replace=False)


def test_a_texture_that_is_not_imported_is_a_problem_not_a_crash(script, world):
    world(existing=MASTER_PATHS)
    created, _, problems = script["create_instances"](plan_materials()[:1], "/Game/Materials/Masters", replace=False)
    assert created == 1 and any("is not imported" in problem for problem in problems)


def test_dry_run_writes_nothing_and_reports_problems(script, world, tmp_path):
    write_pngs(tmp_path)
    fake = world(existing=MASTER_PATHS + ["/Game/Textures/a_bc", "/Game/Materials/Instances/MI_a"])
    problems = script["dry_run_report"](PLAN_TEXTURES, plan_materials(), tmp_path, "/Game/Materials/Masters", replace=False)
    assert problems == []
    assert not fake.verbs("import", "create", "delete", "save", "clear", "update")
    (tmp_path / "textures" / "a_bc.png").unlink()
    fake = world(existing=MASTER_PATHS[:2])
    problems = script["dry_run_report"](PLAN_TEXTURES, plan_materials(), tmp_path, "/Game/Materials/Masters", replace=False)
    assert any("missing PNG" in problem for problem in problems) and any("does not exist" in problem for problem in problems)
    assert not fake.calls


def built_instance(fake, plan_material, *, parent_path, override=None, parent_two_sided=False):
    parent = FakeAsset(parent_path, properties={"two_sided": parent_two_sided})
    overrides = FakeOverrides()
    if override is not None:
        overrides.props.update(override_two_sided=True, two_sided=override)
    instance = FakeAsset(plan_material["asset_path"], properties={"parent": parent, "base_property_overrides": overrides})
    fake.assets[plan_material["asset_path"]] = instance
    return instance


def test_check_imports_compares_the_effective_two_sided_and_the_master_folder(script, world):
    materials = [dict(plan_materials()[1], base_color=None)]  # the plan wants two sided
    want_parent = "/Game/Materials/Masters/M_Chernarus_Opaque"

    def problems_for(**kwargs):
        fake = world()
        built_instance(fake, materials[0], **kwargs)
        return script["check_imports"]([], materials, "/Game/Materials/Masters")

    assert problems_for(parent_path=want_parent, override=True) == []
    assert problems_for(parent_path=want_parent, override=None)  # no override and a one-sided master: mismatch
    assert problems_for(parent_path=want_parent, override=None, parent_two_sided=True) == []
    assert any("wrong parent" in problem for problem in problems_for(parent_path="/Game/Other/M_Chernarus_Opaque", override=True))


# ---- step 3: meshes ----------------------------------------------------------------------

MESH_SLOTS = ["k1", None, "k2"]


def plan_meshes():
    return [
        {"model": "dz\\a\\house.p3d", "fbx": "fbx/dz/a/house.fbx", "asset_path": "/Game/Meshes/dz/a/house", "slots": MESH_SLOTS},
        {"model": "dz\\a\\rock.p3d", "fbx": "fbx/dz/a/rock.fbx", "asset_path": "/Game/Meshes/dz/a/rock", "slots": ["k2"]},
    ]


KEYS = {"k1": "/Game/Materials/Instances/MI_a", "k2": "/Game/Materials/Instances/MI_b"}


def write_fbx(root, entries=None):
    for entry in entries or plan_meshes():
        target = root / entry["fbx"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fbx")


class FakeMesh(FakeAsset):
    def __init__(self, path, slot_count, names=None):
        if names is None:
            names = [" slot_%d" % index for index in range(slot_count)]
        super().__init__(path, properties={
            "static_materials": [SimpleNamespace(material_slot_name=name) for name in names]})
        self.assigned = {}
        self.extent = SimpleNamespace(x=100.0, y=50.0, z=300.0)

    def set_material(self, index, material):
        self.assigned[index] = material

    def get_material(self, index):
        return self.assigned.get(index)

    def get_bounds(self):
        return SimpleNamespace(box_extent=self.extent)


def mesh_world(world, monkeypatch, script, slot_counts, existing=(), instances=True):
    fake = world(existing=[*(list(KEYS.values()) if instances else []), *existing])
    tools = script["unreal"].AssetToolsHelpers.get_asset_tools()
    original = tools.import_asset_tasks

    def import_meshes(tasks):
        for task in tasks:
            path = task.props["destination_path"] + "/" + task.props["destination_name"]
            fake.calls.append(("import", path))
            count = slot_counts.get(path)
            if isinstance(count, list):  # the slot names of the imported mesh
                fake.assets[path] = FakeMesh(path, len(count), count)
            else:
                fake.assets[path] = FakeMesh(path, count) if path in slot_counts else FakeAsset(path)

    monkeypatch.setattr(tools, "import_asset_tasks", import_meshes)
    monkeypatch.setattr(script["unreal"], "FbxImportUI", lambda: FakeAsset("ui", properties={
        "static_mesh_import_data": FakeAsset("data")}), raising=False)
    return fake, original


COUNTS = {"/Game/Meshes/dz/a/house": 3, "/Game/Meshes/dz/a/rock": 1}


def test_mesh_import_options_skip_materials_and_textures(script, world):
    world()
    script["unreal"].FbxImportUI = lambda: FakeAsset("ui", properties={"static_mesh_import_data": FakeAsset("data")})
    ui = script["mesh_import_options"]()
    assert ui.props["import_mesh"] is True and ui.props["import_as_skeletal"] is False
    assert ui.props["import_materials"] is False and ui.props["import_textures"] is False
    assert ui.props["static_mesh_import_data"].props["combine_meshes"] is True


def test_import_meshes_assigns_slots_by_index_and_keeps_null_slots(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path)
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS)
    imported, skipped, assigned, problems = script["import_meshes"](plan_meshes(), tmp_path, KEYS, replace=False)
    assert (imported, skipped, assigned, problems) == (2, 0, 3, [])
    house = fake.assets["/Game/Meshes/dz/a/house"]
    assert house.assigned == {0: fake.assets[KEYS["k1"]], 2: fake.assets[KEYS["k2"]]}  # slot 1 is null: untouched
    assert ("save", "/Game/Meshes/dz/a/house") in fake.calls


def test_import_meshes_skips_existing_without_replace_and_reimports_with_it(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path)
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS, existing=["/Game/Meshes/dz/a/rock"])
    assert script["import_meshes"](plan_meshes(), tmp_path, KEYS, replace=False)[:2] == (1, 1)
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS, existing=["/Game/Meshes/dz/a/rock"])
    assert script["import_meshes"](plan_meshes(), tmp_path, KEYS, replace=True)[:2] == (2, 0)
    assert not fake.verbs("delete")


def test_import_meshes_reports_missing_fbx_and_a_slot_count_mismatch(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path, plan_meshes()[:1])  # the rock has no FBX
    fake, _ = mesh_world(world, monkeypatch, script, {**COUNTS, "/Game/Meshes/dz/a/house": 2})
    imported, _, assigned, problems = script["import_meshes"](plan_meshes(), tmp_path, KEYS, replace=False)
    assert imported == 1 and assigned == 0  # the house imports but is left unassigned
    assert any("missing FBX" in p for p in problems) and any("2 material slots, the plan 3" in p for p in problems)
    assert fake.assets["/Game/Meshes/dz/a/house"].assigned == {}


def test_import_meshes_reports_a_material_that_is_not_imported(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path, plan_meshes()[1:])
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS)
    problems = script["import_meshes"](plan_meshes()[1:], tmp_path, {"k2": "/Game/Materials/Instances/MI_missing"}, False)[3]
    assert any("is not imported" in p for p in problems)


def test_check_meshes_catches_wrong_material_empty_box_and_slot_count(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path)
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS)
    script["import_meshes"](plan_meshes(), tmp_path, KEYS, replace=False)
    assert script["check_meshes"](plan_meshes(), KEYS) == []
    house = fake.assets["/Game/Meshes/dz/a/house"]
    house.assigned[2] = fake.assets[KEYS["k1"]]
    house.extent = SimpleNamespace(x=0.0, y=0.0, z=0.0)
    problems = script["check_meshes"](plan_meshes(), KEYS)
    assert any("does not read back" in p for p in problems) and any("empty bounding box" in p for p in problems)
    fake.assets["/Game/Meshes/dz/a/rock"].set_editor_property("static_materials", [])
    assert any("the mesh has 0 material slots" in p for p in script["check_meshes"](plan_meshes(), KEYS))


def test_select_plan_with_meshes_takes_only_the_materials_they_use(script):
    plan = plan_dict()
    plan["meshes"] = [{"asset_path": "/Game/Meshes/x", "fbx": "f.fbx", "slots": ["k2", None]},
                      {"asset_path": "/Game/Meshes/y", "fbx": "g.fbx", "slots": ["k1"]}]
    textures, materials, meshes = script["select_plan"](plan, 1, with_meshes=True)
    assert [m["asset_path"] for m in meshes] == ["/Game/Meshes/x"]
    assert [m["key"] for m in materials] == ["k2"] and [t["asset_path"] for t in textures] == ["/Game/Textures/b_n"]
    assert len(script["select_plan"](plan, None, with_meshes=True)[2]) == 2
    assert script["material_paths_of"](plan) == {"k1": "/Game/Materials/Instances/MI_a", "k2": "/Game/Materials/Instances/MI_b"}


def test_dry_run_checks_fbx_files_and_plan_keys(script, world, tmp_path):
    fake = world(existing=MASTER_PATHS)
    write_pngs(tmp_path)
    write_fbx(tmp_path, plan_meshes()[:1])
    problems = script["dry_run_report"](PLAN_TEXTURES, plan_materials(), tmp_path, "/Game/Materials/Masters", False,
                                        plan_meshes(), tmp_path, {"k1": "x"})
    assert any("missing FBX" in p for p in problems) and any("slot material k2 is not in the plan" in p for p in problems)
    assert not fake.verbs("import", "create", "delete", "save")


def test_parse_args_reads_fbx_root_with_a_plan(script):
    options = script["parse_args"](["--plan", "p.json", "--png-root", "out", "--fbx-root", "fbx", "--limit", "3"])
    assert options["fbx_root"] == "fbx" and options["limit"] == 3 and options["masters"] is False


def test_mesh_options_turn_lightmap_uvs_off(script, world):
    world()
    script["unreal"].FbxImportUI = lambda: FakeAsset("ui", properties={"static_mesh_import_data": FakeAsset("data")})
    data = script["mesh_import_options"]().props["static_mesh_import_data"]
    assert data.props["generate_lightmap_u_vs"] is False


def test_import_and_check_meshes_report_a_failed_import_and_an_unassigned_slot(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path, plan_meshes()[1:])
    fake, _ = mesh_world(world, monkeypatch, script, COUNTS)
    monkeypatch.setattr(script["unreal"].AssetToolsHelpers.get_asset_tools(), "import_asset_tasks", lambda tasks: None)
    imported, _, _, problems = script["import_meshes"](plan_meshes()[1:], tmp_path, KEYS, replace=False)
    assert imported == 0 and any("import failed" in p for p in problems)
    assert any("is missing" in p for p in script["check_meshes"](plan_meshes()[1:], KEYS))
    fake.assets["/Game/Meshes/dz/a/rock"] = FakeMesh("/Game/Meshes/dz/a/rock", 1)  # imported, nothing assigned
    assert any("does not read back" in p for p in script["check_meshes"](plan_meshes()[1:], KEYS))


def write_plan_file(tmp_path):
    import json

    plan = plan_dict(meshes=[
        {"model": "m", "fbx": "fbx/dz/a/house.fbx", "asset_path": "/Game/Meshes/dz/a/house", "slots": ["k1", None, "k2"]}])
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    return path


def test_main_with_fbx_root_runs_the_three_steps_and_the_dry_run_writes_nothing(script, world, monkeypatch, tmp_path):
    plan_path = write_plan_file(tmp_path)
    (tmp_path / "textures").mkdir()
    for name in ("a_bc", "b_n", "c_orm"):
        (tmp_path / "textures" / (name + ".png")).write_bytes(b"png")
    write_fbx(tmp_path, [{"fbx": "fbx/dz/a/house.fbx"}])
    args = ["--plan", str(plan_path), "--png-root", str(tmp_path), "--fbx-root", str(tmp_path)]

    fake, _ = mesh_world(world, monkeypatch, script, {"/Game/Meshes/dz/a/house": 3}, existing=MASTER_PATHS, instances=False)
    script["main"](args + ["--dry-run"])
    assert not fake.verbs("import", "create", "delete", "save")

    try:
        script["main"](args)
    except SystemExit:
        raise AssertionError("main failed: " + " | ".join(m for m in fake.logs if "PROBLEM" in m))
    house = fake.assets["/Game/Meshes/dz/a/house"]
    assert set(house.assigned) == {0, 2}
    assert ("import", "/Game/Textures/a_bc") in fake.calls and ("create", "/Game/Materials/Instances/MI_a") in fake.calls


# ---- slots lined up with the manifest (Blender leaves a "no material" slot out of the FBX) ------

NO_MAT = "P3D: no material.036"
RAW = [NO_MAT, "P3D:  :: roof.rvmat", "P3D: wall_co.paa :: wall.rvmat"]


def test_align_slots_cases(script):
    align = script["align_slots"]
    assert align(RAW, [" roof_rvmat", " wall_rvmat"]) == [None, 0, 1]  # the no-material slot was dropped
    assert align(RAW, [" no material_036", " roof_rvmat", " wall_rvmat"]) == [0, 1, 2]  # it is there
    assert align(RAW, [" roof_rvmat"]) is None  # a real slot is missing
    assert align(RAW, [" roof_rvmat", " wall_rvmat", " extra_rvmat"]) is None  # an extra slot
    assert align(RAW[1:], [" no material_036", " roof_rvmat", " wall_rvmat"]) is None  # unexpected no-material slot
    assert align([NO_MAT, NO_MAT, RAW[1]], [" no material_036", " roof_rvmat"]) == [0, None, 1]
    assert align([], []) == []
    middle = ["P3D:  :: a.rvmat", NO_MAT, "P3D:  :: b.rvmat", NO_MAT]
    assert align(middle, [" a_rvmat", " b_rvmat"]) == [0, None, 1, None]  # dropped in the middle and at the end
    assert align(middle, [" a_rvmat", " no material_036", " b_rvmat"]) == [0, 1, 2, None]  # kept in the middle
    assert align(middle, [" a_rvmat", " b_rvmat", " no material_036"]) == [0, None, 1, 2]  # only the last is kept
    assert align(middle, [" no material_036", " a_rvmat", " b_rvmat"]) is None  # a real slot met a no-material one
    assert script["is_no_material"](NO_MAT) and not script["is_no_material"](RAW[1])


def test_assign_slots_skips_a_dropped_no_material_slot(script, world):
    fake = world(existing=list(KEYS.values()))
    mesh = FakeMesh("/Game/Meshes/x", 2, names=[" roof_rvmat", " wall_rvmat"])
    problems = []
    assigned = script["assign_slots"](mesh, [None, "k1", "k2"], KEYS, problems, "/Game/Meshes/x", RAW)
    assert assigned == 2 and problems == []
    assert mesh.assigned == {0: fake.assets[KEYS["k1"]], 1: fake.assets[KEYS["k2"]]}


def test_assign_slots_with_the_no_material_slot_present_and_an_unmatched_slot(script, world):
    fake = world(existing=list(KEYS.values()))
    raw = [NO_MAT, "P3D: gone_co.paa :: gone.rvmat", "P3D: wall_co.paa :: wall.rvmat"]
    mesh = FakeMesh("/Game/Meshes/x", 3, names=[" no material_036", " gone_rvmat", " wall_rvmat"])
    problems = []
    script["assign_slots"](mesh, [None, None, "k2"], KEYS, problems, "/Game/Meshes/x", raw)
    assert problems == [] and mesh.assigned == {2: fake.assets[KEYS["k2"]]}  # the unmatched slot keeps its default


def test_assign_slots_refuses_what_does_not_line_up(script, world):
    world(existing=list(KEYS.values()))
    mesh = FakeMesh("/Game/Meshes/x", 1, names=[" roof_rvmat"])
    problems = []
    assert script["assign_slots"](mesh, [None, "k1", "k2"], KEYS, problems, "/Game/Meshes/x", RAW) == 0
    assert any("do not line up" in p for p in problems) and mesh.assigned == {}
    problems = []
    script["assign_slots"](mesh, ["k1"], KEYS, problems, "/Game/Meshes/x", RAW)  # manifest and plan disagree
    assert any("the manifest has 3 slots, the plan 1" in p for p in problems)


def test_check_meshes_uses_the_alignment(script, world):
    fake = world(existing=list(KEYS.values()))
    mesh = FakeMesh("/Game/Meshes/dz/a/house", 2, names=[" roof_rvmat", " wall_rvmat"])
    fake.assets[mesh.path] = mesh
    entry = {"model": "dz\\a\\house.p3d", "fbx": "f", "asset_path": mesh.path, "slots": [None, "k1", "k2"]}
    raw = {"dz/a/house.p3d": RAW}
    script["assign_slots"](mesh, entry["slots"], KEYS, [], mesh.path, RAW)
    assert script["check_meshes"]([entry], KEYS, raw) == []
    mesh.assigned[1] = fake.assets[KEYS["k1"]]  # the wrong material on the second mesh slot
    assert any("does not read back" in p for p in script["check_meshes"]([entry], KEYS, raw))


def test_load_raw_slots_reads_the_manifest_next_to_the_fbx(script, tmp_path):
    import json

    assert script["load_raw_slots"](tmp_path) == {}
    (tmp_path / "models_manifest.json").write_text(json.dumps(
        {"models": [{"model": "dz\\A\\House.p3d", "material_slots": RAW}]}), encoding="utf-8")
    assert script["load_raw_slots"](tmp_path) == {"dz/a/house.p3d": RAW}


MANIFEST_RAW = {
    "dz/a/house.p3d": ["P3D:  :: a.rvmat", NO_MAT, "P3D:  :: b.rvmat"],
    "dz/a/rock.p3d": ["P3D:  :: b.rvmat"],
}


def write_manifest(root, raw=MANIFEST_RAW):
    import json

    (root / "models_manifest.json").write_text(json.dumps(
        {"models": [{"model": key, "material_slots": slots} for key, slots in raw.items()]}), encoding="utf-8")


def test_import_meshes_uses_the_manifest_slots_of_each_model(script, world, monkeypatch, tmp_path):
    write_fbx(tmp_path)
    counts = {"/Game/Meshes/dz/a/house": [" a_rvmat", " b_rvmat"], "/Game/Meshes/dz/a/rock": [" b_rvmat"]}
    fake, _ = mesh_world(world, monkeypatch, script, counts)
    raw = script["load_raw_slots"](_with_manifest(tmp_path))
    imported, _, assigned, problems = script["import_meshes"](plan_meshes(), tmp_path, KEYS, False, raw)
    assert (imported, assigned, problems) == (2, 3, [])
    house = fake.assets["/Game/Meshes/dz/a/house"]
    assert house.assigned == {0: fake.assets[KEYS["k1"]], 1: fake.assets[KEYS["k2"]]}  # the dropped slot is skipped


def _with_manifest(root):
    write_manifest(root)
    return root


def test_main_aligns_the_slots_with_the_manifest_next_to_the_fbx(script, world, monkeypatch, tmp_path):
    plan_path = write_plan_file(tmp_path)
    (tmp_path / "textures").mkdir()
    for name in ("a_bc", "b_n", "c_orm"):
        (tmp_path / "textures" / (name + ".png")).write_bytes(b"png")
    write_fbx(tmp_path, [{"fbx": "fbx/dz/a/house.fbx"}])
    write_manifest(tmp_path, {"m": MANIFEST_RAW["dz/a/house.p3d"]})  # "m" is the model of write_plan_file
    fake, _ = mesh_world(world, monkeypatch, script, {"/Game/Meshes/dz/a/house": [" a_rvmat", " b_rvmat"]},
                         existing=MASTER_PATHS, instances=False)
    try:
        script["main"](["--plan", str(plan_path), "--png-root", str(tmp_path), "--fbx-root", str(tmp_path)])
    except SystemExit:
        raise AssertionError("main failed: " + " | ".join(m for m in fake.logs if "PROBLEM" in m))
    assert set(fake.assets["/Game/Meshes/dz/a/house"].assigned) == {0, 1}


def test_main_warns_when_the_manifest_is_missing_or_empty(script, world, monkeypatch, tmp_path):
    plan_path = write_plan_file(tmp_path)
    (tmp_path / "textures").mkdir()
    for name in ("a_bc", "b_n", "c_orm"):
        (tmp_path / "textures" / (name + ".png")).write_bytes(b"png")
    write_fbx(tmp_path, [{"fbx": "fbx/dz/a/house.fbx"}])
    write_manifest(tmp_path, {})  # a manifest without models
    fake, _ = mesh_world(world, monkeypatch, script, {"/Game/Meshes/dz/a/house": 3},
                         existing=MASTER_PATHS, instances=False)
    script["main"](["--plan", str(plan_path), "--png-root", str(tmp_path), "--fbx-root", str(tmp_path)])
    assert any("no usable models_manifest.json" in m for m in fake.logs)
    assert set(fake.assets["/Game/Meshes/dz/a/house"].assigned) == {0, 2}  # the count check, as before


def test_select_plan_leaves_out_meshes_without_an_asset_path(script):
    plan = plan_dict()
    plan["meshes"] = [{"model": "dz\\a\\bad.name.p3d", "asset_path": None, "fbx": "f.fbx", "slots": ["k1"]},
                      {"model": "dz\\a\\x.p3d", "asset_path": "/Game/Meshes/x", "fbx": "g.fbx", "slots": ["k2"]}]
    for limit in (None, 1, 5):
        meshes = script["select_plan"](plan, limit, with_meshes=True)[2]
        assert [m["asset_path"] for m in meshes] == ["/Game/Meshes/x"]


def test_main_logs_and_skips_a_mesh_without_an_asset_path_and_still_passes(script, world, monkeypatch, tmp_path):
    import json

    plan = plan_dict(meshes=[
        {"model": "dz\\a\\bad.name.p3d", "fbx": "fbx/dz/a/bad.name.fbx", "asset_path": None, "slots": ["k1"]},
        {"model": "m", "fbx": "fbx/dz/a/house.fbx", "asset_path": "/Game/Meshes/dz/a/house", "slots": ["k1", None, "k2"]}])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    (tmp_path / "textures").mkdir()
    for name in ("a_bc", "b_n", "c_orm"):
        (tmp_path / "textures" / (name + ".png")).write_bytes(b"png")
    write_fbx(tmp_path, [{"fbx": "fbx/dz/a/house.fbx"}])  # no FBX for the unnamed one: it is never looked at
    fake, _ = mesh_world(world, monkeypatch, script, {"/Game/Meshes/dz/a/house": 3}, existing=MASTER_PATHS, instances=False)
    try:
        script["main"](["--plan", str(plan_path), "--png-root", str(tmp_path), "--fbx-root", str(tmp_path)])
    except SystemExit:
        raise AssertionError("main failed: " + " | ".join(m for m in fake.logs if "PROBLEM" in m))
    assert any("skipped dz\\a\\bad.name.p3d: no asset path" in m for m in fake.logs)
    assert any("1 meshes (of" in m for m in fake.logs)
    assert "/Game/Meshes/dz/a/house" in fake.assets
