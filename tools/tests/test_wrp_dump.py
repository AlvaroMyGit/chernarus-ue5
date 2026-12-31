import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import extract
import wrp_dump
from models import RawManifest
from pipeline import run_placements

IDENTITY_3X3 = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
BBOX = [0.0, 0.0, 1000.0, 1000.0]


def make_record(object_id, model_index, matrix):
    return {"id": object_id, "model": model_index, "m": matrix}


class FakeWorld:
    version = 32
    world_size = 15360.0
    models = ["dz\\test\\inside.p3d", "dz\\test\\outside.p3d"]
    objects = [
        make_record(7, 0, [2, 0, 0, 0, 2, 0, 0, 0, 2, 100, 5, 200]),
        make_record(8, 1, [1, 0, 0, 0, 1, 0, 0, 0, 1, 5000, 0, 5000]),
    ]


class FakeWrp:
    @classmethod
    def load(cls, path, **kwargs):
        assert kwargs["want_objects"] is True
        assert kwargs["want_roads"] is False
        assert kwargs["want_mapinfo"] is False
        return FakeWorld()


def test_normalize_transform_preserves_per_axis_scale():
    orientation, scale, degenerate = wrp_dump.normalize_transform(
        [2, 0, 0, 0, 3, 0, 0, 0, 4, 10, 20, 30]
    )
    assert orientation == pytest.approx(IDENTITY_3X3)
    assert scale == pytest.approx([2.0, 3.0, 4.0])
    assert degenerate is False


def test_normalize_transform_handles_degenerate_axis():
    orientation, scale, degenerate = wrp_dump.normalize_transform(
        [0, 0, 0, 0, 1, 0, 0, 0, 1, 10, 20, 30]
    )
    assert orientation == IDENTITY_3X3
    assert scale == [0.0, 0.0, 0.0]
    assert degenerate is True


def test_dump_filters_and_converts_to_ue5(tmp_path, monkeypatch):
    monkeypatch.setattr(wrp_dump, "load_wrp_class", lambda _reader_path: FakeWrp)
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"test fixture")
    raw_output = tmp_path / "raw.json"

    report = wrp_dump.run_wrp_dump(source, raw_output, bbox=BBOX)
    assert report["objects_in"] == 2
    assert report["objects_out"] == 1
    assert report["degenerate_objects"] == 0

    raw = json.loads(raw_output.read_text(encoding="utf-8"))
    RawManifest.model_validate(raw)
    assert raw["objects"] == [
        {
            "id": "obj_7",
            "type": "dz\\test\\inside.p3d",
            "position": [100.0, 5.0, 200.0],
            "orientation_dayz": IDENTITY_3X3,
            "scale": [2.0, 2.0, 2.0],
        }
    ]

    ue5_output = tmp_path / "ue5.json"
    conversion = run_placements(raw_output, ue5_output, bbox=BBOX, sandbox=True)
    assert conversion["objects_out"] == 1
    ue5 = json.loads(ue5_output.read_text(encoding="utf-8"))
    assert ue5["objects"][0]["position"] == [20000.0, 10000.0, 500.0]
    assert ue5["objects"][0]["orientation_ue5"] == pytest.approx(IDENTITY_3X3)
    assert ue5["objects"][0]["scale"] == [2.0, 2.0, 2.0]

    cached = wrp_dump.run_wrp_dump(source, raw_output, bbox=BBOX)
    assert cached["skipped"] is True


def test_wrp_placements_cli_dry_run_does_not_write(tmp_path, capsys):
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"test fixture")
    output = tmp_path / "raw.json"
    exit_code = extract.main(
        [
            "wrp-placements",
            "--wrp",
            str(source),
            "--output",
            str(output),
            "--bbox",
            *[str(value) for value in BBOX],
            "--dry-run",
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "wrp-placements"
    assert report["bbox"] == BBOX
    assert report["dry_run"] is True
    assert not output.exists()
