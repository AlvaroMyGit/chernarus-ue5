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
import ground_cli


TILE_SIZE = 8
GRID_SIZE = 4
FULL_SIZE = TILE_SIZE * GRID_SIZE


def fake_command(script: Path) -> str:
    parts = [sys.executable, str(script)]
    return shlex.join(parts) if os.name != "nt" else subprocess.list2cmdline(parts)


def make_fake_converter(tmp_path: Path, monkeypatch) -> tuple[str, Path]:
    script = tmp_path / "fake_imagetopaa.py"
    script.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path
            from PIL import Image

            source = Path(sys.argv[-2])
            destination = Path(sys.argv[-1])
            log = Path(os.environ["GROUND_FAKE_LOG"])
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            if os.environ.get("GROUND_FAKE_FAIL") == source.name:
                raise SystemExit(7)
            if os.environ.get("GROUND_FAKE_INVALID") == source.name:
                destination.write_bytes(b"not a png")
                raise SystemExit(0)
            with Image.open(source) as image:
                image.save(destination, format="PNG")
            """
        ),
        encoding="utf-8",
    )
    log = tmp_path / "converter.log"
    monkeypatch.setenv("GROUND_FAKE_LOG", str(log))
    monkeypatch.delenv("GROUND_FAKE_FAIL", raising=False)
    monkeypatch.delenv("GROUND_FAKE_INVALID", raising=False)
    return fake_command(script), log


def smooth_image(size: int) -> Image.Image:
    x = np.arange(size, dtype=np.float32)[None, :]
    y = np.arange(size, dtype=np.float32)[:, None]
    denominator = max(size - 1, 1)
    red = np.broadcast_to(x * 255.0 / denominator, (size, size))
    green = np.broadcast_to(y * 255.0 / denominator, (size, size))
    blue = (x + y) * 255.0 / (2.0 * denominator)
    pixels = np.stack((red, green, blue), axis=-1).astype(np.uint8)
    return Image.fromarray(pixels)


def make_grid(
    root: Path,
    *,
    orientation: str = "none",
    noise: bool = False,
    colours: bool = False,
) -> Path:
    layers = root / "layers"
    layers.mkdir(parents=True)
    if noise:
        rng = np.random.default_rng(9182)
        picture = None
    else:
        rng = None
        picture = smooth_image(FULL_SIZE)
    for column in range(GRID_SIZE):
        for row in range(GRID_SIZE):
            if noise:
                colour = tuple(int(value) for value in rng.integers(0, 256, 3))
                tile = Image.new("RGB", (TILE_SIZE, TILE_SIZE), colour)
            elif colours:
                colour = (240, 10, 20) if (column, row) == (2, 1) else (
                    20 + column * 10,
                    30 + row * 10,
                    40 + column + row,
                )
                tile = Image.new("RGB", (TILE_SIZE, TILE_SIZE), colour)
            else:
                tile = picture.crop(
                    (
                        column * TILE_SIZE,
                        row * TILE_SIZE,
                        (column + 1) * TILE_SIZE,
                        (row + 1) * TILE_SIZE,
                    )
                )
            stored = ground.apply_orientation(tile, orientation)
            name = ground._tile_name("satellite", column, row) + ".paa"
            stored.save(layers / name, format="PNG")
            stored.close()
            tile.close()
    (layers / "unrelated.txt").write_text("ignored", encoding="utf-8")
    return layers


def run_grid(
    layers: Path,
    out: Path,
    command: str,
    **kwargs,
) -> dict:
    options = {
        "orientation": "none",
        "jobs": 1,
        "tile_size": TILE_SIZE,
        "grid_size": GRID_SIZE,
        "max_seam_ratio": 1000000.0,
    }
    options.update(kwargs)
    return ground.run_mosaic(layers, out, command, **options)


def manifest(out: Path) -> dict:
    return json.loads((out / ground.MANIFEST_FILENAME).read_text(encoding="utf-8"))


def test_tiny_grid_placement_rgb_outputs_and_downscales(tmp_path, monkeypatch):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path, colours=True)
    out = tmp_path / "out"
    report = run_grid(layers, out, command)
    assert report["exit_code"] == 0
    assert report["outputs"] == [
        "ground_color_32.png",
        "ground_color_16.png",
        "ground_color_8.png",
    ]
    with Image.open(out / "ground_color_32.png") as image:
        assert image.mode == "RGB"
        assert image.size == (FULL_SIZE, FULL_SIZE)
        assert image.getpixel((2 * TILE_SIZE + 3, 1 * TILE_SIZE + 4)) == (240, 10, 20)
        assert image.getpixel((1 * TILE_SIZE + 3, 2 * TILE_SIZE + 4)) != (240, 10, 20)
    for filename, size in (("ground_color_16.png", 16), ("ground_color_8.png", 8)):
        with Image.open(out / filename) as image:
            assert image.mode == "RGB"
            assert image.size == (size, size)
    payload = manifest(out)
    assert payload["tile_size_px"] == TILE_SIZE
    assert payload["tile_grid"] == [GRID_SIZE, GRID_SIZE]
    assert payload["world_extent_m"] == GRID_SIZE * 480
    assert payload["orientation_statement"] == ground.ORIENTATION_STATEMENT
    assert payload["resampling"] == "box"
    assert len(payload["tiles"]) == GRID_SIZE * GRID_SIZE


def test_missing_and_duplicate_tiles_name_the_tile(tmp_path):
    layers = make_grid(tmp_path)
    (layers / "s_002_001_lco.paa").unlink()
    with pytest.raises(ValueError, match="s_002_001_lco"):
        ground.discover_tiles(layers, grid_size=GRID_SIZE)

    duplicate_root = tmp_path / "duplicate"
    duplicate_layers = make_grid(duplicate_root)
    original = duplicate_layers / "s_002_001_lco.paa"
    nested = duplicate_layers / "nested"
    nested.mkdir()
    (nested / "S_002_001_LCO.PAA").write_bytes(original.read_bytes())
    with pytest.raises(ValueError, match="duplicate.*s_002_001_lco"):
        ground.discover_tiles(duplicate_layers, grid_size=GRID_SIZE)


def test_failed_conversion_records_tile_and_writes_no_mosaic(tmp_path, monkeypatch):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    monkeypatch.setenv("GROUND_FAKE_FAIL", "s_001_001_lco.paa")
    out = tmp_path / "out"
    report = run_grid(layers, out, command)
    assert report["exit_code"] == 1
    assert report["failures"]
    for filename in ground.output_filenames(FULL_SIZE):
        assert not (out / filename).exists()
    payload = manifest(out)
    assert payload["status"] == "failed"
    failed = [entry for entry in payload["tiles"] if entry["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["tile"] == "s_001_001_lco"
    assert failed[0]["message"]
    ground.GroundManifest.model_validate(payload)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "ground_manifest.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(payload, schema)


def test_cache_reuses_valid_tiles_and_reconverts_a_broken_png(tmp_path, monkeypatch):
    command, log = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    out = tmp_path / "out"
    first = run_grid(layers, out, command)
    assert first["to_convert"] == GRID_SIZE * GRID_SIZE
    assert len(log.read_text(encoding="utf-8").splitlines()) == GRID_SIZE * GRID_SIZE

    second = run_grid(layers, out, command)
    assert second["cached"] == GRID_SIZE * GRID_SIZE
    assert second["to_convert"] == 0
    assert len(log.read_text(encoding="utf-8").splitlines()) == GRID_SIZE * GRID_SIZE

    broken = out / "tiles" / "s_000_000_lco.png"
    broken.write_bytes(b"broken")
    third = run_grid(layers, out, command)
    assert third["cached"] == GRID_SIZE * GRID_SIZE - 1
    assert third["to_convert"] == 1
    assert len(log.read_text(encoding="utf-8").splitlines()) == GRID_SIZE * GRID_SIZE + 1
    assert ground.valid_tile_png(broken, TILE_SIZE)


@pytest.mark.parametrize("orientation", ground.ORIENTATIONS)
def test_auto_selects_each_flipped_orientation(tmp_path, monkeypatch, orientation):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path, orientation=orientation)
    out = tmp_path / "out"
    report = run_grid(layers, out, command, orientation="auto")
    assert report["exit_code"] == 0
    assert report["orientation"] == orientation
    payload = manifest(out)
    assert payload["orientation"] == orientation
    assert set(payload["orientation_scores"]) == set(ground.ORIENTATIONS)
    assert payload["orientation_requested"] == "auto"


def test_smooth_seams_are_near_one_and_noise_is_refused(tmp_path, monkeypatch):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    smooth_layers = make_grid(tmp_path / "smooth")
    smooth_out = tmp_path / "smooth-out"
    smooth = run_grid(smooth_layers, smooth_out, command, orientation="auto", max_seam_ratio=1.6)
    assert smooth["exit_code"] == 0
    smooth_score = manifest(smooth_out)["seam_check"]["full_score"]
    assert 0 <= smooth_score < 1.6

    noise_layers = make_grid(tmp_path / "noise", noise=True)
    noise_out = tmp_path / "noise-out"
    noise = run_grid(noise_layers, noise_out, command, orientation="auto", max_seam_ratio=1.0)
    assert noise["exit_code"] == 1
    assert not (noise_out / "ground_color_32.png").exists()
    noise_payload = manifest(noise_out)
    assert noise_payload["status"] == "failed"
    assert noise_payload["seam_check"]["full_score"] > smooth_score
    assert noise_payload["seam_check"]["worst"]


def test_manifest_validates_and_is_byte_identical_on_cache_hit(tmp_path, monkeypatch):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    out = tmp_path / "out"
    first = run_grid(layers, out, command)
    assert first["exit_code"] == 0
    path = out / ground.MANIFEST_FILENAME
    first_bytes = path.read_bytes()
    payload = json.loads(first_bytes)
    ground.GroundManifest.model_validate(payload)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "ground_manifest.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(payload, schema)

    second = run_grid(layers, out, command)
    assert second["cached"] == GRID_SIZE * GRID_SIZE
    assert path.read_bytes() == first_bytes


def test_dry_run_validates_and_writes_nothing(tmp_path, monkeypatch):
    command, log = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    out = tmp_path / "dry-output"
    report = run_grid(layers, out, command, dry_run=True)
    assert report["exit_code"] == 0
    assert report["dry_run"] is True
    assert report["to_convert"] == GRID_SIZE * GRID_SIZE
    assert len(report["commands"]) == GRID_SIZE * GRID_SIZE
    assert not out.exists()
    assert not log.exists()


def test_output_path_escape_and_unrelated_file_are_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        ground.checked_output_path(tmp_path / "out", "../escape.png")

    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    keep = foreign / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized"):
        run_grid(layers, foreign, command)
    assert keep.read_text(encoding="utf-8") == "keep"
    assert not (foreign / ground.MANIFEST_FILENAME).exists()

    foreign_output = tmp_path / "foreign-output"
    foreign_output.mkdir()
    existing = foreign_output / "ground_color_32.png"
    existing.write_bytes(b"not ours")
    with pytest.raises(ValueError, match="unrecognized"):
        run_grid(layers, foreign_output, command)
    assert existing.read_bytes() == b"not ours"


def test_mask_names_are_wired_but_satellite_files_are_ignored(tmp_path):
    layers = tmp_path / "layers"
    layers.mkdir()
    for column in range(GRID_SIZE):
        for row in range(GRID_SIZE):
            name = ground._tile_name("mask", column, row) + ".paa"
            (layers / name).write_bytes(b"synthetic")
    tiles = ground.discover_tiles(layers, kind="mask", grid_size=GRID_SIZE)
    assert len(tiles) == GRID_SIZE * GRID_SIZE
    assert all(tile.name.startswith("m_") for tile in tiles)
    with pytest.raises(ValueError, match="missing satellite"):
        ground.discover_tiles(layers, kind="satellite", grid_size=GRID_SIZE)


def test_cli_help_and_invalid_jobs(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as help_exit:
        ground_cli.main(["--help"])
    assert help_exit.value.code == 0
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path)
    exit_code = ground_cli.main(
        [
            "mosaic",
            "--layers-dir",
            str(layers),
            "--out-dir",
            str(tmp_path / "cli-out"),
            "--imagetopaa-cmd",
            command,
            "--tile-size",
            str(TILE_SIZE),
            "--grid-size",
            str(GRID_SIZE),
            "--jobs",
            "0",
            "--dry-run",
        ]
    )
    assert exit_code == 2
    assert "jobs" in capsys.readouterr().err


def test_the_default_seam_limit_separates_the_measured_scores():
    # Measured on the island (margin cut): the right orientation scores 1.19, the wrong ones 2.22 and more.
    assert 1.2 < ground.DEFAULT_MAX_SEAM_RATIO < 2.22
    args = ground_cli.build_parser().parse_args(
        ["mosaic", "--layers-dir", "a", "--out-dir", "b", "--imagetopaa-cmd", "c"]
    )
    assert args.max_seam_ratio == ground.DEFAULT_MAX_SEAM_RATIO


def test_tile_margin_is_cut_so_neighbouring_tiles_continue_each_other(tmp_path, monkeypatch):
    # Real tiles repeat a margin of their neighbours on all four sides (measured on the island: 16 px of 512).
    # Here: 8 px tiles with a 2 px margin, so each tile keeps its own 4 x 4 pixels of a 16 x 16 world.
    margin, kept, grid = 2, TILE_SIZE - 4, GRID_SIZE
    world_size = kept * grid
    rng = np.random.default_rng(4242)
    world = rng.integers(0, 256, (world_size + 2 * margin, world_size + 2 * margin, 3), dtype=np.uint8)
    layers = tmp_path / "layers"
    layers.mkdir()
    for column in range(grid):
        for row in range(grid):
            block = world[row * kept : row * kept + TILE_SIZE, column * kept : column * kept + TILE_SIZE]
            Image.fromarray(block, "RGB").save(
                layers / (ground._tile_name("satellite", column, row) + ".paa"), format="PNG"
            )
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    out = tmp_path / "out"
    report = run_grid(layers, out, command, tile_margin=margin)
    assert report["exit_code"] == 0
    names = [item["file"] for item in manifest(out)["outputs"]]
    assert names == [f"ground_color_{world_size}.png", f"ground_color_{world_size // 2}.png",
                     f"ground_color_{world_size // 4}.png"]
    assert manifest(out)["tile_margin_px"] == margin
    with Image.open(out / names[0]) as mosaic:
        assert mosaic.size == (world_size, world_size)
        assert np.array_equal(np.asarray(mosaic), world[margin:-margin, margin:-margin])


def test_a_margin_that_eats_the_tile_is_refused(tmp_path, monkeypatch):
    command, _ = make_fake_converter(tmp_path, monkeypatch)
    layers = make_grid(tmp_path / "grid")
    try:
        run_grid(layers, tmp_path / "out", command, tile_margin=4)
    except ValueError as error:
        assert "margin" in str(error)
    else:
        raise AssertionError("a margin of half the tile or more must be refused")


def test_resample_makes_a_power_of_two_and_refuses_other_sizes(tmp_path):
    source = tmp_path / "in.png"
    Image.new("RGB", (48, 48), (10, 200, 30)).save(source)
    report = ground.run_resample(source, tmp_path / "out.png", 32)
    assert report["input_size"] == 48 and report["output_size"] == 32
    with Image.open(tmp_path / "out.png") as result:
        assert result.size == (32, 32)
        assert result.getpixel((5, 5)) == (10, 200, 30)
    for bad in (48, 1, 0):
        try:
            ground.run_resample(source, tmp_path / "bad.png", bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"size {bad} must be refused")
    try:
        ground.run_resample(source, tmp_path / "out.png", 32)
    except ValueError as error:
        assert "--force" in str(error)
    else:
        raise AssertionError("an existing output needs --force")


def test_direct_call_uses_the_real_margin_for_real_tiles_and_none_otherwise():
    import inspect

    assert inspect.signature(ground.run_mosaic).parameters["tile_margin"].default is None
    manifest_fields = ground.GroundManifest.model_fields
    assert manifest_fields["tile_margin_px"].default == 0
    assert ground.REAL_TILE_MARGIN == 16 and ground.REAL_TILE_SIZE == 512
