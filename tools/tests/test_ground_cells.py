import json
import sys
from pathlib import Path

import jsonschema
import numpy as np
from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1]
GROUND_DIR = TOOLS_DIR / "06_ground"
MATERIALS_DIR = TOOLS_DIR / "05_materials"
sys.path.insert(0, str(GROUND_DIR))
sys.path.insert(0, str(MATERIALS_DIR))

import ground_cells


def make_inputs(tmp_path: Path):
    names = [
        "",
        "dz\\synthetic\\p_001-002_l00_n.rvmat",
        "dz\\synthetic\\p_003-004_n_l01.rvmat",
        "dz\\synthetic\\p_005-006_l02.rvmat",
        "bad-name.rvmat",
    ]
    manifest = tmp_path / "terrain.json"
    manifest.write_text(json.dumps({"materials": names}), encoding="utf-8")
    grid = np.zeros((4, 4), dtype=np.uint16)
    grid[0, 0] = 1
    grid[3, 3] = 2
    grid[1, 2] = 3
    grid[2, 1] = 4
    grid[0, 3] = 99
    index = tmp_path / "material_index.npy"
    np.save(index, grid)
    return manifest, index, grid


def test_cells_orientation_layers_and_invalid_issues(tmp_path):
    manifest, index, source = make_inputs(tmp_path)
    out = tmp_path / "out"
    report = ground_cells.run_cells(
        manifest,
        index,
        out,
        grid_size=4,
        cell_size_m=60,
        a9_tile_grid=2,
        cells_per_tile=2,
    )
    assert report["exit_code"] == 0
    payload = json.loads((out / "cell_layers.json").read_text(encoding="utf-8"))
    assert payload["orientation"] == ground_cells.CELL_ORIENTATION
    assert payload["png_orientation"] == ground_cells.PNG_ORIENTATION
    assert payload["grid"][0][0] == 0
    assert payload["grid"][3][3] == 1
    assert payload["grid"][1][2] == 2
    assert payload["grid"][2][1] == -1
    assert payload["grid"][0][3] == -1
    assert payload["materials"][1]["layers"] == [None, "l01", None, None, None, None]
    assert payload["materials"][2]["layers"] == ["l02", None, None, None, None, None]
    reasons = {issue["reason"] for issue in payload["issues"]}
    assert {"empty", "unparsable", "index"} <= reasons
    # The known cell at south-up row 1, column 2 belongs to A9 tile (1, 1).
    row, column = 1, 2
    assert column // payload["cells_per_tile"] == 1
    assert payload["a9_tile_grid"] - 1 - row // payload["cells_per_tile"] == 1
    ground_cells.CellLayers.model_validate(payload)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "cell_layers.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(payload, schema)

    with Image.open(out / "cell_layers.png") as image:
        assert image.size == (4, 4)
        pixels = np.asarray(image)
        assert pixels[3, 0] == payload["grid"][0][0]
        assert pixels[0, 3] == payload["grid"][3][3]
        assert pixels[2, 2] == payload["grid"][1][2]
        assert pixels[1, 1] == 65535
        assert pixels[3, 3] == 65535
    assert source[0, 0] == 1  # the source array remains south-up


def test_cells_dry_run_writes_nothing(tmp_path):
    manifest, index, _source = make_inputs(tmp_path)
    out = tmp_path / "dry"
    report = ground_cells.run_cells(
        manifest,
        index,
        out,
        grid_size=4,
        a9_tile_grid=2,
        cells_per_tile=2,
        dry_run=True,
    )
    assert report["dry_run"] is True
    assert not out.exists()
