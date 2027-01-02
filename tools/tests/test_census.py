import json
import sys
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import census
import extract
from transform import config

BS = chr(92)
PLANT = BS.join(["DZ", "Plants", "Tree", "Synthetic_Pine.P3D"])
ROAD = BS.join(["dz", "structures", "roads", "synthetic_road.p3d"])
ROCK = BS.join(["dz", "rocks", "synthetic_boulder.p3d"])
SHED = BS.join(["dz", "structures", "residential", "synthetic_shed.p3d"])
OTHER = BS.join(["dz", "water", "synthetic_water.p3d"])


def make_record(object_id, model_index, x, z, matrix=None):
    if matrix is None:
        matrix = [1, 0, 0, 0, 1, 0, 0, 0, 1, x, 0, z]
    return {"id": object_id, "model": model_index, "m": matrix}


def scaled_matrix(x, z, sx=1, sy=1, sz=1):
    return [sx, 0, 0, 0, sy, 0, 0, 0, sz, x, 0, z]


class ObjectStream:
    """An iterable without a length, to catch accidental list/len usage."""

    def __init__(self, records):
        self.records = records

    def __iter__(self):
        return iter(self.records)


def run_synthetic(tmp_path, monkeypatch, models, records, **kwargs):
    source = tmp_path / "synthetic.wrp"
    if not source.exists():  # a second call must not change the file the cache is keyed on
        source.write_bytes(b"synthetic reader fixture")
    output = tmp_path / "census.json"

    class FakeWrp:
        @classmethod
        def load(cls, path, **load_kwargs):
            assert load_kwargs["want_objects"] is True
            assert load_kwargs["want_roads"] is False
            assert load_kwargs["want_mapinfo"] is False
            return SimpleNamespace(
                models=models,
                objects=ObjectStream(records),
                version=32,
                world_size=15360.0,
            )

    monkeypatch.setattr(census, "load_wrp_class", lambda _reader_path: FakeWrp)
    report = census.run_census(source, output, **kwargs)
    return report, output


def read_report(output):
    return json.loads(output.read_text(encoding="utf-8"))


def test_grouping_and_category_rules_use_normalized_paths():
    assert census.group_for_model(PLANT) == "vegetation"
    assert census.group_for_model(ROCK) == "rocks"
    assert census.group_for_model(ROAD) == "roads"
    assert census.group_for_model(SHED) == "structures"
    assert census.group_for_model(OTHER) == "other"
    assert (
        census.group_for_model("dz/structures_bliss/roads/synthetic_bliss.p3d")
        == "roads"
    )
    assert census.group_for_model("dz/structures/roads.p3d") == "structures"
    assert census.category_for_model("dz/rocks/synthetic_boulder.p3d") == "dz/rocks"
    assert (
        census.category_for_model("dz/structures/roads/synthetic_road.p3d")
        == "dz/structures/roads"
    )
    assert (
        census.category_for_model("dz/structures/residential/synthetic_shed.p3d")
        == "dz/structures/residential"
    )
    assert census.normalize_census_model(PLANT) == "dz/plants/tree/synthetic_pine.p3d"


def test_cell_keys_match_a1_and_custom_size_uses_same_convention():
    for x, z in [(0, 0), (479.9, 479.9), (480, 480), (-1, 15360)]:
        assert census.cell_key(x, z, 480) == config.placement_shard(x, z)
    assert census.cell_key(240, 240, 240) == (1, 1)
    assert census.cell_key(479, 479, 240) == (1, 1)


def test_percentiles_use_linear_interpolation_on_known_counts():
    values = [1, 2, 3, 4]
    assert census.percentile(values, 0.50) == pytest.approx(2.5)
    assert census.percentile(values, 0.95) == pytest.approx(3.85)
    assert census.percentile(values, 0.99) == pytest.approx(3.97)
    assert census.percentile([], 0.50) == 0.0


def test_streaming_summary_groups_cells_and_top_models(tmp_path, monkeypatch):
    records = [
        make_record(1, 0, 10, 20, scaled_matrix(10, 20, 2, 3, 4)),
        make_record(
            2,
            1,
            30,
            40,
            [-2, 0, 0, 0, 3, 0, 0, 0, 4, 30, 0, 40],
        ),
        make_record(
            3,
            0,
            50,
            60,
            [0, 0, 0, 0, 1, 0, 0, 0, 1, 50, 0, 60],
        ),
        make_record(
            4,
            1,
            70,
            80,
            [float("nan"), 0, 0, 0, 1, 0, 0, 0, 1, 70, 0, 80],
        ),
    ]
    _, output = run_synthetic(tmp_path, monkeypatch, [PLANT, ROAD], records)
    report = read_report(output)

    assert report["summary"]["object_count"] == 4
    assert report["summary"]["model_count"] == 2
    assert report["summary"]["degenerate_count"] == 2
    assert report["summary"]["mirrored_count"] == 1
    assert report["summary"]["extent"] == {
        "min_x": 10.0,
        "max_x": 70.0,
        "min_z": 20.0,
        "max_z": 80.0,
    }
    assert report["summary"]["scale"] == {
        "min": [-2.0, 3.0, 4.0],
        "max": [2.0, 3.0, 4.0],
    }
    assert report["groups"]["vegetation"] == {"models": 1, "objects": 2}
    assert report["groups"]["roads"] == {"models": 1, "objects": 2}
    assert report["groups"]["rocks"] == {"models": 0, "objects": 0}
    assert report["cells"]["non_empty_cells"] == 1
    assert report["cells"]["all"]["maximum"] == 4
    assert report["cells"]["vegetation"]["maximum"] == 2
    assert report["cells"]["all"]["busiest"] == [
        {"row": 0, "col": 0, "objects": 4}
    ]
    assert report["models_per_object_top"][0] == {
        "model": "dz/plants/tree/synthetic_pine.p3d",
        "objects": 2,
    }


def test_manifest_statuses_and_tiny_unpacked_resolver(tmp_path, monkeypatch):
    manifest = tmp_path / "models_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "models": [
                    {"model": PLANT, "status": "ok"},
                    {"model": ROAD, "status": "failed"},
                    {"model": ROCK, "status": "missing"},
                ],
            }
        ),
        encoding="utf-8",
    )
    unpacked = tmp_path / "unpacked"
    archive = unpacked / "archive"
    archive.mkdir(parents=True)
    (unpacked / "archive.txt").write_text(
        "prefix=DZ" + BS + "Plants" + BS + "\n", encoding="utf-8"
    )
    source_model = archive / "Tree" / "Synthetic_Pine.P3D"
    source_model.parent.mkdir(parents=True)
    source_model.write_bytes(b"synthetic model")
    records = [
        make_record(1, 0, 10, 10),
        make_record(2, 1, 20, 20),
        make_record(3, 2, 30, 30),
        make_record(4, 3, 40, 40),
    ]
    _, output = run_synthetic(
        tmp_path,
        monkeypatch,
        [PLANT, ROAD, ROCK, SHED],
        records,
        models_manifest=manifest,
        unpacked_root=unpacked,
    )
    report = read_report(output)
    rows = {row["model"]: row for row in report["models"]}
    assert rows["dz/plants/tree/synthetic_pine.p3d"]["status"] == "ok"
    assert rows["dz/plants/tree/synthetic_pine.p3d"]["resolvable"] is True
    assert rows["dz/structures/roads/synthetic_road.p3d"]["status"] == "failed"
    assert rows["dz/structures/roads/synthetic_road.p3d"]["resolvable"] is False
    assert rows["dz/rocks/synthetic_boulder.p3d"]["status"] == "missing"
    assert rows["dz/rocks/synthetic_boulder.p3d"]["resolvable"] is False
    assert rows["dz/structures/residential/synthetic_shed.p3d"]["status"] == "absent"
    assert rows["dz/structures/residential/synthetic_shed.p3d"]["resolvable"] is False
    unresolved = {row["category"]: row for row in report["unresolved_folders"]}
    assert unresolved["dz/structures/roads"] == {
        "category": "dz/structures/roads",
        "models": 1,
        "objects": 1,
    }
    assert unresolved["dz/rocks"]["models"] == 1


def test_bbox_filters_while_streaming(tmp_path, monkeypatch):
    records = [
        make_record(1, 0, 10, 10),
        make_record(2, 1, 500, 500),
    ]
    _, output = run_synthetic(
        tmp_path,
        monkeypatch,
        [PLANT, ROAD],
        records,
        bbox=[0, 0, 100, 100],
    )
    report = read_report(output)
    assert report["summary"]["object_count"] == 1
    assert report["summary"]["model_count"] == 1
    assert [row["model"] for row in report["models"]] == [
        "dz/plants/tree/synthetic_pine.p3d"
    ]


def test_census_cli_bbox_and_dry_run_write_nothing(tmp_path, monkeypatch, capsys):
    source = tmp_path / "synthetic.wrp"
    source.write_bytes(b"synthetic reader fixture")
    output = tmp_path / "dry-run.json"

    class FakeWrp:
        @classmethod
        def load(cls, path, **kwargs):
            return SimpleNamespace(
                models=[PLANT],
                objects=ObjectStream([make_record(1, 0, 10, 10)]),
            )

    monkeypatch.setattr(census, "load_wrp_class", lambda _reader_path: FakeWrp)
    exit_code = extract.main(
        [
            "census",
            "--wrp",
            str(source),
            "--output",
            str(output),
            "--bbox",
            "0",
            "0",
            "100",
            "100",
            "--dry-run",
        ]
    )
    assert exit_code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["command"] == "census"
    assert plan["dry_run"] is True
    assert plan["bbox"] == [0.0, 0.0, 100.0, 100.0]
    assert not output.exists()
    assert not (tmp_path / ".extract_cache.json").exists()


def test_report_schema_accepts_census_and_rejects_broken_report(tmp_path, monkeypatch):
    _, output = run_synthetic(
        tmp_path,
        monkeypatch,
        [PLANT],
        [make_record(1, 0, 10, 10)],
    )
    report = read_report(output)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "census.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(report, schema)
    broken = json.loads(json.dumps(report))
    broken["summary"]["object_count"] = -1
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(broken, schema)


def _simple_run(tmp_path, monkeypatch, **kwargs):
    return run_synthetic(
        tmp_path,
        monkeypatch,
        [PLANT],
        [make_record(1, 0, 10, 10)],
        **kwargs,
    )


def _write_manifest(path, status):
    path.write_text(
        json.dumps({"schema_version": 1, "models": [{"model": PLANT, "status": status}]}),
        encoding="utf-8",
    )


def test_second_run_is_a_cache_hit_and_leaves_the_report_alone(tmp_path, monkeypatch):
    first, output = _simple_run(tmp_path, monkeypatch)
    before = output.read_bytes()
    second, _ = _simple_run(tmp_path, monkeypatch)
    assert first["skipped"] is False and second["skipped"] is True
    assert output.read_bytes() == before


def test_changed_manifest_or_unpacked_archives_are_not_served_from_the_cache(
    tmp_path, monkeypatch
):
    manifest = tmp_path / "models_manifest.json"
    _write_manifest(manifest, "ok")
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    _, output = _simple_run(tmp_path, monkeypatch, models_manifest=manifest, unpacked_root=unpacked)
    assert read_report(output)["models"][0]["status"] == "ok"

    _write_manifest(manifest, "failed")
    with pytest.raises(ValueError, match="not fresh"):
        _simple_run(tmp_path, monkeypatch, models_manifest=manifest, unpacked_root=unpacked)
    _simple_run(
        tmp_path, monkeypatch, models_manifest=manifest, unpacked_root=unpacked, force=True
    )
    assert read_report(output)["models"][0]["status"] == "failed"

    # Unpacking one more archive adds a header: the cached report must not be reused.
    (unpacked / "later.txt").write_text("prefix=DZ" + BS + "Later" + BS + "\n", encoding="utf-8")
    (unpacked / "later").mkdir()
    with pytest.raises(ValueError, match="not fresh"):
        _simple_run(tmp_path, monkeypatch, models_manifest=manifest, unpacked_root=unpacked)


def test_changed_bbox_is_not_served_from_the_cache(tmp_path, monkeypatch):
    _simple_run(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="not fresh"):
        _simple_run(tmp_path, monkeypatch, bbox=[0, 0, 100, 100])


@pytest.mark.parametrize("content", ["{}", '{"schema_version": 2}', "not json at all"])
def test_unrecognized_output_is_never_overwritten(tmp_path, monkeypatch, content):
    output = tmp_path / "census.json"
    output.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized census output"):
        _simple_run(tmp_path, monkeypatch, force=True)
    assert output.read_text(encoding="utf-8") == content


def test_symlinked_output_is_refused(tmp_path, monkeypatch):
    target = tmp_path / "elsewhere.json"
    target.write_text("keep me", encoding="utf-8")
    try:
        (tmp_path / "census.json").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    with pytest.raises(ValueError, match="regular file"):
        _simple_run(tmp_path, monkeypatch, force=True)
    assert target.read_text(encoding="utf-8") == "keep me"


def test_model_row_rejects_a_group_the_schema_does_not_allow():
    row = {
        "model": "dz/x.p3d",
        "objects": 1,
        "category": "dz",
        "group": "vegetation",
        "status": "absent",
        "resolvable": None,
    }
    census.ModelRow.model_validate(row)
    with pytest.raises(ValueError, match="unknown model group"):
        census.ModelRow.model_validate({**row, "group": "trees"})
