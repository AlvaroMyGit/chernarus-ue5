import json
import sys
from pathlib import Path

import numpy as np
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import extract
import landscape
from models import LandscapeManifest, TerrainManifest
from transform import config as coord_config

CELL = 7.5


def make_terrain(tmp_path, rows=130, columns=140, col0=100, row0=40):
    """Synthetic terrain export whose elevation encodes its own (row, col)."""
    row_index, col_index = np.indices((rows, columns))
    elevation = (row_index * 1.0 + col_index * 0.25).astype(np.float32)  # all < 512 m
    terrain = tmp_path / "terrain"
    terrain.mkdir()
    np.save(terrain / "heightmap.npy", elevation)
    crop = [col0 * CELL, row0 * CELL, (col0 + columns) * CELL, (row0 + rows) * CELL]
    grid = {
        "npy": "x.npy",
        "png": "x.png",
        "shape": [rows, columns],
        "dtype": "float32",
        "png_dtype": "uint16",
        "crop_bbox": crop,
        "npy_orientation": "south_up",
        "png_orientation": "north_up",
    }
    manifest = {
        "schema_version": 2,
        "tile": "test_tile",
        "source": "fake.wrp",
        "source_sha256": "0" * 64,
        "requested_bbox": None,
        "crop_bbox": crop,
        "world_size_m": 15360.0,
        "terrain_cell_size_m": CELL,
        "layer_cell_size_m": 60.0,
        "terrain_grid": [2048, 2048],
        "layer_grid": [256, 256],
        "heightmap": {
            **grid,
            "min_m": float(elevation.min()),
            "max_m": float(elevation.max()),
            "png_min_m": coord_config.HEIGHT_MIN_M,
            "png_scale_m": coord_config.HEIGHT_SCALE_M,
        },
        "surface_index": grid,
        "material_index": grid,
        "geography": grid,
        "sound_map": grid,
        "materials": [""],
        "coordinate_note": "test",
    }
    TerrainManifest.model_validate(manifest)
    (terrain / "terrain_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return terrain, elevation


def decode(values):
    return (values.astype(np.float64) - coord_config.LANDSCAPE_HEIGHT_MID) * coord_config.HEIGHT_SCALE_M


def test_encoding_constants_match_unreal_decode():
    # UE: z_cm = (v - 32768) / 128 * ScaleZ
    v = 32768 + 128
    assert (v - 32768) / 128 * coord_config.LANDSCAPE_Z_SCALE == pytest.approx(
        decode(np.array([v]))[0] * coord_config.METERS_TO_CM
    )
    assert coord_config.HEIGHT_MIN_M == pytest.approx(-512.0)


def test_window_is_transposed_to_ue_orientation(tmp_path):
    terrain, elevation = make_terrain(tmp_path)
    output = tmp_path / "landscape"
    # Center on the sample (col 170, row 105) -> window cols 44..., rows ...
    center = [170 * CELL, 105 * CELL]
    report = landscape.run_landscape(terrain, output, size=127, center=center)
    assert report["skipped"] is False

    manifest = LandscapeManifest.model_validate_json(
        (output / "landscape_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest.window_cells == [170 - 63, 105 - 63]
    assert manifest.origin_dayz_m == [(170 - 63) * CELL, (105 - 63) * CELL]
    assert manifest.quads == 126 and manifest.extent_m == pytest.approx(126 * CELL)

    raw = np.frombuffer((output / "landscape_heightmap.r16").read_bytes(), dtype="<u2").reshape(127, 127)
    heights = decode(raw)
    # UE image: row = east (DayZ x index), column = north (DayZ z index).
    for east_i, north_i in [(0, 0), (126, 0), (0, 126), (60, 3), (126, 126)]:
        src_col = manifest.window_cells[0] - 100 + east_i
        src_row = manifest.window_cells[1] - 40 + north_i
        assert heights[east_i, north_i] == pytest.approx(elevation[src_row, src_col], abs=0.02)
    # Moving east (image row) changes the 0.25 m/col term; moving north (image col) the 1 m/row term.
    assert heights[1, 0] - heights[0, 0] == pytest.approx(0.25, abs=0.02)
    assert heights[0, 1] - heights[0, 0] == pytest.approx(1.0, abs=0.02)


def test_placement_comes_from_crop_not_preset_bbox(tmp_path):
    terrain, _ = make_terrain(tmp_path)
    output = tmp_path / "landscape"
    landscape.run_landscape(terrain, output, size=127, center=[170 * CELL, 105 * CELL])
    manifest = json.loads((output / "landscape_manifest.json").read_text(encoding="utf-8"))
    x_east, z_north = manifest["origin_dayz_m"]
    # UE X = north, UE Y = east, in cm; actor Z is the configured offset.
    assert manifest["location_ue_cm"] == pytest.approx(
        [z_north * 100.0, x_east * 100.0, coord_config.LANDSCAPE_ORIGIN_OFFSET_Z]
    )
    assert manifest["scale_ue"] == pytest.approx([750.0, 750.0, coord_config.LANDSCAPE_Z_SCALE])
    # The window centre sits at the middle vertex of the landscape in UE space.
    mid = 63 * 750.0
    assert manifest["center_ue_cm"][0] == pytest.approx(manifest["location_ue_cm"][0] + mid)
    assert manifest["center_ue_cm"][1] == pytest.approx(manifest["location_ue_cm"][1] + mid)


def test_rejects_invalid_size_and_small_crop_with_suggested_bbox(tmp_path):
    terrain, _ = make_terrain(tmp_path)
    with pytest.raises(ValueError, match="valid Landscape vertex count"):
        landscape.run_landscape(terrain, tmp_path / "out", size=128)
    with pytest.raises(ValueError, match=r"re-export it with 'heightmap --bbox"):
        landscape.run_landscape(terrain, tmp_path / "out", size=253)
    with pytest.raises(ValueError, match="cannot hold"):
        landscape.run_landscape(terrain, tmp_path / "out", size=127, center=[0.0, 0.0])


def test_rejects_out_of_range_elevation(tmp_path):
    terrain, elevation = make_terrain(tmp_path)
    elevation[60, 60] = 900.0
    np.save(terrain / "heightmap.npy", elevation)
    with pytest.raises(ValueError, match="outside the encodable range"):
        landscape.run_landscape(terrain, tmp_path / "out", size=127)


def test_cache_dry_run_and_foreign_output_guard(tmp_path):
    terrain, _ = make_terrain(tmp_path)
    output = tmp_path / "landscape"
    dry = landscape.run_landscape(terrain, output, size=127, dry_run=True)
    assert dry["dry_run"] is True and not output.exists()
    assert landscape.run_landscape(terrain, output, size=127)["skipped"] is False
    assert landscape.run_landscape(terrain, output, size=127)["skipped"] is True
    assert landscape.run_landscape(terrain, output, size=127, force=True)["skipped"] is False

    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "notes.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized output"):
        landscape.run_landscape(terrain, foreign, size=127)


def test_cli_tile_center_and_dry_run(tmp_path, capsys):
    terrain, _ = make_terrain(tmp_path)
    tiles = tmp_path / "tiles.json"
    tiles.write_text(
        json.dumps({"mid": {"bbox": [160 * CELL, 100 * CELL, 180 * CELL, 110 * CELL]}}),
        encoding="utf-8",
    )
    exit_code = extract.main(
        [
            "landscape",
            "--terrain-dir", str(terrain),
            "--output", str(tmp_path / "out"),
            "--size", "127",
            "--tile", "mid",
            "--tiles-file", str(tiles),
            "--dry-run",
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "landscape"
    assert report["center_dayz_m"] == [170 * CELL, 105 * CELL]
    assert not (tmp_path / "out").exists()
