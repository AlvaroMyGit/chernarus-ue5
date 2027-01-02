import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import jsonschema
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
CONVERT_DIR = TOOLS_DIR / "02_blender_convert"
sys.path.insert(0, str(CONVERT_DIR))

import blender_cli
import convert_blender
from model_list import run_list
from paths import fbx_path_map, fbx_relative_path
from resolve import UnpackedResolver


BS = chr(92)


def model_path(*parts: str) -> str:
    return BS.join(parts)


SHED_MODEL = model_path(
    "dz", "structures", "residential", "sheds", "shed_m1.p3d"
)


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def placement(object_id: str, model: str) -> dict:
    return {
        "id": object_id,
        "type": model,
        "position": [0.0, 0.0, 0.0],
        "orientation_ue5": [1, 0, 0, 0, 1, 0, 0, 0, 1],
        "scale": [1, 1, 1],
    }


def make_shards(tmp_path: Path, shard_objects: list[list[dict]]) -> Path:
    shard_dir = tmp_path / "shards"
    shard_dir.mkdir()
    entries = []
    for index, objects in enumerate(shard_objects):
        filename = f"shard_{index:02d}_00.json"
        write_json(
            shard_dir / filename,
            {
                "schema_version": 2,
                "tile": "synthetic",
                "shard": {"row": index, "col": 0, "size_m": 480.0},
                "objects": objects,
            },
        )
        entries.append(
            {
                "file": filename,
                "row": index,
                "col": 0,
                "object_count": len(objects),
                "bounds_ue_cm": {"x_min": 0, "x_max": 0, "y_min": 0, "y_max": 0},
            }
        )
    write_json(
        shard_dir / "shards_index.json",
        {
            "schema_version": 2,
            "tile": "synthetic",
            "objects_in": sum(len(objects) for objects in shard_objects),
            "objects_out": sum(len(objects) for objects in shard_objects),
            "shard_count": len(entries),
            "shards": entries,
            "out_of_world": [],
            "out_of_world_objects": 0,
        },
    )
    return shard_dir


def make_archive(root: Path, name: str, prefix: str, files: dict[str, bytes]) -> Path:
    archive_dir = root / name
    archive_folder = archive_dir / name
    archive_folder.mkdir(parents=True)
    (archive_dir / f"{name}.txt").write_text(
        f"prefix={prefix}\nproduct=synthetic\nversion=1\n", encoding="utf-8"
    )
    for relative, contents in files.items():
        path = archive_folder.joinpath(*relative.replace(BS, "/").split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    return archive_folder


def write_models_list(path: Path, models: list[str]) -> None:
    write_json(
        path,
        {
            "schema_version": 1,
            "object_count": len(models),
            "model_count": len(models),
            "models": [{"model": model, "object_count": 1} for model in models],
        },
    )


def fake_command(script: Path) -> str:
    parts = [sys.executable, str(script)]
    return shlex.join(parts) if os.name != "nt" else subprocess.list2cmdline(parts)


def make_conversion(tmp_path: Path, monkeypatch, models: list[str]) -> dict:
    unpacked = tmp_path / "unpacked"
    prefix = model_path("DZ", "test") + BS
    files = {}
    sources = {}
    for model in models:
        normalized = model.replace(BS, "/").lower()
        relative = normalized.removeprefix("dz/test/")
        files[relative] = model.encode("utf-8")
        sources[model] = unpacked / "archive" / "archive" / relative
    make_archive(unpacked, "archive", prefix, files)
    models_path = tmp_path / "models_list.json"
    write_models_list(models_path, models)
    addon_scripts = tmp_path / "addon_scripts"
    addon_scripts.mkdir()
    log = tmp_path / "blender.log"
    monkeypatch.setenv("FAKE_BLENDER_LOG", str(log))
    script = tmp_path / "fake_blender.py"
    script.write_text(
        textwrap.dedent(
            """
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[sys.argv.index("--") + 1:]
            def option(name):
                return args[args.index(name) + 1]

            log = Path(os.environ["FAKE_BLENDER_LOG"])
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as handle:
                handle.write("run" + chr(10))
            if os.environ.get("FAKE_BLENDER_FAIL_FIRST") == "1" and len(log.read_text().splitlines()) == 1:
                raise SystemExit(7)

            chunk = Path(option("--chunk"))
            results = Path(option("--results"))
            out_dir = Path(option("--out-dir"))
            payload = json.loads(chunk.read_text(encoding="utf-8"))
            rows = []
            for job in payload["jobs"]:
                fbx = out_dir.joinpath(*job["fbx"].split("/"))
                fbx.parent.mkdir(parents=True, exist_ok=True)
                fbx.write_bytes(b"synthetic fbx")
                rows.append({
                    "model": job["model"],
                    "status": "ok",
                    "fbx": job["fbx"],
                    "message": None,
                    "lod": "Resolution 0",
                    "objects_exported": 1,
                    "proxies_skipped": 1,
                    "proxy_names": ["proxy:synthetic"],
                    "bounding_center_dayz": [0.0, 1.0, 0.0],
                    "vertex_count": 1,
                    "triangle_count": 1,
                    "bounds_ue_cm": {"min": [0, 0, 0], "max": [1, 2, 3]},
                    "material_slots": ["synthetic_material"],
                    "source_size": job["source_size"],
                    "source_sha256": job["source_sha256"],
                    "tool_version": job["tool_version"],
                })
            results.write_text(json.dumps({
                "schema_version": 1,
                "blender_version": "synthetic-blender",
                "addon_version": "synthetic-addon",
                "results": rows,
            }), encoding="utf-8")
            """
        ),
        encoding="utf-8",
    )
    return {
        "tmp_path": tmp_path,
        "models": models_path,
        "unpacked": unpacked,
        "out": tmp_path / "converted",
        "addon": addon_scripts,
        "command": fake_command(script),
        "log": log,
        "sources": sources,
    }


def run_conversion(setup: dict, **kwargs):
    return blender_cli.run_convert(
        models_path=setup["models"],
        unpacked_root=setup["unpacked"],
        out_dir=setup["out"],
        blender_cmd=setup["command"],
        addon_scripts=setup["addon"],
        **kwargs,
    )


def test_fbx_naming_case_folding_and_collision():
    assert fbx_relative_path(SHED_MODEL) == (
        "fbx/dz/structures/residential/sheds/shed_m1.fbx"
    )
    assert fbx_relative_path(model_path("DZ", "Test", "MiXeD.P3D")) == "fbx/dz/test/mixed.fbx"
    with pytest.raises(ValueError, match="collision"):
        fbx_path_map([model_path("DZ", "Foo.p3d"), "dz/foo.p3d"])


def test_path_validation_rejects_traversal_and_drive_components():
    with pytest.raises(ValueError):
        fbx_relative_path(model_path("..", "outside.p3d"))
    with pytest.raises(ValueError):
        fbx_relative_path(model_path("dz", "C:", "outside.p3d"))


def test_axis_chain_matches_contract_for_nonsymmetric_vertices():
    matrix = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
    for vertex in ([1.0, 2.0, 3.0], [-4.0, 0.5, 6.0], [7.0, -2.0, 0.25]):
        addon_blender = convert_blender.addon_to_dayz(vertex)
        baked = convert_blender.bake_vertex(addon_blender)
        actual = [100.0 * value for value in convert_blender.fbx_to_ue_metres(baked)]
        expected = [
            100.0 * sum(matrix[row][column] * vertex[column] for column in range(3))
            for row in range(3)
        ]
        assert actual == pytest.approx(expected)


def test_axis_chain_subtracts_the_bounding_centre_first():
    """100 * M * (v_dayz - c), the rule in docs/contracts/mesh_axes.md."""
    matrix = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
    centre = (-0.194, 1.174, -0.348)
    for vertex in ([1.0, 2.0, 3.0], [-4.0, 0.5, 6.0], [7.0, -2.0, 0.25]):
        addon_blender = convert_blender.addon_to_dayz(vertex)
        centred = convert_blender.remove_bounding_centre(addon_blender, centre)
        baked = convert_blender.bake_vertex(centred)
        actual = [100.0 * value for value in convert_blender.fbx_to_ue_metres(baked)]
        shifted = [vertex[axis] - centre[axis] for axis in range(3)]
        expected = [
            100.0 * sum(matrix[row][column] * shifted[column] for column in range(3))
            for row in range(3)
        ]
        assert actual == pytest.approx(expected)


def test_a_zero_centre_changes_nothing():
    vertex = (1.0, 2.0, 3.0)
    assert convert_blender.remove_bounding_centre(vertex, (0.0, 0.0, 0.0)) == vertex


def test_ok_entry_without_a_bounding_centre_is_refused():
    entry = {
        "model": model_path("dz", "a.p3d"), "status": "ok", "fbx": "fbx/dz/a.fbx", "message": None,
        "lod": "Resolution 0", "objects_exported": 1, "proxies_skipped": 0, "proxy_names": [],
        "bounding_center_dayz": None, "vertex_count": 1, "triangle_count": 1,
        "bounds_ue_cm": {"min": [0, 0, 0], "max": [1, 1, 1]}, "material_slots": [],
        "source_size": 1, "source_sha256": "0" * 64, "tool_version": "1.1.1",
    }
    with pytest.raises(Exception, match="bounding centre"):
        blender_cli.ModelManifestEntry(**entry)
    entry["bounding_center_dayz"] = [0.0, 0.0, 0.0]
    assert blender_cli.ModelManifestEntry(**entry).status == "ok"
    with pytest.raises(Exception, match="at least one vertex"):
        blender_cli.ModelManifestEntry(**{**entry, "vertex_count": 0, "bounds_ue_cm": None})


def test_list_counts_sorting_idempotence_and_schema(tmp_path):
    shard_dir = make_shards(
        tmp_path,
        [
            [placement("1", model_path("dz", "z.p3d")), placement("2", model_path("dz", "a.p3d"))],
            [placement("3", model_path("dz", "z.p3d"))],
        ],
    )
    output = tmp_path / "models_list.json"
    dry = run_list(shard_dir, output, dry_run=True)
    assert dry["models"] == 2 and dry["objects"] == 3
    assert not output.exists()
    first = run_list(shard_dir, output)
    assert first["models"] == 2 and first["objects"] == 3
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert [row["model"] for row in payload["models"]] == [
        model_path("dz", "a.p3d"),
        model_path("dz", "z.p3d"),
    ]
    assert [row["object_count"] for row in payload["models"]] == [1, 2]
    first_bytes = output.read_bytes()
    run_list(shard_dir, output)
    assert output.read_bytes() == first_bytes
    schema = json.loads((TOOLS_DIR / "schemas" / "models_list.schema.json").read_text())
    jsonschema.validate(payload, schema)


def test_list_refuses_bad_schema_missing_shard_and_count_mismatch(tmp_path):
    shard_dir = make_shards(tmp_path, [[placement("1", model_path("dz", "a.p3d"))]])
    index_path = shard_dir / "shards_index.json"
    original_index = json.loads(index_path.read_text(encoding="utf-8"))
    bad_index = dict(original_index)
    bad_index["schema_version"] = 3
    write_json(index_path, bad_index)
    with pytest.raises(ValueError, match="invalid shard index"):
        run_list(shard_dir, tmp_path / "out.json")

    write_json(index_path, original_index)
    shard_path = shard_dir / original_index["shards"][0]["file"]
    original_shard = json.loads(shard_path.read_text(encoding="utf-8"))
    bad_shard = dict(original_shard)
    bad_shard["schema_version"] = 3
    write_json(shard_path, bad_shard)
    with pytest.raises(ValueError, match="invalid placement shard"):
        run_list(shard_dir, tmp_path / "out.json")

    shard_path.unlink()
    with pytest.raises(ValueError, match="does not exist"):
        run_list(shard_dir, tmp_path / "out.json")

    write_json(shard_path, original_shard)
    original_shard["objects"] = []
    write_json(shard_path, original_shard)
    with pytest.raises(ValueError, match="object count differs"):
        run_list(shard_dir, tmp_path / "out.json")


def test_list_cli_error_is_one_line_without_traceback(tmp_path, capsys):
    shard_dir = make_shards(tmp_path, [[placement("1", model_path("dz", "a.p3d"))]])
    index_path = shard_dir / "shards_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["schema_version"] = 99
    write_json(index_path, index)
    exit_code = blender_cli.main(
        ["list", "--shard-dir", str(shard_dir), "--output", str(tmp_path / "out.json")]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not (tmp_path / "out.json").exists()


def test_resolver_mixed_case_separators_longest_prefix_and_missing(tmp_path):
    root = tmp_path / "unpacked"
    make_archive(
        root,
        "short",
        model_path("DZ", "structures") + BS,
        {
            "residential/sheds/shed_m1.p3d": b"short",
            "other/thing.p3d": b"other",
        },
    )
    make_archive(
        root,
        "long",
        "dz/structures/residential/",
        {"sheds/shed_m1.p3d": b"long"},
    )
    resolver = UnpackedResolver(root)
    resolved = resolver.resolve(model_path("DZ", "STRUCTURES", "RESIDENTIAL", "SHEDS", "SHED_M1.P3D"))
    assert resolved is not None
    assert resolved.source.read_bytes() == b"long"
    assert not Path(resolved.relative_path).is_absolute()
    assert resolver.resolve(model_path("dz", "structures", "other", "thing.p3d")).source.read_bytes() == b"other"
    assert resolver.resolve(model_path("dz", "unknown", "missing.p3d")) is None


def test_cache_hit_source_change_tool_version_and_force(tmp_path, monkeypatch):
    model = model_path("dz", "test", "a.p3d")
    setup = make_conversion(tmp_path, monkeypatch, [model])
    first = run_conversion(setup)
    assert first["to_convert"] == 1
    second = run_conversion(setup)
    assert second["cached"] == 1 and second["to_convert"] == 0
    assert len(setup["log"].read_text().splitlines()) == 1

    setup["sources"][model].write_bytes(b"changed source")
    changed = run_conversion(setup)
    assert changed["to_convert"] == 1
    assert len(setup["log"].read_text().splitlines()) == 2

    monkeypatch.setattr(blender_cli, "TOOL_VERSION", "2.0.0")
    changed_tool = run_conversion(setup)
    assert changed_tool["to_convert"] == 1
    assert len(setup["log"].read_text().splitlines()) == 3
    assert run_conversion(setup)["cached"] == 1
    forced = run_conversion(setup, force=True)
    assert forced["to_convert"] == 1
    assert len(setup["log"].read_text().splitlines()) == 4


def test_dry_run_prints_real_blender_command_and_writes_nothing(tmp_path, monkeypatch, capsys):
    setup = make_conversion(tmp_path, monkeypatch, [model_path("dz", "test", "a.p3d")])
    exit_code = blender_cli.main(
        [
            "convert",
            "--models",
            str(setup["models"]),
            "--unpacked-root",
            str(setup["unpacked"]),
            "--out-dir",
            str(setup["out"]),
            "--blender-cmd",
            setup["command"],
            "--addon-scripts",
            str(setup["addon"]),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    report = json.loads(captured.out)
    assert report["to_convert"] == 1
    assert report["blender_command"][0] == sys.executable
    assert "--background" in report["blender_command"]
    assert "--factory-startup" in report["blender_command"]
    assert "--python" in report["blender_command"]
    assert not setup["out"].exists()
    assert not setup["log"].exists()


def test_output_folder_refusals_and_relative_manifest_paths(tmp_path, monkeypatch):
    setup = make_conversion(tmp_path, monkeypatch, [model_path("dz", "test", "a.p3d")])
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized output"):
        blender_cli.run_convert(
            models_path=setup["models"],
            unpacked_root=setup["unpacked"],
            out_dir=foreign,
            blender_cmd=setup["command"],
            addon_scripts=setup["addon"],
            dry_run=True,
        )
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"
    with pytest.raises(ValueError, match="inside"):
        blender_cli.run_convert(
            models_path=setup["models"],
            unpacked_root=setup["unpacked"],
            out_dir=setup["unpacked"] / "converted",
            blender_cmd=setup["command"],
            addon_scripts=setup["addon"],
            dry_run=True,
        )
    with pytest.raises(ValueError, match="unpacked root"):
        blender_cli.run_convert(
            models_path=setup["models"],
            unpacked_root=setup["unpacked"],
            out_dir=setup["unpacked"],
            blender_cmd=setup["command"],
            addon_scripts=setup["addon"],
            dry_run=True,
        )

    report = run_conversion(setup)
    assert report["exit_code"] == 0
    manifest_text = (setup["out"] / "models_manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert str(setup["tmp_path"]) not in manifest_text
    for entry in manifest["models"]:
        assert entry["fbx"] is not None
        assert not Path(entry["fbx"]).is_absolute()
        assert not entry["fbx"].startswith("/")
    (setup["out"] / "foreign.txt").write_text("foreign", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized file"):
        run_conversion(setup, dry_run=True)


def test_nonzero_chunk_marks_models_failed_and_next_chunk_runs(tmp_path, monkeypatch):
    models = [model_path("dz", "test", "a.p3d"), model_path("dz", "test", "b.p3d")]
    setup = make_conversion(tmp_path, monkeypatch, models)
    monkeypatch.setenv("FAKE_BLENDER_FAIL_FIRST", "1")
    report = run_conversion(setup, chunk_size=1)
    assert report["exit_code"] == 1
    assert len(setup["log"].read_text().splitlines()) == 2
    manifest = json.loads((setup["out"] / "models_manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"] == {"ok": 1, "failed": 1, "missing": 0}
    assert manifest["models"][0]["status"] == "failed"
    assert manifest["models"][0]["message"] == "blender exited with code 7"
    assert manifest["models"][1]["status"] == "ok"
    assert (setup["out"] / "conversion_summary.json").is_file()


def test_chunk_start_error_does_not_stop_next_chunk(tmp_path, monkeypatch):
    models = [model_path("dz", "test", "a.p3d"), model_path("dz", "test", "b.p3d")]
    setup = make_conversion(tmp_path, monkeypatch, models)
    real_run = blender_cli.subprocess.run
    calls = {"count": 0}

    def flaky_run(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("synthetic start failure")
        return real_run(*args, **kwargs)

    monkeypatch.setattr(blender_cli.subprocess, "run", flaky_run)
    report = run_conversion(setup, chunk_size=1)
    assert report["exit_code"] == 1
    assert len(setup["log"].read_text().splitlines()) == 1
    manifest = json.loads((setup["out"] / "models_manifest.json").read_text(encoding="utf-8"))
    assert manifest["models"][0]["status"] == "failed"
    assert manifest["models"][0]["message"] == "could not start Blender: OSError"
    assert manifest["models"][1]["status"] == "ok"


def test_manifest_and_list_validate_against_shipped_schemas(tmp_path, monkeypatch):
    setup = make_conversion(tmp_path, monkeypatch, [model_path("dz", "test", "a.p3d")])
    list_payload = json.loads(setup["models"].read_text(encoding="utf-8"))
    list_schema = json.loads(
        (TOOLS_DIR / "schemas" / "models_list.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(list_payload, list_schema)
    run_conversion(setup)
    manifest = json.loads((setup["out"] / "models_manifest.json").read_text(encoding="utf-8"))
    manifest_schema = json.loads(
        (TOOLS_DIR / "schemas" / "models_manifest.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(manifest, manifest_schema)


def test_blender_script_arguments_come_after_the_double_dash():
    argv = ["blender.exe", "--background", "--python", "x.py", "--", "--chunk", "c.json"]
    assert convert_blender.blender_script_args(argv) == ["--chunk", "c.json"]
    assert convert_blender.blender_script_args(["x.py", "--chunk", "c.json"]) == ["--chunk", "c.json"]
