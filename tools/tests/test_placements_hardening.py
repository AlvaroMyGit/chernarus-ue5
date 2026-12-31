import json
import sys
from pathlib import Path

import jsonschema
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import extract
import pipeline
import wrp_dump
from models import RawPlacement
from pipeline import build_ue5_manifest, run_placements
from models import RawManifest

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1]


def _record(object_id, matrix):
    return {"id": object_id, "model": 0, "m": matrix}


def _raw_object(object_id, position, scale=None):
    return {
        "id": object_id,
        "type": "test.model",
        "position": position,
        "orientation_dayz": IDENTITY,
        "scale": scale or [1, 1, 1],
    }


def _det(matrix):
    a, b, c = matrix[0:3]
    d, e, f = matrix[3:6]
    g, h, i = matrix[6:9]
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)


def test_mirror_is_moved_to_first_scale_axis_without_changing_rows():
    matrix = [-2, 0, 0, 0, 3, 0, 0, 0, 4, 10, 20, 30]
    orientation, scale, degenerate = wrp_dump.normalize_transform(matrix)
    assert not degenerate
    assert scale[0] < 0
    assert _det(orientation) == pytest.approx(1.0)
    rows = [orientation[0:3], orientation[3:6], orientation[6:9]]
    rebuilt = [[scale[row] * value for value in rows[row]] for row in range(3)]
    expected = [matrix[0:3], matrix[3:6], matrix[6:9]]
    for actual_row, expected_row in zip(rebuilt, expected):
        assert actual_row == pytest.approx(expected_row)


def test_identity_rotation_and_degenerate_matrix_keep_existing_behavior():
    orientation, scale, degenerate = wrp_dump.normalize_transform(
        [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
    )
    assert orientation == IDENTITY
    assert scale == [1, 1, 1]
    assert not degenerate

    rotation = [0, -2, 0, 2, 0, 0, 0, 0, 4, 0, 0, 0]
    orientation, _, degenerate = wrp_dump.normalize_transform(rotation)
    assert orientation == pytest.approx([0, -1, 0, 1, 0, 0, 0, 0, 1])
    assert not degenerate

    orientation, scale, degenerate = wrp_dump.normalize_transform(
        [0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
    )
    assert degenerate
    assert orientation == IDENTITY
    assert scale == [0, 0, 0]
    assert scale[0] == 0


def test_scale_axis_order_follows_ue5_basis():
    raw = RawManifest.model_validate(
        {
            "tile": "raw_test",
            "objects": [
                _raw_object("nonuniform", [1, 2, 3], [2, 3, 4]),
                _raw_object("mirror", [4, 5, 6], [-1, 1, 1]),
                _raw_object("uniform", [7, 8, 9], [2, 2, 2]),
            ],
        }
    )
    manifest = build_ue5_manifest(raw, "test")
    assert [obj.scale for obj in manifest.objects] == [
        [4, 2, 3],
        [1, -1, 1],
        [2, 2, 2],
    ]
    assert manifest.schema_version == 2
    # Both raw and UE5 models deliberately permit negative scale components.
    RawPlacement.model_validate(_raw_object("negative", [0, 0, 0], [-1, 1, 1]))


class _StatsWorld:
    version = 32
    world_size = 15360.0
    models = ["test.model"]
    objects = [
        _record(1, [-2, 0, 0, 0, 3, 0, 0, 0, 4, 10, 0, 10]),
        _record(2, [0, 0, 0, 0, 1, 0, 0, 0, 1, 20, 0, 20]),
        _record(3, [2, 0, 0, 0, 3, 0, 0, 0, 4, 15360, 0, 10]),
    ]


class _StatsWrp:
    @classmethod
    def load(cls, path, **kwargs):
        return _StatsWorld()


def test_wrp_stats_only_reports_mirrors_and_out_of_world(tmp_path, monkeypatch):
    monkeypatch.setattr(wrp_dump, "load_wrp_class", lambda _reader_path: _StatsWrp)
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"fixture")
    output = tmp_path / "must-not-exist.json"
    report = wrp_dump.run_wrp_dump(source, output, stats_only=True)
    assert report["objects_in"] == 3
    assert report["objects_out"] == 3
    assert report["mirrored_objects"] == 1
    assert report["degenerate_objects"] == 1
    assert report["non_uniform_scale_objects"] == 2
    assert report["out_of_world_objects"] == 1
    assert not output.exists()
    assert not (tmp_path / ".extract_cache.json").exists()


def test_regular_wrp_dump_preserves_mirror_and_cache_report(tmp_path, monkeypatch):
    monkeypatch.setattr(wrp_dump, "load_wrp_class", lambda _reader_path: _StatsWrp)
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"fixture")
    output = tmp_path / "raw.json"
    report = wrp_dump.run_wrp_dump(source, output)
    assert report["mirrored_objects"] == 1
    assert report["degenerate_objects"] == 1
    raw = json.loads(output.read_text(encoding="utf-8"))
    assert raw["objects"][0]["scale"][0] == -2
    RawManifest.model_validate(raw)
    cached = wrp_dump.run_wrp_dump(source, output)
    assert cached["skipped"] is True
    assert cached["mirrored_objects"] == 1


@pytest.fixture
def shard_input(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(
        json.dumps(
            {
                "tile": "raw_test",
                "objects": [
                    _raw_object("a", [10, 0, 10], [2, 3, 4]),
                    _raw_object("a2", [20, 0, 20]),
                    _raw_object("b", [500, 0, 10]),
                    _raw_object("c", [10, 0, 500]),
                    _raw_object("outside-negative", [-1, 0, 10]),
                    _raw_object("outside-high", [15360, 0, 10]),
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_shards_dry_run_write_index_and_cache(shard_input, tmp_path):
    shard_dir = tmp_path / "shards"
    dry = run_placements(shard_input, shard_dir=shard_dir, dry_run=True)
    assert dry["objects_in"] == 6
    assert dry["objects_out"] == 6
    assert dry["shard_count"] == 5
    assert dry["largest_shard_size"] == 2
    assert dry["shard_objects_sum"] == 6
    assert dry["out_of_world_objects"] == 2
    assert not shard_dir.exists()

    first = run_placements(shard_input, shard_dir=shard_dir)
    assert first["skipped"] is False
    assert first["shard_objects_sum"] == first["objects_out"]
    index = json.loads((shard_dir / "shards_index.json").read_text(encoding="utf-8"))
    assert index["schema_version"] == 2
    assert index["objects_in"] == index["objects_out"] == 6
    assert index["shard_count"] == len(index["shards"]) == 5
    assert sum(entry["object_count"] for entry in index["shards"]) == 6
    assert index["out_of_world_objects"] == 2
    assert len(index["out_of_world"]) == 2

    placements_schema = json.loads(
        (TOOLS_DIR / "schemas" / "placements.schema.json").read_text(encoding="utf-8")
    )
    index_schema = json.loads(
        (TOOLS_DIR / "schemas" / "shards_index.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(index, index_schema)
    for entry in index["shards"]:
        shard = json.loads((shard_dir / entry["file"]).read_text(encoding="utf-8"))
        jsonschema.validate(shard, placements_schema)
        assert shard["schema_version"] == 2
        assert shard["shard"]["row"] == entry["row"]
        assert shard["shard"]["col"] == entry["col"]
        assert shard["shard"]["size_m"] == 480
        assert len(shard["objects"]) == entry["object_count"]

    first_shard = json.loads((shard_dir / "shard_00_00.json").read_text(encoding="utf-8"))
    assert first_shard["objects"][0]["scale"] == [4, 2, 3]
    assert first_shard["objects"][0]["position"] == [1000, 1000, 0]
    assert first_shard["objects"][0]["position"][0] == 1000  # X is north.

    cached = run_placements(shard_input, shard_dir=shard_dir)
    assert cached["skipped"] is True
    forced = run_placements(shard_input, shard_dir=shard_dir, force=True)
    assert forced["skipped"] is False


def test_shards_cli_and_foreign_directory_guard(shard_input, tmp_path, capsys):
    shard_dir = tmp_path / "cli-shards"
    exit_code = extract.main(
        ["placements", "--input", str(shard_input), "--shard-dir", str(shard_dir), "--dry-run"]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["shard_count"] == 5
    assert not shard_dir.exists()

    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized output directory"):
        run_placements(shard_input, shard_dir=foreign)
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_tuple_bbox_is_canonical_for_shard_cache(shard_input, tmp_path):
    shard_dir = tmp_path / "tuple-shards"
    bbox = (0.0, 0.0, 1000.0, 1000.0)
    first = run_placements(shard_input, shard_dir=shard_dir, bbox=bbox)
    assert first["skipped"] is False
    second = run_placements(shard_input, shard_dir=shard_dir, bbox=bbox)
    assert second["skipped"] is True


def test_grid_configuration_change_invalidates_shard_cache(shard_input, tmp_path, monkeypatch):
    shard_dir = tmp_path / "grid-shards"
    run_placements(shard_input, shard_dir=shard_dir)
    monkeypatch.setattr(pipeline.config, "PLACEMENT_SHARD_SIZE_M", 240.0)
    with pytest.raises(ValueError, match="not fresh"):
        run_placements(shard_input, shard_dir=shard_dir)


def test_cache_rejects_missing_or_corrupt_shards(shard_input, tmp_path):
    shard_dir = tmp_path / "checked-shards"
    run_placements(shard_input, shard_dir=shard_dir)
    index = json.loads((shard_dir / "shards_index.json").read_text(encoding="utf-8"))
    shard_path = shard_dir / index["shards"][0]["file"]
    shard_path.write_text("corrupted", encoding="utf-8")
    with pytest.raises(ValueError, match="not fresh"):
        run_placements(shard_input, shard_dir=shard_dir)

    # A missing indexed file is also never a cache hit.
    run_placements(shard_input, shard_dir=shard_dir, force=True)
    shard_path.unlink()
    with pytest.raises(ValueError, match="not fresh"):
        run_placements(shard_input, shard_dir=shard_dir)


def test_objects_before_tile_still_streams_and_uses_cache(tmp_path, monkeypatch):
    source = tmp_path / "objects-first.json"
    source.write_text(
        json.dumps(
            {
                "objects": [_raw_object("a", [10, 0, 10]), _raw_object("b", [20, 0, 20])],
                "tile": "raw_test",
            }
        ),
        encoding="utf-8",
    )
    shard_dir = tmp_path / "objects-first-shards"
    first = run_placements(source, shard_dir=shard_dir)
    assert first["objects_in"] == first["objects_out"] == 2

    def fail_if_reader_is_constructed(_path):
        raise AssertionError("cached rerun opened the raw input")

    monkeypatch.setattr(pipeline, "RawManifestReader", fail_if_reader_is_constructed)
    cached = run_placements(source, shard_dir=shard_dir)
    assert cached["skipped"] is True
