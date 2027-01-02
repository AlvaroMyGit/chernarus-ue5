import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import jsonschema

TOOLS_DIR = Path(__file__).resolve().parents[1]
GROUND_DIR = TOOLS_DIR / "06_ground"
MATERIALS_DIR = TOOLS_DIR / "05_materials"
sys.path.insert(0, str(GROUND_DIR))
sys.path.insert(0, str(MATERIALS_DIR))

import ground_layers


def fake_command(script: Path) -> str:
    parts = [sys.executable, str(script)]
    return shlex.join(parts) if os.name != "nt" else subprocess.list2cmdline(parts)


def rvmat_text(colour: str, normal: str) -> str:
    return textwrap.dedent(
        r'''
        PixelShaderID="Synthetic";
        class Stage0 { texture=""; };
        class Stage1 { texture=""; };
        class Stage2 { texture=""; };
        class Stage3 {
            texture="NORMAL";
            class uvTransform {
                aside={2, 0, 0};
                up={0, 3, 0};
                pos={0.5, 0.25, 0};
            };
        };
        class Stage4 {
            texture="COLOUR";
            class uvTransform {
                aside={2, 0, 0};
                up={0, 3, 0};
                pos={0.5, 0.25, 0};
            };
        };
        '''
    ).replace("NORMAL", normal).replace("COLOUR", colour)


def make_tools(tmp_path: Path, monkeypatch, materials: dict[str, str], textures: list[str]):
    layers = tmp_path / "materials"
    surfaces = tmp_path / "surfaces"
    layers.mkdir()
    surfaces.mkdir()
    mapping = {}
    for name, text in materials.items():
        (layers / name).write_bytes(b"synthetic rvmat")
        mapping[name] = text
    for name in textures:
        (surfaces / name).write_bytes(b"synthetic texture")
    mapping_path = tmp_path / "texts.json"
    mapping_path.write_text(json.dumps(mapping), encoding="utf-8")

    cfg_script = tmp_path / "fake_cfg.py"
    cfg_script.write_text(
        textwrap.dedent(
            """
            import json
            import os
            import sys
            from pathlib import Path

            source = Path(sys.argv[-1])
            destination = Path(sys.argv[sys.argv.index("-dst") + 1])
            log = Path(os.environ["FAKE_LAYER_CFG_LOG"])
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            mapping = json.loads(Path(os.environ["FAKE_LAYER_TEXTS"]).read_text())
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(mapping[source.name], encoding="utf-8")
            """
        ),
        encoding="utf-8",
    )
    image_script = tmp_path / "fake_image.py"
    image_script.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path
            from PIL import Image

            source = Path(sys.argv[-2])
            destination = Path(sys.argv[-1])
            log = Path(os.environ["FAKE_LAYER_IMAGE_LOG"])
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            destination.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (4, 6), (10, 20, 30)).save(destination, format="PNG")
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_LAYER_TEXTS", str(mapping_path))
    monkeypatch.setenv("FAKE_LAYER_CFG_LOG", str(tmp_path / "cfg.log"))
    monkeypatch.setenv("FAKE_LAYER_IMAGE_LOG", str(tmp_path / "image.log"))
    return layers, surfaces, fake_command(cfg_script), fake_command(image_script)


def run_setup(setup, out: Path, **kwargs):
    layers, surfaces, cfg, image = setup
    options = {"jobs": 1}
    options.update(kwargs)
    return ground_layers.run_layers(
        unpacked_surfaces=surfaces,
        layers_dir=layers,
        out_dir=out,
        imagetopaa_cmd=image,
        cfgconvert_cmd=cfg,
        **options,
    )


def test_layer_table_agreement_tiling_and_cache(tmp_path, monkeypatch):
    colour = "dz\\synthetic\\cp_alpha_ca.paa"
    normal = "dz\\synthetic\\cp_alpha_nopx.paa"
    setup = make_tools(
        tmp_path,
        monkeypatch,
        {
            "p_001-002_l00_n.rvmat": rvmat_text(colour, normal),
            "p_003-004_l00_n.rvmat": rvmat_text(colour, normal).replace(
                "class uvTransform", "uvTransform"
            ),
        },
        ["cp_alpha_ca.paa", "cp_alpha_nopx.paa"],
    )
    out = tmp_path / "out"
    report = run_setup(setup, out)
    assert report["exit_code"] == 0
    payload = json.loads((out / "ground_layers.json").read_text(encoding="utf-8"))
    assert payload["status"] == "ok"
    assert payload["counts"]["materials"] == 2
    assert payload["counts"]["decoded"] == 2
    assert len(payload["layers"]) == 1
    entry = payload["layers"][0]
    assert entry["id"] == "l00"
    assert entry["surface"] == "cp_alpha"
    assert entry["material_count"] == 2
    assert entry["tiling"] == {
        "aside": [2.0, 0.0, 0.0],
        "up": [0.0, 3.0, 0.0],
        "pos": [0.5, 0.25, 0.0],
    }
    assert entry["colour"]["width"] == 4
    assert entry["colour"]["height"] == 6
    assert len(entry["colour"]["sha256"]) == 64
    ground_layers.GroundLayers.model_validate(payload)
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "ground_layers.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(payload, schema)
    first_bytes = (out / "ground_layers.json").read_bytes()
    second = run_setup(setup, out)
    assert second["cached_rvmats"] == 2
    assert second["cached_textures"] == 2
    assert (out / "ground_layers.json").read_bytes() == first_bytes


def test_conflict_fails_after_writing_everything(tmp_path, monkeypatch):
    setup = make_tools(
        tmp_path,
        monkeypatch,
        {
            "p_001-002_l00_n.rvmat": rvmat_text(
                "dz\\synthetic\\cp_alpha_ca.paa", "dz\\synthetic\\cp_alpha_nopx.paa"
            ),
            "p_003-004_l00_n.rvmat": rvmat_text(
                "dz\\synthetic\\cp_beta_ca.paa", "dz\\synthetic\\cp_beta_nopx.paa"
            ),
        },
        [
            "cp_alpha_ca.paa",
            "cp_alpha_nopx.paa",
            "cp_beta_ca.paa",
            "cp_beta_nopx.paa",
        ],
    )
    out = tmp_path / "out"
    report = run_setup(setup, out)
    assert report["exit_code"] == 1
    payload = json.loads((out / "ground_layers.json").read_text(encoding="utf-8"))
    assert payload["status"] == "failed"
    assert payload["conflicts"][0]["layer"] == "l00"
    assert payload["conflicts"][0]["kind"] == "texture_pair"
    assert len(payload["conflicts"][0]["variants"]) == 2
    assert len(payload["layers"]) == 1
    assert (out / ground_layers.CACHE_FILENAME).is_file()
    assert len(list((out / "textures").rglob("*.png"))) == 4
    ground_layers.GroundLayers.model_validate(payload)


def test_missing_texture_is_listed_and_manifest_is_written(tmp_path, monkeypatch):
    setup = make_tools(
        tmp_path,
        monkeypatch,
        {
            "p_001-002_l00_n.rvmat": rvmat_text(
                "dz\\synthetic\\cp_missing_ca.paa",
                "dz\\synthetic\\cp_missing_nopx.paa",
            )
        },
        [],
    )
    out = tmp_path / "out"
    report = run_setup(setup, out)
    assert report["exit_code"] == 1
    payload = json.loads((out / "ground_layers.json").read_text(encoding="utf-8"))
    assert payload["status"] == "failed"
    assert len(payload["missing_files"]) == 2
    assert all(item["kind"] == "texture" for item in payload["missing_files"])
    assert payload["layers"][0]["colour"]["png"] is None
    ground_layers.GroundLayers.model_validate(payload)


def test_layers_dry_run_writes_nothing(tmp_path, monkeypatch):
    colour = "dz\\synthetic\\cp_alpha_ca.paa"
    normal = "dz\\synthetic\\cp_alpha_nopx.paa"
    setup = make_tools(
        tmp_path,
        monkeypatch,
        {"p_001-002_l00_n.rvmat": rvmat_text(colour, normal)},
        ["cp_alpha_ca.paa", "cp_alpha_nopx.paa"],
    )
    out = tmp_path / "dry"
    report = run_setup(setup, out, dry_run=True)
    assert report["dry_run"] is True
    assert len(report["commands"]) == 1
    assert not out.exists()


def test_tiling_is_read_from_the_texgen_class_a_stage_points_to():
    # In the decoded ground materials the uvTransform is not inside the stage: the stage carries
    # texGen = n and the transform is in the top-level class TexGen<n> (invented numbers here).
    text = textwrap.dedent(
        r'''
        PixelShaderID="Synthetic";
        class Stage0 { texture=""; texGen=3; };
        class Stage1 { texture=""; texGen=4; };
        class Stage2 { texture=""; texGen=0; };
        class Stage3 { texture="a\x_nopx.paa"; texGen=1; };
        class Stage4 { texture="a\x_ca.paa"; texGen=2; };
        class TexGen1 {
            uvSource="tex";
            class uvTransform { aside={7, 0, 0}; up={0, 7, 0}; dir={0, 0, 7}; pos={0, 0, 0}; };
        };
        class TexGen2 {
            uvSource="tex";
            class uvTransform { aside={7, 0, 0}; up={0, 7, 0}; dir={0, 0, 7}; pos={0, 0, 0}; };
        };
        '''
    )
    ids, pairs = ground_layers.parse_material_text("p_000-000_l01.rvmat", text)
    assert ids[0] == "l01" and ids[1:] == [None, None, None, None, None]
    assert pairs[0].tiling.aside == [7.0, 0.0, 0.0]
    assert pairs[0].tiling.up == [0.0, 7.0, 0.0]
    assert pairs[0].colour.endswith("x_ca.paa") and pairs[0].normal.endswith("x_nopx.paa")


def test_six_layer_positions_and_any_texgen_casing():
    lines = [
        "PixelShaderID=\"Synthetic\";",
        "class Stage0 { texture=\"\"; texGen=3; };",
        "class Stage1 { texture=\"\"; texGen=4; };",
        "class Stage2 { texture=\"\"; texGen=0; };",
    ]
    for position in range(6):
        lines.append(f'class Stage{3 + 2 * position} {{ texture="a\\s{position}_nopx.paa"; texGen=1; }};')
        lines.append(f'class Stage{4 + 2 * position} {{ texture="a\\s{position}_ca.paa"; texGen=2; }};')
    for number in (1, 2):
        lines.append(
            f"class texgen{number} {{ class uvTransform {{ aside={{4, 0, 0}}; up={{0, 4, 0}}; dir={{0, 0, 4}}; pos={{0, 0, 0}}; }}; }};"
        )
    ids, pairs = ground_layers.parse_material_text(
        "p_000-000_l00_l01_l02_l03_l04_l05.rvmat", "\n".join(lines)
    )
    assert ids == ["l00", "l01", "l02", "l03", "l04", "l05"]
    assert pairs[5].colour.endswith("s5_ca.paa") and pairs[5].normal.endswith("s5_nopx.paa")
    assert pairs[5].tiling.aside == [4.0, 0.0, 0.0]
