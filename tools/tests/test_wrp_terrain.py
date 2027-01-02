import json
import struct
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import extract
import wrp_terrain
from models import TerrainManifest
from transform import config as coord_config


class FakeWorld:
    version = 32
    world_size = 40.0
    cell_size = 10.0
    layer_cell_size = 20.0
    map_x = 4
    map_y = 4
    layer_x = 2
    layer_y = 2
    elevation = np.arange(16, dtype=np.float32).reshape(4, 4) * 10
    enfi = type("Enfi", (), {"grid": np.arange(16, dtype=np.uint8).reshape(4, 4)})()
    material_index = np.array([[1, 2], [3, 4]], dtype=np.uint16)
    geography = np.array([[5, 6], [7, 8]], dtype=np.uint16)
    sound_map = np.array([[9, 10], [11, 12]], dtype=np.uint8)
    materials = ["", "grass.rvmat", "rock.rvmat"]


class FakeWrp:
    @classmethod
    def load(cls, path, **kwargs):
        assert kwargs["want_objects"] is False
        assert kwargs["want_roads"] is False
        assert kwargs["want_mapinfo"] is False
        return FakeWorld()


def read_png(path):
    """Decode the filter-0 grayscale PNGs written by the extraction module."""
    data = path.read_bytes()
    assert data[:8] == wrp_terrain.PNG_SIGNATURE
    position = 8
    idat = b""
    width = height = bit_depth = None
    while position < len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        tag = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        if tag == b"IHDR":
            width, height, bit_depth = struct.unpack(">IIB", payload[:9])
        elif tag == b"IDAT":
            idat += payload
        position += length + 12
    channels_bytes = 2 if bit_depth == 16 else 1
    stride = width * channels_bytes
    raw = zlib.decompress(idat)
    rows = []
    for row in range(height):
        start = row * (stride + 1)
        assert raw[start] == 0
        rows.append(raw[start + 1 : start + 1 + stride])
    dtype = ">u2" if bit_depth == 16 else np.uint8
    return np.frombuffer(b"".join(rows), dtype=dtype).reshape(height, width).astype(np.uint16)


def test_crop_grid_uses_overlapping_cells():
    array = np.arange(16).reshape(4, 4)
    crop, bbox = wrp_terrain.crop_grid(array, [10, 10, 30, 30], 10, 40, 40)
    assert crop.tolist() == [[5, 6], [9, 10]]
    assert bbox == [10, 10, 30, 30]
    with pytest.raises(ValueError, match="outside"):
        wrp_terrain.crop_grid(array, [0, 0, 100, 100], 10, 40, 40)


def test_terrain_export_validates_manifest_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(wrp_terrain, "load_wrp_class", lambda _reader_path: FakeWrp)
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"test fixture")
    output = tmp_path / "terrain"
    bbox = [0, 0, 20, 20]
    report = wrp_terrain.run_wrp_terrain(
        source,
        output,
        bbox=bbox,
        tile_name="test_tile",
        tiles={"test_tile": {"bbox": bbox}},
    )
    assert report["tile"] == "test_tile"
    assert report["heightmap_shape"] == [2, 2]
    assert report["surface_index_shape"] == [2, 2]
    assert report["material_index_shape"] == [1, 1]

    manifest = json.loads((output / "terrain_manifest.json").read_text(encoding="utf-8"))
    TerrainManifest.model_validate(manifest)
    assert manifest["requested_bbox"] == bbox
    assert manifest["crop_bbox"] == [0, 0, 20, 20]
    assert manifest["heightmap"]["min_m"] == 0
    assert manifest["heightmap"]["max_m"] == 50
    # Fixed global encoding: independent of the crop's own min/max.
    assert manifest["schema_version"] == 2
    assert manifest["heightmap"]["png_scale_m"] == pytest.approx(250 / 12800)
    assert manifest["heightmap"]["png_min_m"] == pytest.approx(-640.0)
    assert manifest["heightmap"]["height_encoding"] == coord_config.HEIGHT_ENCODING_ID
    assert len(manifest["source_sha256"]) == 64
    np.testing.assert_array_equal(np.load(output / "heightmap.npy"), [[0, 10], [40, 50]])
    np.testing.assert_array_equal(np.load(output / "surface_index.npy"), [[0, 1], [4, 5]])
    np.testing.assert_array_equal(np.load(output / "material_index.npy"), [[1]])
    # value = 32768 + elevation_m * 51.2 (250 / 12800 m per step), rows flipped north-up
    assert read_png(output / "heightmap.png").tolist() == [[34816, 35328], [32768, 33280]]
    assert read_png(output / "surface_index.png").tolist() == [[4, 5], [0, 1]]
    assert read_png(output / "material_index.png").tolist() == [[1]]

    cached = wrp_terrain.run_wrp_terrain(
        source,
        output,
        bbox=bbox,
        tile_name="test_tile",
        tiles={"test_tile": {"bbox": bbox}},
    )
    assert cached["skipped"] is True


def test_encode_heights_is_global_and_rejects_out_of_range():
    low = wrp_terrain.encode_heights(np.array([[0.0, 2.5]], dtype=np.float32))
    high = wrp_terrain.encode_heights(np.array([[0.0, 100.0]], dtype=np.float32))
    assert low[0, 0] == high[0, 0] == 32768  # same value regardless of the crop's max
    assert low[0, 1] == 32768 + 128  # 2.5 m is exactly 128 steps of 250 / 12800 m
    assert wrp_terrain.encode_heights(np.array([[-640.0, 639.98046875]])).tolist() == [[0, 65535]]
    with pytest.raises(ValueError, match="outside the encodable range"):
        wrp_terrain.encode_heights(np.array([[700.0]]))
    with pytest.raises(ValueError, match="non-finite"):
        wrp_terrain.encode_heights(np.array([[np.nan]]))


def test_heightmap_reader_cli_dry_run(tmp_path, capsys):
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"test fixture")
    reader = tmp_path / "reader"
    reader.mkdir()
    output = tmp_path / "terrain"
    exit_code = extract.main(
        [
            "heightmap",
            "--wrp",
            str(source),
            "--output",
            str(output),
            "--reader-path",
            str(reader),
            "--bbox",
            "0",
            "0",
            "20",
            "20",
            "--sandbox",
            "--dry-run",
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "heightmap"
    assert report["tile"] == "1km_sandbox"
    assert report["dry_run"] is True
    assert not output.exists()


def test_heightmap_external_dry_run_is_preserved(tmp_path, capsys):
    source = tmp_path / "fake.wrp"
    source.write_bytes(b"test fixture")
    output = tmp_path / "terrain"
    exit_code = extract.main(
        [
            "heightmap",
            "--wrp",
            str(source),
            "--output",
            str(output),
            "--extractor-cmd",
            "wrp-tool {input} {output}",
            "--dry-run",
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "heightmap"
    assert report["dry_run"] is True
    assert not output.exists()
