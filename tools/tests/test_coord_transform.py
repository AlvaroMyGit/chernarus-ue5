import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "03_coord_transform"))

import config


def test_axis_mapping_and_scaling():
    x_ue, y_ue, z_ue = config.dayz_to_ue5(10.0, 20.0, 30.0)
    assert x_ue == pytest.approx(30.0 * config.METERS_TO_CM)
    assert y_ue == pytest.approx(10.0 * config.METERS_TO_CM)
    assert z_ue == pytest.approx(20.0 * config.METERS_TO_CM)


def test_landscape_origin_offset(monkeypatch):
    monkeypatch.setattr(config, "LANDSCAPE_ORIGIN_OFFSET_Z", 500.0)
    _, _, z_ue = config.dayz_to_ue5(0.0, 0.0, 0.0)
    assert z_ue == pytest.approx(500.0)


def test_scale_permutation_follows_orientation_remap():
    assert config.scale_dayz_to_ue5(2.0, 3.0, 4.0) == (4.0, 2.0, 3.0)
    assert config.scale_dayz_to_ue5(-1.0, 1.0, 1.0) == (1.0, -1.0, 1.0)


def test_placement_shard_grid_covers_world_exactly():
    assert config.PLACEMENT_SHARD_COUNT == 32
    assert config.placement_shard(0.0, 0.0) == (0, 0)
    # row is north (DayZ Z), col is east (DayZ X)
    assert config.placement_shard(5.0 * 480 + 1, 2.0 * 480 + 1) == (2, 5)
    assert config.placement_shard(15359.9, 15359.9) == (31, 31)


def test_placement_shard_reports_out_of_world_instead_of_clamping():
    assert config.placement_shard(-0.1, 10.0) == (0, -1)
    assert config.placement_shard(10.0, 15360.0) == (32, 0)
