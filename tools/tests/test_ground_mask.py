import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import jsonschema
import numpy as np
import pytest
from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1]
GROUND_DIR = TOOLS_DIR / "06_ground"
MATERIALS_DIR = TOOLS_DIR / "05_materials"
sys.path.insert(0, str(GROUND_DIR))
sys.path.insert(0, str(MATERIALS_DIR))

import ground


def fake_command(script: Path) -> str:
    parts = [sys.executable, str(script)]
    return shlex.join(parts) if os.name != "nt" else subprocess.list2cmdline(parts)


def make_fake_converter(tmp_path: Path, monkeypatch) -> tuple[str, Path]:
    script = tmp_path / "fake_mask_converter.py"
    script.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path
            from PIL import Image

            source = Path(sys.argv[-2])
            destination = Path(sys.argv[-1])
            log = Path(os.environ["FAKE_MASK_LOG"])
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            with Image.open(source) as image:
                image.save(destination, format="PNG")
            """
        ),
        encoding="utf-8",
    )
    log = tmp_path / "mask-converter.log"
    monkeypatch.setenv("FAKE_MASK_LOG", str(log))
    return fake_command(script), log


def make_mask_grid(root: Path) -> np.ndarray:
    layers = root / "masks"
    layers.mkdir(parents=True)
    full = np.empty((8, 8, 4), dtype=np.uint8)
    bases = (4, 8, 12, 16)
    for row in range(8):
        for column in range(8):
            full[row, column] = [
                base + 8 * column + 16 * row for base in bases
            ]
    for column in range(2):
        for row in range(2):
            tile = full[
                row * 4 : (row + 1) * 4,
                column * 4 : (column + 1) * 4,
            ]
            name = ground._tile_name("mask", column, row) + ".paa"
            Image.fromarray(np.ascontiguousarray(tile), mode="RGBA").save(
                layers / name, format="PNG"
            )
    return full


def box_mean(array: np.ndarray, factor: int) -> np.ndarray:
    height, width, channels = array.shape
    return array.reshape(
        height // factor, factor, width // factor, factor, channels
    ).sum(axis=(1, 3)) // (factor * factor)


def run_mask(layers: Path, out: Path, command: str, **kwargs):
    options = {
        "kind": "mask",
        "orientation": "none",
        "jobs": 1,
        "tile_size": 4,
        "grid_size": 2,
    }
    options.update(kwargs)
    return ground.run_mosaic(layers, out, command, **options)


def test_mask_rgba_channels_downscale_and_repeat(tmp_path, monkeypatch):
    command, _log = make_fake_converter(tmp_path, monkeypatch)
    full = make_mask_grid(tmp_path)
    out = tmp_path / "out"
    report = run_mask(tmp_path / "masks", out, command)
    assert report["exit_code"] == 0
    assert report["outputs"] == [
        "ground_mask_8.png",
        "ground_mask_4.png",
        "ground_mask_2.png",
    ]
    with Image.open(out / "ground_mask_8.png") as image:
        assert image.mode == "RGBA"
        assert np.array_equal(np.asarray(image), full)
    with Image.open(out / "ground_mask_4.png") as image:
        assert image.mode == "RGBA"
        assert np.array_equal(np.asarray(image), box_mean(full, 2))
    with Image.open(out / "ground_mask_2.png") as image:
        assert image.mode == "RGBA"
        assert np.array_equal(np.asarray(image), box_mean(box_mean(full, 2), 2))
    raw_payload = json.loads(
        (out / ground.MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    payload = ground.GroundManifest.model_validate(raw_payload)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "ground_manifest.schema.json").read_text(
            encoding="utf-8"
        )
    )
    jsonschema.validate(raw_payload, schema)
    assert payload.kind == "mask"
    assert payload.channels == "rgba_unmodified"
    assert payload.seam_check is None
    filenames = [*report["outputs"], ground.MANIFEST_FILENAME]
    first = {name: (out / name).read_bytes() for name in filenames}
    second = run_mask(tmp_path / "masks", out, command)
    assert second["cached"] == 4
    assert second["to_convert"] == 0
    assert {name: (out / name).read_bytes() for name in filenames} == first


def test_mask_refuses_auto_and_dry_run_writes_nothing(tmp_path, monkeypatch):
    command, log = make_fake_converter(tmp_path, monkeypatch)
    make_mask_grid(tmp_path)
    with pytest.raises(ValueError, match="explicit orientation"):
        run_mask(
            tmp_path / "masks",
            tmp_path / "auto-out",
            command,
            orientation="auto",
            dry_run=True,
        )
    assert not (tmp_path / "auto-out").exists()
    out = tmp_path / "dry-out"
    report = run_mask(tmp_path / "masks", out, command, dry_run=True)
    assert report["dry_run"] is True
    assert not out.exists()
    assert not log.exists()
