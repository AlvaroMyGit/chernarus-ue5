import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import extract  # noqa: E402
from pipeline import run_placements  # noqa: E402

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1]


def _obj(object_id, model, position):
    return {
        "id": object_id,
        "type": model,
        "position": position,
        "orientation_dayz": IDENTITY,
        "scale": [1, 1, 1],
    }


@pytest.fixture
def raw_input(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(
        json.dumps(
            {
                "tile": "raw_test",
                "objects": [
                    _obj("tree1", "dz\\plants\\tree\\t_test_a.p3d", [10, 0, 10]),
                    _obj("tree2", "dz\\plants\\tree\\t_test_a.p3d", [20, 0, 20]),
                    _obj("house", "dz\\structures\\residential\\house\\land_h.p3d", [30, 0, 30]),
                    _obj("road", "dz\\structures\\roads\\city\\asf_test.p3d", [40, 0, 40]),
                    _obj("rock", "dz\\rocks\\rock_test.p3d", [50, 0, 50]),
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _ids(shard_dir):
    index = json.loads((shard_dir / "shards_index.json").read_text(encoding="utf-8"))
    found = []
    for entry in index["shards"]:
        shard = json.loads((shard_dir / entry["file"]).read_text(encoding="utf-8"))
        found.extend(obj["id"] for obj in shard["objects"])
    return sorted(found)


def test_excluding_vegetation_leaves_the_other_groups(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    report = run_placements(raw_input, shard_dir=shard_dir, exclude_groups=["vegetation"])
    assert report["objects_in"] == 5
    assert report["objects_out"] == 3
    assert report["objects_excluded_by_group"] == 2
    assert report["exclude_groups"] == ["vegetation"]
    assert _ids(shard_dir) == ["house", "road", "rock"]


def test_two_groups_can_be_excluded_in_any_order(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    report = run_placements(raw_input, shard_dir=shard_dir, exclude_groups=["vegetation", "rocks", "vegetation"])
    assert report["exclude_groups"] == ["rocks", "vegetation"]
    assert _ids(shard_dir) == ["house", "road"]


def test_without_the_option_everything_is_kept(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    report = run_placements(raw_input, shard_dir=shard_dir)
    assert report["objects_out"] == 5
    assert report["objects_excluded_by_group"] == 0
    assert report["exclude_groups"] == []


def test_dry_run_reports_the_exclusion_and_writes_nothing(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    report = run_placements(raw_input, shard_dir=shard_dir, dry_run=True, exclude_groups=["vegetation"])
    assert report["objects_out"] == 3
    assert report["objects_excluded_by_group"] == 2
    assert report["exclude_groups"] == ["vegetation"]
    assert not shard_dir.exists()


def test_the_cache_does_not_reuse_shards_made_with_another_exclusion(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    run_placements(raw_input, shard_dir=shard_dir, exclude_groups=["vegetation"])
    again = run_placements(raw_input, shard_dir=shard_dir, exclude_groups=["vegetation"])
    assert again["skipped"] is True
    with pytest.raises(ValueError, match="not fresh"):
        run_placements(raw_input, shard_dir=shard_dir)


def test_an_unknown_group_is_refused(raw_input, tmp_path):
    with pytest.raises(ValueError, match="unknown group 'trees'"):
        run_placements(raw_input, shard_dir=tmp_path / "shards", exclude_groups=["trees"])


def test_exclusion_needs_shard_mode(raw_input, tmp_path):
    with pytest.raises(ValueError, match="needs --shard-dir"):
        run_placements(raw_input, tmp_path / "out.json", exclude_groups=["vegetation"])


def test_the_command_line_option_reaches_the_pipeline(raw_input, tmp_path):
    parser = extract.build_parser()
    args = parser.parse_args(
        ["placements", "--input", str(raw_input), "--shard-dir", str(tmp_path / "s"),
         "--exclude-group", "vegetation", "--exclude-group", "rocks"]
    )
    assert args.exclude_group == ["vegetation", "rocks"]
    with pytest.raises(SystemExit):
        parser.parse_args(["placements", "--input", "x", "--shard-dir", "y", "--exclude-group", "trees"])


def test_the_group_filter_applies_inside_a_bbox_only(raw_input, tmp_path):
    shard_dir = tmp_path / "shards"
    # The box holds tree1, tree2 and the house; the road and the rock are outside it.
    report = run_placements(
        raw_input, shard_dir=shard_dir, bbox=[0, 0, 35, 35], exclude_groups=["vegetation"]
    )
    assert report["objects_in"] == 5
    assert report["objects_excluded_by_group"] == 2
    assert report["objects_out"] == 1
    assert _ids(shard_dir) == ["house"]


def test_the_command_line_runs_the_filter_end_to_end(raw_input, tmp_path, capsys):
    shard_dir = tmp_path / "shards"
    code = extract.main(
        ["placements", "--input", str(raw_input), "--shard-dir", str(shard_dir),
         "--exclude-group", "vegetation"]
    )
    assert code == 0
    assert _ids(shard_dir) == ["house", "road", "rock"]
