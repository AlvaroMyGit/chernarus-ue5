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
