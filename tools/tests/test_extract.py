import json
import sys
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

from external import run_external
from models import RawManifest
from pipeline import build_ue5_manifest, run_placements
from transform import dayz_orientation_to_ue5, position_dayz_to_ue5

IDENTITY_3X3 = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]

RAW_MANIFEST = {
    "tile": "raw_test",
    "objects": [
        {
            "id": "inside",
            "type": "land_coastal_tower",
            "position": [100.0, 5.0, 200.0],
            "orientation_dayz": IDENTITY_3X3,
        },
        {
            "id": "outside",
            "type": "land_iotower",
            "position": [5000.0, 0.0, 5000.0],
            "orientation_dayz": IDENTITY_3X3,
        },
    ],
}

BBOX = [0.0, 0.0, 1000.0, 1000.0]


@pytest.fixture
def raw_input(tmp_path):
    path = tmp_path / "raw_placements.json"
    path.write_text(json.dumps(RAW_MANIFEST), encoding="utf-8")
    return path


def mat_vec_mul(matrix, vector):
    return [sum(matrix[i][k] * vector[k] for k in range(3)) for i in range(3)]


def test_position_transform():
    assert position_dayz_to_ue5([10.0, 20.0, 30.0]) == [3000.0, 1000.0, 2000.0]


def test_orientation_identity_is_preserved():
    assert dayz_orientation_to_ue5(IDENTITY_3X3) == pytest.approx(IDENTITY_3X3)


def test_orientation_basis_consistency():
    rotation = [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    remapped = dayz_orientation_to_ue5(rotation)
    matrix = [remapped[0:3], remapped[3:6], remapped[6:9]]
    basis = [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    dayz_matrix = [rotation[0:3], rotation[3:6], rotation[6:9]]
    for vector in ([1.0, 2.0, 3.0], [-4.0, 0.5, 6.0]):
        expected = mat_vec_mul(basis, mat_vec_mul(dayz_matrix, vector))
        actual = mat_vec_mul(matrix, mat_vec_mul(basis, vector))
        assert actual == pytest.approx(expected)


def test_bbox_filter_and_transform(raw_input, tmp_path):
    output = tmp_path / "placements.json"
    report = run_placements(raw_input, output, bbox=BBOX, sandbox=True)
    assert report["objects_in"] == 2
    assert report["objects_out"] == 1
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["tile"] == "1km_sandbox"
    assert [obj["id"] for obj in data["objects"]] == ["inside"]
    assert data["objects"][0]["position"] == [20000.0, 10000.0, 500.0]


def test_build_manifest_without_bbox_keeps_everything():
    raw = RawManifest.model_validate(RAW_MANIFEST)
    manifest = build_ue5_manifest(raw, "raw_test_ue5")
    assert len(manifest.objects) == 2


def test_sandbox_requires_bbox(raw_input, tmp_path):
    with pytest.raises(ValueError, match="--sandbox requires --bbox"):
        run_placements(raw_input, tmp_path / "out.json", sandbox=True)


def test_dry_run_writes_nothing(raw_input, tmp_path):
    output = tmp_path / "placements.json"
    report = run_placements(raw_input, output, bbox=BBOX, dry_run=True)
    assert report["dry_run"] is True
    assert report["objects_out"] == 1
    assert not output.exists()


def test_cache_skips_unchanged_source(raw_input, tmp_path):
    output = tmp_path / "placements.json"
    first = run_placements(raw_input, output, bbox=BBOX)
    assert first["skipped"] is False
    second = run_placements(raw_input, output, bbox=BBOX)
    assert second["skipped"] is True
    forced = run_placements(raw_input, output, bbox=BBOX, force=True)
    assert forced["skipped"] is False


def test_invalid_raw_manifest_rejected(tmp_path):
    bad = dict(RAW_MANIFEST)
    bad["objects"] = [{"id": "broken", "type": "x", "position": [1.0, 2.0]}]
    with pytest.raises(ValidationError):
        RawManifest.model_validate(bad)


def test_output_conforms_to_json_schema(raw_input, tmp_path):
    output = tmp_path / "placements.json"
    run_placements(raw_input, output, bbox=BBOX)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "placements.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(json.loads(output.read_text(encoding="utf-8")), schema)


def test_unpack_dry_run_prints_command(tmp_path):
    source = tmp_path / "example.pbo"
    source.write_bytes(b"not-a-real-pbo")
    output = tmp_path / "unpacked"
    report = run_external(
        source=source,
        output=output,
        cmd_template="PboExtract {input} {output}",
        candidates=[],
        dry_run=True,
    )
    assert report["command"] == [
        "PboExtract",
        str(source),
        str(output),
    ]
    assert not output.exists()


def test_missing_extractor_fails_clearly(tmp_path):
    source = tmp_path / "example.pbo"
    source.write_bytes(b"not-a-real-pbo")
    with pytest.raises(SystemExit, match="no extractor found"):
        run_external(
            source=source,
            output=tmp_path / "unpacked",
            cmd_template=None,
            candidates=["definitely-not-an-extractor"],
        )


@pytest.fixture
def tiles_file(tmp_path):
    path = tmp_path / "tiles.json"
    path.write_text(
        json.dumps(
            {
                "test_tile": {"bbox": BBOX},
                "unmeasured_tile": {"bbox": None},
                "far_tile": {"bbox": [5000.0, 5000.0, 6000.0, 6000.0]},
            }
        ),
        encoding="utf-8",
    )
    return path


def test_tile_preset_supplies_bbox_and_label(raw_input, tmp_path, tiles_file):
    from tiles import load_tiles

    output = tmp_path / "placements.json"
    report = run_placements(
        raw_input, output, tile_name="test_tile", tiles=load_tiles(tiles_file)
    )
    assert report["tile"] == "test_tile"
    assert report["objects_out"] == 1
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["tile"] == "test_tile"


def test_unknown_tile_rejected(raw_input, tmp_path):
    with pytest.raises(ValueError, match="unknown tile"):
        run_placements(raw_input, tmp_path / "out.json", tile_name="nope", tiles={})


def test_unmeasured_tile_requires_explicit_bbox(raw_input, tmp_path, tiles_file):
    from tiles import load_tiles

    tiles = load_tiles(tiles_file)
    with pytest.raises(ValueError, match="no measured bbox"):
        run_placements(raw_input, tmp_path / "out.json", tile_name="unmeasured_tile", tiles=tiles)
    report = run_placements(
        raw_input,
        tmp_path / "out.json",
        bbox=BBOX,
        tile_name="unmeasured_tile",
        tiles=tiles,
    )
    assert report["objects_out"] == 1


def test_explicit_bbox_overrides_preset(raw_input, tmp_path, tiles_file):
    from tiles import load_tiles

    output = tmp_path / "placements.json"
    report = run_placements(
        raw_input,
        output,
        bbox=BBOX,
        tile_name="far_tile",
        tiles=load_tiles(tiles_file),
    )
    assert report["tile"] == "far_tile"
    assert report["objects_out"] == 1


def test_cli_tile_workflow(raw_input, tmp_path, tiles_file, capsys):
    import extract

    output = tmp_path / "cli_placements.json"
    exit_code = extract.main(
        [
            "placements",
            "--input",
            str(raw_input),
            "--output",
            str(output),
            "--tile",
            "test_tile",
            "--tiles-file",
            str(tiles_file),
        ]
    )
    assert exit_code == 0
    assert output.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["tile"] == "test_tile"
    assert report["objects_out"] == 1


FIREHOUSE_CENTER = [6260.63, 2719.69]


def test_bbox_around_center():
    from tiles import bbox_around

    bbox = bbox_around(6260.63, 2719.69)
    assert bbox == pytest.approx([5760.63, 2219.69, 6760.63, 3219.69])
    assert bbox[2] - bbox[0] == pytest.approx(1000.0)
    assert bbox[3] - bbox[1] == pytest.approx(1000.0)
    assert bbox[0] < FIREHOUSE_CENTER[0] < bbox[2]
    assert bbox[1] < FIREHOUSE_CENTER[1] < bbox[3]


def test_bbox_around_rejects_non_positive_size():
    from tiles import bbox_around

    with pytest.raises(ValueError, match="size must be positive"):
        bbox_around(0.0, 0.0, size=0.0)


def test_cli_tile_bbox(capsys):
    import extract

    exit_code = extract.main(["tile-bbox", "--center", "6260.63", "2719.69"])
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["bbox"] == pytest.approx([5760.63, 2219.69, 6760.63, 3219.69])
    assert report["preset_entry"]["bbox"] == report["bbox"]


def test_bundled_chernogorsk_preset_filters_around_firehouse(tmp_path):
    from tiles import load_tiles

    raw = {
        "tile": "raw_chernogorsk",
        "objects": [
            {
                "id": "firehouse",
                "type": "land_fire_station",
                "position": [6260.63, 5.0, 2719.69],
            },
            {"id": "far_away", "type": "land_iotower", "position": [100.0, 0.0, 100.0]},
        ],
    }
    input_path = tmp_path / "raw.json"
    input_path.write_text(json.dumps(raw), encoding="utf-8")
    output = tmp_path / "placements.json"
    report = run_placements(input_path, output, tile_name="chernogorsk_1km", tiles=load_tiles())
    assert report["tile"] == "chernogorsk_1km"
    assert report["objects_out"] == 1
    data = json.loads(output.read_text(encoding="utf-8"))
    assert [obj["id"] for obj in data["objects"]] == ["firehouse"]
    assert data["objects"][0]["position"] == pytest.approx([271969.0, 626063.0, 500.0])


def test_bundled_elektrozavodsk_preset_filters_around_firehouse(tmp_path):
    from tiles import load_tiles

    raw = {
        "tile": "raw_elektrozavodsk",
        "objects": [
            {
                "id": "elektro_firehouse",
                "type": "land_fire_station",
                "position": [10266.56, 5.0, 2175.0],
            },
            {"id": "far_away", "type": "land_iotower", "position": [100.0, 0.0, 100.0]},
        ],
    }
    input_path = tmp_path / "raw.json"
    input_path.write_text(json.dumps(raw), encoding="utf-8")
    output = tmp_path / "placements.json"
    report = run_placements(
        input_path, output, tile_name="elektrozavodsk_1km", tiles=load_tiles()
    )
    assert report["tile"] == "elektrozavodsk_1km"
    assert report["objects_out"] == 1
    data = json.loads(output.read_text(encoding="utf-8"))
    assert [obj["id"] for obj in data["objects"]] == ["elektro_firehouse"]
    assert data["objects"][0]["position"] == pytest.approx([217500.0, 1026656.0, 500.0])
