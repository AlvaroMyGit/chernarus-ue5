"""Checks for the UE editor scripts that do not need Unreal Engine.

The scripts run against a small stand-in for the ``unreal`` module. This proves
their control flow (a failed check must end in an error), not engine behaviour.
"""

import array
import ast
import json
import re
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "ChernarusUE5" / "Content" / "Python"
sys.path.insert(0, str(REPO / "tools" / "03_coord_transform"))

import config

PYTHON_FILES = [
    path
    for folder in ("ChernarusUE5/Content/Python", "docs", "tools")
    for path in sorted((REPO / folder).rglob("*.py"))
    if ".venv" not in path.parts
]


@pytest.mark.parametrize("path", PYTHON_FILES, ids=lambda path: str(path.relative_to(REPO)))
def test_python_file_parses(path):
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_landscape_sizes_match_between_config_and_cpp():
    source = (
        REPO / "ChernarusUE5/Source/ChernarusUE5Editor/Private/ChernarusLandscapeLibrary.cpp"
    ).read_text(encoding="utf-8")
    sizes = re.search(r"ValidLandscapeSizes\[\] = \{([^}]*)\}", source).group(1)
    quads = int(re.search(r"SubsectionSizeQuads = (\d+);", source).group(1))
    assert tuple(int(value) for value in sizes.split(",")) == config.LANDSCAPE_VALID_SIZES
    assert all((size - 1) % quads == 0 for size in config.LANDSCAPE_VALID_SIZES)


def test_import_script_constants_match_config():
    source = (SCRIPTS / "import_landscape.py").read_text(encoding="utf-8")
    assert f'EXPECTED_ENCODING = "{config.HEIGHT_ENCODING_ID}"' in source
    assert f"EXPECTED_Z_SCALE = {config.LANDSCAPE_Z_SCALE}" in source


class Vector:
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x, self.y, self.z = x, y, z


SIZE = 13  # the stand-in accepts any size; small keeps the test fast
SCALE = (750.0, 750.0, config.LANDSCAPE_Z_SCALE)


class FakeUnreal(SimpleNamespace):
    """Just enough of ``unreal`` for both scripts, with switches for failures."""

    def __init__(self, *, dirty=(), imported=True, mismatches=0, shift=0.0, mesh=True, vertices=True):
        super().__init__()
        self.opened_blank_map = False
        landscape = SimpleNamespace(
            get_actor_location=lambda: Vector(),
            get_actor_scale3d=lambda: Vector(*SCALE),
        )

        def new_blank_map(_save_existing):
            self.opened_blank_map = True

        self.log = lambda message: None
        self.Vector = Vector
        self.Vector2D = lambda x, y: SimpleNamespace(x=x, y=y)
        self.EditorLoadingAndSavingUtils = SimpleNamespace(
            get_dirty_map_packages=lambda: [SimpleNamespace(get_name=lambda n=name: n) for name in dirty],
            get_dirty_content_packages=lambda: [],
            new_blank_map=new_blank_map,
        )
        self.ChernarusLandscapeLibrary = SimpleNamespace(
            import_landscape_from_r16=lambda *args: landscape if imported else None,
            verify_landscape_against_r16=lambda *args: (mismatches, mismatches),
            get_landscape_height_at_xy=lambda *args: 0.0,
        )

        # verify_landmark.py only
        self.AssetImportTask = SimpleNamespace
        self.FbxImportUI = lambda: SimpleNamespace(static_mesh_import_data=SimpleNamespace())

        def import_asset_tasks(tasks):
            tasks[0].imported_object_paths = ["/Game/B2/mesh"] if mesh else []

        self.AssetToolsHelpers = SimpleNamespace(
            get_asset_tools=lambda: SimpleNamespace(import_asset_tasks=import_asset_tasks)
        )
        self.load_asset = lambda path: object()
        self.MathLibrary = SimpleNamespace(
            make_rotation_from_axes=lambda *axes: SimpleNamespace(yaw=0.0, pitch=0.0, roll=0.0)
        )
        actor = SimpleNamespace(
            static_mesh_component=SimpleNamespace(set_static_mesh=lambda mesh: None),
            set_actor_scale3d=lambda scale: None,
            get_actor_transform=lambda: SimpleNamespace(
                transform_location=lambda v: Vector(v.x + shift, v.y, v.z)
            ),
        )
        self.StaticMeshActor = object
        self.EditorLevelLibrary = SimpleNamespace(spawn_actor_from_class=lambda *args: actor)
        # DayZ (1, 2, 3) m is UE (300, 100, 200) cm.
        sections = [[Vector(0, 0, 0), Vector(300, 100, 200)]] if vertices else []
        self.ProceduralMeshLibrary = SimpleNamespace(
            get_section_from_static_mesh=lambda mesh, lod, index: (
                sections[index] if index < len(sections) else [],
            )
        )


@pytest.fixture
def landscape_dir(tmp_path):
    (tmp_path / "landscape.r16").write_bytes(array.array("H", [32768] * SIZE * SIZE).tobytes())
    manifest = {
        "schema_version": 1,
        "height_encoding": config.HEIGHT_ENCODING_ID,
        "size": SIZE,
        "location_ue_cm": [0.0, 0.0, 0.0],
        "scale_ue": list(SCALE),
        "center_ue_cm": [0.0, 0.0, 0.0],
        "heightmap_r16": "landscape.r16",
    }
    (tmp_path / "landscape_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


def run_script(monkeypatch, name, fake, args):
    monkeypatch.setitem(sys.modules, "unreal", fake)
    monkeypatch.setattr(sys, "argv", [name, *map(str, args)])
    runpy.run_path(str(SCRIPTS / name), run_name="__main__")


def run_landmark(monkeypatch, landscape_dir, fake):
    identity = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    record = {"id": "obj_1", "type": "test", "position": [0, 0, 0], "scale": [1, 1, 1]}
    files = {
        "verts.json": [[0, 0, 0], [1, 2, 3]],
        "shard.json": {"objects": [{**record, "orientation_ue5": identity}]},
        "raw.json": {"objects": [{**record, "orientation_dayz": identity}]},
    }
    for name, data in files.items():
        (landscape_dir / name).write_text(json.dumps(data), encoding="utf-8")
    args = ["mesh.fbx", *(landscape_dir / name for name in files), "obj_1", landscape_dir]
    run_script(monkeypatch, "verify_landmark.py", fake, args)


def test_import_landscape_passes_on_matching_data(monkeypatch, landscape_dir):
    fake = FakeUnreal()
    run_script(monkeypatch, "import_landscape.py", fake, [landscape_dir])
    assert fake.opened_blank_map


@pytest.mark.parametrize(
    "switches,message",
    [({"mismatches": 1}, "verification failed"), ({"imported": False}, "import failed")],
)
def test_import_landscape_failures_end_in_an_error(monkeypatch, landscape_dir, switches, message):
    with pytest.raises(SystemExit, match=message):
        run_script(monkeypatch, "import_landscape.py", FakeUnreal(**switches), [landscape_dir])


def test_verify_landmark_passes_on_matching_bounds(monkeypatch, landscape_dir):
    run_landmark(monkeypatch, landscape_dir, FakeUnreal())


@pytest.mark.parametrize(
    "switches,message",
    [
        ({"shift": 5.0}, "verification failed"),
        ({"imported": False}, "Landscape import failed"),
        ({"mesh": False}, "FBX import failed"),
        ({"vertices": False}, "no vertices"),
    ],
)
def test_verify_landmark_failures_end_in_an_error(monkeypatch, landscape_dir, switches, message):
    with pytest.raises(SystemExit, match=message):
        run_landmark(monkeypatch, landscape_dir, FakeUnreal(**switches))


def test_unsaved_work_is_never_discarded(monkeypatch, landscape_dir):
    for run in (
        lambda fake: run_script(monkeypatch, "import_landscape.py", fake, [landscape_dir]),
        lambda fake: run_landmark(monkeypatch, landscape_dir, fake),
    ):
        fake = FakeUnreal(dirty=["/Game/Maps/MyLevel"])
        with pytest.raises(SystemExit, match="MyLevel"):
            run(fake)
        assert not fake.opened_blank_map
