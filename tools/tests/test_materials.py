import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import jsonschema
import pytest
from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1]
MATERIALS_DIR = TOOLS_DIR / "05_materials"
sys.path.insert(0, str(MATERIALS_DIR))

import material_common
import materials_cli
import pack_maps
import paa_convert
import texture_index
from material_common import source_png_path, validate_json_schema
from pack_maps import MappingDocument, SurveyEntry, SurveyStage
from pack_maps import decode_normal, pack_base_color, pack_orm
from rvmat_parse import parse_rvmat
from texture_index import ArchiveIndex, parse_slot_name, run_survey

BS = chr(92)
MODEL = "dz/test/near/model.p3d"


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def a3_model_row(model: str, status: str, slots: list[str]) -> dict:
    ok = status == "ok"
    return {
        "model": model,
        "status": status,
        "fbx": "fbx/dz/test/near/model.fbx" if ok else None,
        "message": None if ok else "synthetic failure",
        "lod": "Resolution 0" if ok else None,
        "objects_exported": 1 if ok else 0,
        "proxies_skipped": 0,
        "proxy_names": [],
        "bounding_center_dayz": [0.0, 0.0, 0.0] if ok else None,
        "vertex_count": 1 if ok else 0,
        "triangle_count": 1 if ok else 0,
        "bounds_ue_cm": {"min": [0, 0, 0], "max": [1, 1, 1]} if ok else None,
        "material_slots": slots,
        "source_size": 1,
        "source_sha256": "0" * 64,
        "tool_version": "1.1.1",
    }


def fake_command(script: Path) -> str:
    parts = [sys.executable, str(script)]
    return shlex.join(parts) if os.name != "nt" else subprocess.list2cmdline(parts)


def make_archive(root: Path, name: str, prefix: str, files: dict[str, bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.txt").write_text(f"prefix={prefix}\n", encoding="utf-8")
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    for relative, contents in files.items():
        path = folder.joinpath(*relative.replace(BS, "/").split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    return folder


RVMAT_TEXT = r'''
// synthetic rvmat text
PixelShaderID="Multi";
class Stage0 { texture="dz\test\near\wall_co.paa"; texGen="0"; };
class Stage1 { texture="dz\test\near\wall_nohq.paa"; texGen="1"; };
class Stage2 { texture="#(argb,8,8,3)color(0.5,0,1,1,DTSMDI)"; texGen="2"; };
class Stage3 { texGen="3"; };
class Stage4 { texture="dz\test\near\wall_smdi.paa"; texGen="4"; };
'''


def make_fake_tools(tmp_path: Path, monkeypatch) -> dict:
    cfg_script = tmp_path / "fake_cfgconvert.py"
    cfg_script.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            source = Path(args[-1])
            destination = Path(args[args.index("-dst") + 1])
            log = Path(os.environ["FAKE_CFG_LOG"])
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            if "fail" in source.name:
                raise SystemExit(7)
            if "empty" in source.name:
                raise SystemExit(0)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(os.environ["FAKE_RVMAT_TEXT"], encoding="utf-8")
            """
        ),
        encoding="utf-8",
    )
    image_script = tmp_path / "fake_imagetopaa.py"
    image_script.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path

            source = Path(sys.argv[-2])
            destination = Path(sys.argv[-1])
            log = Path(os.environ["FAKE_IMAGE_LOG"])
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(source.name + chr(10))
            if "fail" in source.name:
                raise SystemExit(7)
            if "empty" in source.name:
                raise SystemExit(0)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if "invalid" in source.name:
                destination.write_bytes(b"not a png")
                raise SystemExit(0)
            from PIL import Image
            Image.new("RGBA", (1, 1), (10, 20, 30, 40)).save(destination)
            if "nonzero_valid" in source.name:
                raise SystemExit(7)
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_CFG_LOG", str(tmp_path / "cfg.log"))
    monkeypatch.setenv("FAKE_IMAGE_LOG", str(tmp_path / "image.log"))
    monkeypatch.setenv("FAKE_RVMAT_TEXT", RVMAT_TEXT)
    return {
        "cfg": fake_command(cfg_script),
        "image": fake_command(image_script),
        "cfg_log": tmp_path / "cfg.log",
        "image_log": tmp_path / "image.log",
    }


def make_basic_tree(tmp_path: Path, monkeypatch) -> dict:
    tools = make_fake_tools(tmp_path, monkeypatch)
    root = tmp_path / "unpacked"
    prefix = BS.join(("DZ", "test")) + BS
    files = {
        "near/wall.rvmat": b"raP",
        "near/wall_co.paa": b"co",
        "near/wall_nohq.paa": b"no",
        "near/wall_smdi.paa": b"smdi",
    }
    archive = make_archive(root, "archive", prefix, files)
    model = BS.join(("dz", "test", "near", "model.p3d"))
    failed_model = BS.join(("dz", "test", "near", "failed.p3d"))
    empty_model = BS.join(("dz", "test", "near", "empty_slots.p3d"))
    no_material_model = BS.join(("dz", "test", "near", "no_material_only.p3d"))
    models_path = tmp_path / "models.json"
    write_json(
        models_path,
        {
            "schema_version": 1,
            "counts": {"ok": 3, "failed": 1, "missing": 0},
            "blender_version": "synthetic",
            "addon_version": None,
            "models": [
                a3_model_row(
                    model,
                    "ok",
                    [
                        "P3D: wall_co.paa :: wall.rvmat",
                        "P3D: no material.045",
                        "P3D: wall_co.paa",
                        "P3D: wall_co.paa :: missing.rvmat",
                    ],
                ),
                a3_model_row(
                    failed_model,
                    "failed",
                    ["P3D: wall_co.paa :: wall.rvmat"],
                ),
                a3_model_row(empty_model, "ok", []),
                a3_model_row(no_material_model, "ok", ["P3D: no material.045"]),
            ],
        },
    )
    return {
        **tools,
        "root": root,
        "archive": archive,
        "models": models_path,
        "model": model,
        "empty_model": empty_model,
        "no_material_model": no_material_model,
        "survey": tmp_path / "out" / "survey.json",
        "mapping": tmp_path / "mapping.json",
    }


def run_basic_survey(setup: dict, **kwargs):
    return run_survey(
        models_path=setup["models"],
        unpacked_root=setup["root"],
        output=setup["survey"],
        cfgconvert_cmd=setup["cfg"],
        **kwargs,
    )


def write_basic_mapping(path: Path) -> None:
    write_json(
        path,
        {
            "schema_version": 1,
            "shaders": {
                "Multi": {
                    "base_color": {"stage": 0},
                    "normal": {"stage": 1},
                    "specular": {"stage": 4},
                    "alpha": "cutout",
                    "two_sided": True,
                }
            },
        },
    )


def run_basic_convert(setup: dict, **kwargs):
    return pack_maps.run_convert(
        survey_path=setup["survey"],
        mapping_path=setup["mapping"],
        unpacked_root=setup["root"],
        out_dir=setup["survey"].parent,
        imagetopaa_cmd=setup["image"],
        **kwargs,
    )


def test_full_rvmat_path_selects_survey_model(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    models = texture_index.ModelsInput.model_validate_json(
        setup["models"].read_text(encoding="utf-8")
    )
    rows = [row for row in models.models if row.status == "ok"]
    selected = texture_index._select_models(
        rows,
        ["dz/test/near/wall.rvmat"],
        None,
        index=texture_index.ArchiveIndex(setup["root"]),
    )
    assert [row.model for row in selected] == [MODEL]
    run_basic_survey(setup, only=["dz/test/near/wall.rvmat"])
    survey = json.loads(setup["survey"].read_text())
    assert len(survey["rvmats"]) == 1
    assert survey["missing_rvmats"] == []
    assert survey["no_material"] == []
    assert survey["empty_slots"] == []


def test_invalid_shader_id_uses_sanitized_cache_identity(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    monkeypatch.setenv(
        "FAKE_RVMAT_TEXT",
        RVMAT_TEXT.replace('PixelShaderID="Multi"', 'PixelShaderID="/absolute"'),
    )
    run_basic_survey(setup)
    second = run_basic_survey(setup)
    assert second["cached"] == 1 and second["to_convert"] == 0
    survey = json.loads(setup["survey"].read_text())
    assert survey["rvmats"][0]["shader"] is None
    assert "invalid PixelShaderID" in survey["rvmats"][0]["notes"]


def test_full_path_only_does_not_select_same_named_siblings():
    entries = [
        texture_index.SurveyEntry(
            game_path=f"dz/{folder}/shared.rvmat",
            shader="Multi",
            stages=[],
            models=[f"dz/{folder}/model.p3d"],
        )
        for folder in ("a", "b")
    ]
    survey = texture_index.Survey(
        counts=texture_index._survey_counts(entries, []),
        cfgconvert_version="1",
        rvmats=entries,
        missing_rvmats=[],
        slot_issues=[],
        no_material=[],
        empty_slots=[],
    )
    selected, models = pack_maps._select_entries(
        survey, ["dz/a/model.p3d"], None
    )
    assert [entry.game_path for entry in selected] == ["dz/a/shared.rvmat"]
    assert models == {"dz/a/model.p3d"}
    rows = [
        texture_index.ModelRow(model=f"dz/{folder}/model.p3d", status="ok")
        for folder in ("a", "b")
    ]
    assert [
        row.model
        for row in texture_index._select_models(rows, ["dz/a/model.p3d"], None)
    ] == ["dz/a/model.p3d"]


def test_rvmat_parser_structures_procedural_nested_and_missing_shader():
    stages = [
        r'class Stage0 { texture="dz\test\near\wall_co.paa"; texGen="0"; custom="kept"; };',
        r'class Stage1 { texture="#(argb,8,8,3)color(0.5,0,1,1,DTSMDI)"; texGen="1"; };',
        r'class Stage2 { texGen="2"; };',
        r'class Stage3 { class Nested { value="nested"; }; unknown=42; texture="dz\test\near\wall_nohq.paa"; };',
    ]
    stages.extend(
        rf'class Stage{index} {{ texture="dz\test\near\texture{index}.paa"; }};'
        for index in range(4, 10)
    )
    parsed = parse_rvmat("// comment\nPixelShaderID=\"Multi\";\n" + "\n".join(stages))
    assert parsed.shader == "Multi"
    assert len(parsed.stages) == 10
    assert [stage.kind for stage in parsed.stages[:3]] == ["texture", "procedural", "empty"]
    assert parsed.stages[0].game_path == "dz/test/near/wall_co.paa"
    assert parsed.stages[1].procedural_kind == "DTSMDI"
    assert parsed.stages[1].colour == [0.5, 0.0, 1.0, 1.0]
    assert parsed.values["Stage0"]["custom"] == "kept"
    assert parsed.values["Stage3"]["Nested"]["value"] == "nested"
    assert parsed.values["Stage3"]["unknown"] == 42
    missing = parse_rvmat("class Stage0 { };")
    assert missing.shader is None
    assert len(missing.stages) == 1 and missing.stages[0].kind == "empty"


def test_slot_names_strip_blender_suffix_and_handle_missing_parts():
    slot = parse_slot_name("P3D: wall_co.paa.001 :: wall.rvmat.002")
    assert slot.kind == "material"
    assert slot.texture == "wall_co.paa"
    assert slot.rvmat == "wall.rvmat"
    no_material = parse_slot_name("P3D: no material.045")
    assert no_material.kind == "no_material"
    texture_only = parse_slot_name("P3D: wall_co.paa")
    assert texture_only.kind == "material"
    assert texture_only.rvmat is None
    assert texture_only.issue == "rvmat not named"
    assert parse_slot_name("P3D: C:outside.paa").kind == "invalid"


def test_rvmat_lookup_is_case_insensitive_and_uses_nearest_folder(tmp_path):
    root = tmp_path / "unpacked"
    prefix = "./DZ/test/"
    make_archive(
        root,
        "archive",
        prefix,
        {
            "near/data/Shared.RvMaT": b"near",
            "far/shared.rvmat": b"far",
        },
    )
    index = ArchiveIndex(root)
    model = BS.join(("DZ", "TEST", "NEAR", "model.p3d"))
    lookup = index.lookup("SHARED.RVMAT", model)
    assert lookup.game_path == "dz/test/near/data/shared.rvmat"
    assert lookup.ambiguous
    assert len(lookup.candidates) == 2
    assert index.lookup("absent.rvmat", model).chosen is None


def test_paa_cache_hit_source_change_tool_version_and_force(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    source = setup["archive"] / "near" / "wall_co.paa"
    game_path = "dz/test/near/wall_co.paa"
    out = tmp_path / "cache_out"
    job = {"game_path": game_path, "source": source, "output_maps": ["bc"]}
    first = paa_convert.convert_textures([job], {}, out, setup["image"])
    assert first["to_convert"] == 1
    existing = {entry.source: entry for entry in first["entries"]}
    second = paa_convert.convert_textures([job], existing, out, setup["image"])
    assert second["cached"] == 1 and second["to_convert"] == 0
    assert len(setup["image_log"].read_text().splitlines()) == 1

    source.write_bytes(b"changed source")
    changed = paa_convert.convert_textures([job], existing, out, setup["image"])
    assert changed["to_convert"] == 1
    assert len(setup["image_log"].read_text().splitlines()) == 2
    existing = {entry.source: entry for entry in changed["entries"]}
    monkeypatch.setattr(paa_convert, "TOOL_VERSION", "2.0.0")
    changed_tool = paa_convert.convert_textures([job], existing, out, setup["image"])
    assert changed_tool["to_convert"] == 1
    existing = {entry.source: entry for entry in changed_tool["entries"]}
    forced = paa_convert.convert_textures(
        [job], existing, out, setup["image"], force=True
    )
    assert forced["to_convert"] == 1
    assert len(setup["image_log"].read_text().splitlines()) == 4


def test_pack_maps_documented_channels_and_alpha_rules():
    constant_alpha = Image.new("RGBA", (1, 1), (10, 20, 30, 40))
    packed = pack_base_color(constant_alpha)
    assert packed.mode == "RGB" and packed.getpixel((0, 0)) == (10, 20, 30)
    variable_alpha = Image.new("RGBA", (2, 1))
    variable_alpha.putpixel((0, 0), (10, 20, 30, 0))
    variable_alpha.putpixel((1, 0), (40, 50, 60, 255))
    kept = pack_base_color(variable_alpha)
    assert kept.mode == "RGBA"
    assert kept.getpixel((0, 0))[3] == 0 and kept.getpixel((1, 0))[3] == 255

    normal_source = Image.new("RGB", (1, 1), (0, 0, 0))
    normal = decode_normal(normal_source, flip_green=False)
    flipped = decode_normal(normal_source, flip_green=True)
    assert normal.getpixel((0, 0)) == (37, 37, 128)
    assert flipped.getpixel((0, 0)) == (37, 218, 128)
    flat = decode_normal(Image.new("RGB", (1, 1), (128, 128, 0)))
    assert flat.getpixel((0, 0))[2] == 255

    orm = pack_orm(Image.new("RGB", (1, 1), (10, 20, 30)))
    assert orm.getpixel((0, 0)) == (10, 235, 30)


def test_mapping_diagnostics_are_notes_not_exceptions():
    entry = SurveyEntry(
        game_path="dz/test/near/wall.rvmat",
        shader="Multi",
        stages=[
            SurveyStage(index=0, kind="texture", game_path="dz/test/near/wall_co.paa"),
            SurveyStage(index=1, kind="texture", game_path="dz/test/near/wall_nohq.paa"),
            SurveyStage(index=2, kind="texture", game_path="dz/test/near/wall_smdi.paa"),
        ],
        models=[MODEL],
    )
    missing_key = MappingDocument.model_validate(
        {"schema_version": 1, "shaders": {"Multi": {"base_color": {"stage": 0}}}}
    )
    plan = pack_maps._plan_material(entry, missing_key)
    assert any("missing mapping key 'normal'" in note for note in plan.notes)
    assert any("missing mapping key 'specular'" in note for note in plan.notes)

    unknown = MappingDocument.model_validate({"schema_version": 1, "shaders": {}})
    unknown_plan = pack_maps._plan_material(
        entry.model_copy(update={"shader": "Mystery"}), unknown
    )
    assert any("unmapped shader class 'Mystery'" in note for note in unknown_plan.notes)

    bad_stage = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "shaders": {"Multi": {"base_color": {"stage": 99}}},
        }
    )
    bad_plan = pack_maps._plan_material(entry, bad_stage)
    assert any("out of range" in note for note in bad_plan.notes)


def test_schema_unique_items_and_json_null_missing_policy():
    with pytest.raises(ValueError, match="duplicate"):
        validate_json_schema([1, 1], {"type": "array", "uniqueItems": True})
    mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "shaders": {"Multi": {"missing": {"base_color": None}}},
        }
    )
    assert mapping.shaders["Multi"].missing.base_color is None
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "materials.schema.json").read_text()
    )
    pattern = schema["properties"]["no_material"]["items"]["pattern"]
    validate_json_schema("dz/test/model#.p3d", {"type": "string", "pattern": pattern})
    jsonschema.validate("dz/test/model#.p3d", {"type": "string", "pattern": pattern})
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("DZ/test/model.p3d", {"type": "string", "pattern": pattern})


def test_survey_and_convert_outputs_validate_against_shipped_schemas(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    report = run_basic_survey(setup)
    assert report["rvmats"] == 1
    survey = json.loads(setup["survey"].read_text(encoding="utf-8"))
    assert survey["counts"] == {
        "rvmats": 1,
        "by_shader": {"Multi": 1},
        "textures": 3,
        "by_suffix": {"_co": 1, "_nohq": 1, "_smdi": 1},
        "missing": 1,
        "ambiguous": 0,
        "slot_textures": 1,
        "missing_slot_textures": 0,
        "ambiguous_slot_textures": 0,
        "slot_only": 1,
        "slot_only_constants": 0,
    }
    assert survey["no_material"] == [MODEL, "dz/test/near/no_material_only.p3d"]
    assert survey["empty_slots"] == ["dz/test/near/empty_slots.p3d"]
    assert len(survey["slot_issues"]) == 1
    assert survey["missing_rvmats"][0]["rvmat"] == "missing.rvmat"

    write_basic_mapping(setup["mapping"])
    dry = run_basic_convert(setup, dry_run=True)
    assert dry["to_convert"] == 3
    assert not (setup["survey"].parent / "materials.json").exists()
    assert not (setup["survey"].parent / "textures_manifest.json").exists()
    assert not (setup["survey"].parent / "source_png").exists()

    converted = run_basic_convert(setup)
    assert converted["exit_code"] == 0
    materials = json.loads((setup["survey"].parent / "materials.json").read_text())
    textures = json.loads(
        (setup["survey"].parent / "textures_manifest.json").read_text()
    )
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )
    jsonschema.validate(
        textures,
        json.loads((TOOLS_DIR / "schemas" / "textures_manifest.schema.json").read_text()),
    )
    material = materials["materials"]["dz/test/near/wall_co.paa|dz/test/near/wall.rvmat"]
    assert material["alpha"] == "cutout" and material["two_sided"] is True
    assert material["base_color"]["png"].endswith("_bc.png")
    assert material["normal"]["png"].endswith("_n.png")
    assert material["orm"]["png"].endswith("_orm.png")
    assert textures["counts"] == {"ok": 3, "failed": 0, "missing": 0}
    with Image.open(setup["survey"].parent / material["base_color"]["png"]) as image:
        assert image.mode == "RGB"
    with Image.open(setup["survey"].parent / material["orm"]["png"]) as image:
        assert image.getpixel((0, 0)) == (10, 235, 30)


def test_procedural_constant_material_validates(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    run_basic_survey(setup)
    write_basic_mapping(setup["mapping"])
    mapping = json.loads(setup["mapping"].read_text())
    mapping["shaders"]["Multi"]["specular"] = {"kind": "DTSMDI"}
    write_json(setup["mapping"], mapping)
    run_basic_convert(setup)
    materials = json.loads((setup["survey"].parent / "materials.json").read_text())
    material = materials["materials"]["dz/test/near/wall_co.paa|dz/test/near/wall.rvmat"]
    colour = [0.5, 0.0, 1.0, 1.0]
    source = Image.new(
        "RGB", (1, 1), tuple(round(value * 255) for value in colour[:3])
    )
    expected = pack_orm(source).getpixel((0, 0))
    assert material["orm"] == {
        "constant": [value / 255.0 for value in expected] + [1.0]
    }
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )


def test_fake_tool_failures_are_per_file_and_do_not_leak_paths(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    archive = setup["archive"]
    for name in ("fail.paa", "empty.paa", "invalid.paa", "nonzero_valid.paa"):
        (archive / name).write_bytes(name.encode("utf-8"))
    jobs = []
    for name in ("fail", "empty", "invalid", "nonzero_valid", "missing"):
        jobs.append(
            {
                "game_path": f"dz/test/{name}.paa",
                "source": archive / f"{name}.paa" if name != "missing" else None,
                "output_maps": ["other"],
            }
        )
    report = paa_convert.convert_textures(jobs, {}, tmp_path / "failures", setup["image"])
    statuses = {entry.source: entry.status for entry in report["entries"]}
    assert statuses == {
        "dz/test/fail.paa": "failed",
        "dz/test/empty.paa": "failed",
        "dz/test/invalid.paa": "failed",
        "dz/test/nonzero_valid.paa": "ok",
        "dz/test/missing.paa": "failed",
    }
    for entry in report["entries"]:
        if entry.status != "ok":
            assert entry.message
            assert str(tmp_path) not in entry.message
            assert entry.png is None


def test_dry_run_and_output_folder_refusals(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    dry_setup = dict(setup)
    dry_setup["survey"] = tmp_path / "dry_out" / "survey.json"
    report = run_basic_survey(dry_setup, dry_run=True)
    assert report["to_convert"] == 1
    assert report["commands"]
    assert not dry_setup["survey"].parent.exists()

    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    dry_setup["survey"] = foreign / "survey.json"
    with pytest.raises(ValueError, match="unrecognized output"):
        run_basic_survey(dry_setup, dry_run=True)


def test_survey_failure_ratio_is_reported(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    (setup["archive"] / "fail.rvmat").write_bytes(b"raP")
    payload = json.loads(setup["models"].read_text())
    row = payload["models"][0]
    row["material_slots"] = ["P3D: wall_co.paa :: fail.rvmat"]
    payload["models"] = [row]
    payload["counts"] = {"ok": 1, "failed": 0, "missing": 0}
    write_json(setup["models"], payload)

    report = run_basic_survey(setup, max_failure_ratio=0.0)
    assert report["exit_code"] == 1 and report["failure_ratio"] == 1.0
    survey = json.loads(setup["survey"].read_text())
    assert any("CfgConvert produced no text" in note for note in survey["rvmats"][0]["notes"])


def test_survey_twice_and_only_model_without_material(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    run_basic_survey(setup)
    second = run_basic_survey(setup)
    assert second["cached"] == 1 and second["to_convert"] == 0
    with pytest.raises(ValueError, match="partial run"):
        run_basic_survey(setup, only=[setup["empty_model"]])

    write_basic_mapping(setup["mapping"])
    limited = run_basic_convert(setup, only=[MODEL], limit=0)
    assert limited["materials"] == 0
    payload = json.loads((setup["survey"].parent / "materials.json").read_text())
    assert payload["no_material"] == []

    report = run_basic_convert(setup, only=[setup["no_material_model"]])
    assert report["materials"] == 0 and report["textures"] == 0
    payload = json.loads((setup["survey"].parent / "materials.json").read_text())
    assert payload["materials"] == {}
    assert payload["no_material"] == ["dz/test/near/no_material_only.p3d"]


def test_cli_returns_one_line_for_invalid_input(tmp_path, capsys):
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    exit_code = materials_cli.main(
        [
            "survey",
            "--models",
            str(tmp_path / "missing.json"),
            "--unpacked-root",
            str(unpacked),
            "--output",
            str(tmp_path / "output" / "survey.json"),
            "--cfgconvert-cmd",
            sys.executable,
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "invalid models manifest" in captured.err
    assert "Traceback" not in captured.err


def test_slots_with_an_empty_or_generated_texture_still_name_their_rvmat():
    parse = texture_index.parse_slot_name
    empty = parse("P3D:  :: rock_monolith1.rvmat")
    assert (empty.kind, empty.texture, empty.rvmat, empty.issue) == ("material", None, "rock_monolith1.rvmat", None)
    generated = parse("P3D: #(argb,8,8,3)color(0.25,0.25,0.25,1.0,co)  :: hatchback_plate.rvmat.001")
    assert generated.kind == "material" and generated.texture is None
    assert generated.rvmat == "hatchback_plate.rvmat" and generated.procedural.startswith("#(argb")
    # A texture with no rvmat is still reported, and a path is still refused.
    assert parse("P3D: broken_windows_ca.paa :: ").issue == "rvmat not named"
    assert parse("P3D: dz\\x\\a.paa :: b.rvmat").kind == "invalid"


def test_cli_runs_as_a_script_from_its_own_folder():
    """The tests import the modules with a prepared path; a user runs the script directly."""
    folder = Path(__file__).resolve().parents[1] / "05_materials"
    result = subprocess.run(
        [sys.executable, "materials_cli.py", "--help"], cwd=folder, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "survey" in result.stdout and "convert" in result.stdout


def test_rvmat_class_inheritance_and_forward_declarations_parse():
    text = """
PixelShaderID="Super";
class Stage1 { texture="dz\\\\a\\\\x_nohq.paa"; texGen="0"; };
class Stage2: Stage1 { };
class Stage3: Stage1 { texGen="3"; };
class Later;
"""
    parsed = parse_rvmat(text)
    assert parsed.shader == "Super"
    textures = {stage.index: stage.game_path for stage in parsed.stages}
    assert textures[1] == textures[2] == textures[3]


def test_slot_texture_lookup_constants_and_missing_are_surveyed(tmp_path, monkeypatch):
    tools = make_fake_tools(tmp_path, monkeypatch)
    root = tmp_path / "unpacked"
    prefix = BS.join(("DZ", "test")) + BS
    make_archive(
        root,
        "archive",
        prefix,
        {
            "near/data/Shared.PAA": b"near",
            "far/shared.paa": b"far",
            "near/shared.rvmat": b"rvmat",
        },
    )
    model = BS.join(("dz", "test", "near", "model.p3d"))
    models_path = tmp_path / "slot_models.json"
    write_json(
        models_path,
        {
            "schema_version": 1,
            "models": [
                a3_model_row(
                    model,
                    "ok",
                    [
                        "P3D: Shared.PAA.001 :: Shared.RVMAT.002",
                        "P3D: absent.paa :: shared.rvmat",
                        "P3D: #(argb,8,8,3)color(0.25,0.5,0.75,1.0,co) :: shared.rvmat",
                        "P3D:  :: shared.rvmat",
                    ],
                )
            ],
        },
    )
    output = tmp_path / "slot_survey" / "survey.json"
    run_survey(
        models_path=models_path,
        unpacked_root=root,
        output=output,
        cfgconvert_cmd=tools["cfg"],
    )
    survey = json.loads(output.read_text(encoding="utf-8"))
    texture_index.Survey.model_validate(survey)
    entry = survey["rvmats"][0]
    assert entry["game_path"] == "dz/test/near/shared.rvmat"
    assert len(entry["slots"]) == 3
    texture_slot = next(slot for slot in entry["slots"] if slot["texture"])
    assert texture_slot["texture"] == "dz/test/near/data/shared.paa"
    assert texture_slot["slot_names"] == ["P3D: Shared.PAA :: Shared.RVMAT"]
    constant_slot = next(slot for slot in entry["slots"] if slot["constant"])
    assert constant_slot["constant"] == [0.25, 0.5, 0.75, 1.0]
    empty_slot = next(
        slot
        for slot in entry["slots"]
        if slot["texture"] is None and slot["constant"] is None
    )
    assert "P3D:  :: shared.rvmat" in empty_slot["slot_names"]
    assert survey["missing_slot_textures"][0]["name"] == "absent.paa"
    assert survey["counts"]["slot_textures"] == 1
    assert survey["counts"]["missing_slot_textures"] == 1
    assert survey["counts"]["ambiguous_slot_textures"] == 1
    assert any(
        "ambiguous slot texture" in note for note in entry["notes"]
    )


def test_slot_source_materials_v2_and_shared_rvmat_maps(tmp_path, monkeypatch):
    setup = make_basic_tree(tmp_path, monkeypatch)
    (setup["archive"] / "near" / "wall2_co.paa").write_bytes(b"second colour")
    payload = json.loads(setup["models"].read_text(encoding="utf-8"))
    row = payload["models"][0]
    row["material_slots"] = [
        "P3D: wall_co.paa.001 :: wall.rvmat.002",
        "P3D: wall2_co.paa :: wall.rvmat",
        "P3D: #(argb,8,8,3)color(0.25,0.5,0.75,1.0,co) :: wall.rvmat",
        "P3D:  :: wall.rvmat",
        "P3D: absent.paa :: wall.rvmat",
    ]
    payload["models"] = [row]
    payload["counts"] = {"ok": 1, "failed": 0, "missing": 0}
    write_json(setup["models"], payload)
    run_basic_survey(setup)
    write_json(
        setup["mapping"],
        {
            "schema_version": 1,
            "default": {
                "missing": {
                    "base_color": {"constant": [0.1, 0.2, 0.3, 1.0]},
                    "normal": "null",
                    "specular": "null",
                }
            },
            "shaders": {
                "Multi": {
                    "base_color": {"source": "slot"},
                    "normal": {"stage": 1},
                    "specular": {"stage": 4},
                }
            },
        },
    )
    report = run_basic_convert(setup)
    assert report["exit_code"] == 0
    survey = json.loads(setup["survey"].read_text(encoding="utf-8"))
    texture_index.Survey.model_validate(survey)
    materials = json.loads(
        (setup["survey"].parent / "materials.json").read_text(encoding="utf-8")
    )
    textures = json.loads(
        (setup["survey"].parent / "textures_manifest.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )
    jsonschema.validate(
        textures,
        json.loads((TOOLS_DIR / "schemas" / "textures_manifest.schema.json").read_text()),
    )
    assert materials["schema_version"] == 2
    rvmat = "dz/test/near/wall.rvmat"
    wall_key = f"dz/test/near/wall_co.paa|{rvmat}"
    wall2_key = f"dz/test/near/wall2_co.paa|{rvmat}"
    constant_key = f"const:0.25,0.5,0.75,1.0|{rvmat}"
    empty_key = f"-|{rvmat}"
    assert set(materials["materials"]) == {
        wall_key,
        wall2_key,
        constant_key,
        empty_key,
    }
    wall = materials["materials"][wall_key]
    wall2 = materials["materials"][wall2_key]
    assert wall["base_color"]["png"].endswith("wall_co_bc.png")
    assert wall2["base_color"]["png"].endswith("wall2_co_bc.png")
    assert wall["normal"] == wall2["normal"]
    assert wall["orm"] == wall2["orm"]
    assert wall["slot_names"] == ["P3D: wall_co.paa :: wall.rvmat"]
    assert materials["materials"][constant_key]["base_color"] == {
        "constant": [0.25, 0.5, 0.75, 1.0]
    }
    assert materials["materials"][empty_key]["base_color"] == {
        "constant": [0.1, 0.2, 0.3, 1.0]
    }
    second_texture = next(
        entry for entry in textures["textures"] if entry["source"].endswith("wall2_co.paa")
    )
    assert second_texture["output_map"] == "bc"


def test_shader_missing_policy_inherits_and_overrides_per_role():
    entry = SurveyEntry(
        game_path="dz/test/near/wall.rvmat",
        shader="Multi",
        stages=[SurveyStage(index=0, kind="empty")],
        models=[MODEL],
    )
    default = {
        "missing": {
            "base_color": {"constant": [0.1, 0.2, 0.3, 1.0]},
            "normal": {"constant": [0.5, 0.5, 1.0, 1.0]},
            "specular": "null",
        }
    }
    inherited_mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "default": default,
            "shaders": {"Multi": {"base_color": {"stage": 0}}},
        }
    )
    assert inherited_mapping.shaders["Multi"].missing.base_color.constant == [
        0.1,
        0.2,
        0.3,
        1.0,
    ]
    inherited = pack_maps._plan_material(entry, inherited_mapping)
    assert inherited.choices["base_color"].value.constant == [0.1, 0.2, 0.3, 1.0]
    assert inherited.choices["normal"].value.constant == [0.5, 0.5, 1.0, 1.0]
    assert inherited.choices["specular"].value is None

    overridden_mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "default": default,
            "shaders": {
                "Multi": {
                    "base_color": {"stage": 0},
                    "missing": {"base_color": None},
                }
            },
        }
    )
    overridden = pack_maps._plan_material(entry, overridden_mapping)
    assert overridden.choices["base_color"].value is None
    assert overridden.choices["normal"].value.constant == [0.5, 0.5, 1.0, 1.0]
    assert overridden.choices["specular"].value is None


def test_orm_constant_uses_image_packing_for_both_gloss_settings(monkeypatch):
    colour = [0.5, 0.0, 1.0, 1.0]
    source = Image.new(
        "RGB", (1, 1), tuple(round(value * 255) for value in colour[:3])
    )
    entry = SurveyEntry(
        game_path="dz/test/near/wall.rvmat",
        shader="Multi",
        stages=[
            SurveyStage(
                index=2,
                kind="procedural",
                procedural_kind="DTSMDI",
                colour=colour,
            )
        ],
        models=[MODEL],
    )
    mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "shaders": {"Multi": {"specular": {"kind": "DTSMDI"}}},
        }
    )
    for inverted in (True, False):
        monkeypatch.setattr(pack_maps, "SMDI_GLOSS_INVERTED", inverted)
        expected = pack_orm(source).getpixel((0, 0))
        expected_constant = [value / 255.0 for value in expected] + [1.0]
        assert pack_maps.pack_orm_constant(colour) == expected_constant
        plan = pack_maps._plan_material(entry, mapping)
        assert plan.choices["specular"].value.constant == expected_constant


def make_slot_only_setup(
    tmp_path: Path, monkeypatch, slots_by_model: dict[str, list[str]]
) -> dict:
    setup = make_basic_tree(tmp_path, monkeypatch)
    rows = [
        a3_model_row(model, "ok", slots)
        for model, slots in slots_by_model.items()
    ]
    write_json(setup["models"], {"schema_version": 1, "models": rows})
    return setup


def test_slot_only_survey_covers_missing_default_and_empty_rvmats(
    tmp_path, monkeypatch
):
    generated = "#(argb,8,8,3)color(0.25,0.5,0.75,1.0,co)"
    slots = [
        f"P3D: {generated} :: absent.rvmat",
        f"P3D: {generated} :: DEFAULT.RVMAT",
        f"P3D: {generated} :: ",
        "P3D: wall_co.paa :: absent2.rvmat",
        "P3D: wall_co.paa :: DeFaUlT.RvMaT",
        "P3D: wall_co.paa :: ",
        "P3D: wall_co.paa :: wall.rvmat",
        "P3D: absent.paa :: absent3.rvmat",
    ]
    setup = make_slot_only_setup(tmp_path, monkeypatch, {MODEL: slots})
    report = run_basic_survey(setup)
    survey = json.loads(setup["survey"].read_text(encoding="utf-8"))
    texture_index.Survey.model_validate(survey)

    assert len(survey["rvmats"]) == 1
    assert len(survey["slot_only"]) == 2
    assert report["slot_only"] == 2
    assert report["slot_only_constants"] == 1
    assert survey["counts"]["slot_only"] == 2
    assert survey["counts"]["slot_only_constants"] == 1
    constant = next(
        record for record in survey["slot_only"] if record["constant"] is not None
    )
    texture = next(
        record for record in survey["slot_only"] if record["texture"] is not None
    )
    assert constant["constant"] == [0.25, 0.5, 0.75, 1.0]
    assert len(constant["slot_names"]) == 3
    assert len(texture["slot_names"]) == 3
    assert texture["texture"] == "dz/test/near/wall_co.paa"
    assert all(
        "P3D: wall_co.paa :: wall.rvmat" not in record["slot_names"]
        for record in survey["slot_only"]
    )
    assert [record["name"] for record in survey["missing_slot_textures"]] == [
        "absent.paa"
    ]
    assert all(
        record["texture"] != "dz/test/near/absent.paa"
        for record in survey["slot_only"]
    )
    assert "default.rvmat" not in {
        record["rvmat"] for record in survey["missing_rvmats"]
    }


def test_slot_only_material_keys_content_merging_and_schema(tmp_path, monkeypatch):
    generated = "#(argb,8,8,3)color(0.25,0.5,0.75,1.0,co)"
    second_model = "dz/test/near/second.p3d"
    setup = make_slot_only_setup(
        tmp_path,
        monkeypatch,
        {
            MODEL: [
                "P3D: wall_co.paa.001 :: missing.rvmat",
                f"P3D: {generated} :: DEFAULT.RVMAT",
                "P3D: wall_co.paa :: ",
            ],
            second_model: ["P3D: WALL_CO.PAA :: other.rvmat"],
        },
    )
    run_basic_survey(setup)
    write_json(setup["mapping"], {"schema_version": 1, "shaders": {}})
    dry = run_basic_convert(setup, dry_run=True)
    assert dry["slot_only"] == 2 and dry["slot_only_constants"] == 1
    assert not (setup["survey"].parent / "materials.json").exists()

    report = run_basic_convert(setup)
    materials = json.loads(
        (setup["survey"].parent / "materials.json").read_text(encoding="utf-8")
    )
    textures = json.loads(
        (setup["survey"].parent / "textures_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )
    jsonschema.validate(
        textures,
        json.loads((TOOLS_DIR / "schemas" / "textures_manifest.schema.json").read_text()),
    )
    assert report["slot_only"] == 2 and report["slot_only_constants"] == 1
    assert report["materials"] == 2 and report["textures"] == 1
    texture_key = "dz/test/near/wall_co.paa|-"
    constant_key = "const:0.25,0.5,0.75,1.0|-"
    assert set(materials["materials"]) == {texture_key, constant_key}
    wall = materials["materials"][texture_key]
    assert wall["rvmat"] is None and wall["shader"] == "none"
    assert wall["slot_texture"] == "dz/test/near/wall_co.paa"
    assert wall["base_color"]["png"].endswith("wall_co_bc.png")
    assert wall["normal"] == {"constant": [0.5, 0.5, 1.0, 1.0]}
    assert wall["orm"] is None
    assert "no rvmat: slot texture only" in wall["notes"]
    assert len(wall["slot_names"]) == 3
    assert "P3D: wall_co.paa :: missing.rvmat" in wall["slot_names"]
    assert wall["models"] == [MODEL, second_model]
    constant = materials["materials"][constant_key]
    assert constant["rvmat"] is None and constant["shader"] == "none"
    assert constant["slot_texture"] is None
    assert constant["base_color"] == {
        "constant": [0.25, 0.5, 0.75, 1.0]
    }
    assert constant["normal"] == {"constant": [0.5, 0.5, 1.0, 1.0]}
    assert constant["orm"] is None and constant["alpha"] == "opaque"
    assert len(textures["textures"]) == 1
    assert textures["textures"][0]["output_map"] == "bc"


def test_slot_only_alpha_uses_converted_source_png(tmp_path):
    out_dir = tmp_path / "alpha"
    sources = {
        "opaque": "dz/test/opaque_co.paa",
        "transparent": "dz/test/transparent_co.paa",
        "glass": "dz/test/glass_co.paa",
        "missing": "dz/test/missing_co.paa",
    }
    textures = {}
    for name, source in sources.items():
        textures[source] = paa_convert.TextureEntry(
            source=source,
            status="ok",
            message=None,
            png=source_png_path(source),
            source_size=1,
            source_sha256="0" * 64,
            tool_version=paa_convert.TOOL_VERSION,
            output_map="bc",
            output_maps=["bc"],
        )
        if name == "missing":
            continue
        path = out_dir / source_png_path(source)
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == "opaque":
            image = Image.new("RGB", (1, 1), (10, 20, 30))
        else:
            image = Image.new("RGBA", (2, 1), (10, 20, 30, 255))
            image.putpixel((0, 0), (10, 20, 30, 100))
        image.save(path, format="PNG")

    def material_for(source: str):
        slot = texture_index.SurveySlotOnly(
            texture=source, slot_names=[], models=[MODEL]
        )
        return pack_maps._slot_only_material_entry(slot, textures, out_dir, {})

    opaque = material_for(sources["opaque"])
    assert opaque.alpha == "opaque" and opaque.two_sided is False
    transparent = material_for(sources["transparent"])
    assert transparent.alpha == "cutout" and transparent.two_sided is True
    glass = material_for(sources["glass"])
    assert glass.alpha == "blend" and glass.two_sided is True
    missing = material_for(sources["missing"])
    assert missing.alpha == "opaque" and missing.two_sided is False
    constant = texture_index.SurveySlotOnly(
        constant=[0.2, 0.3, 0.4, 0.5], slot_names=[], models=[MODEL]
    )
    constant_material = pack_maps._slot_only_material_entry(
        constant, {}, out_dir, {}
    )
    assert constant_material.alpha == "blend"
    assert constant_material.two_sided is False


def test_ca_generated_colours_decode_and_other_kinds_stay_undecodable():
    examples = [
        (
            "#(argb,8,8,3)color(0,0,0,0.135,ca)",
            [0.0, 0.0, 0.0, 0.135],
        ),
        (
            "#(argb,8,8,3)color(1,1,1,0.0300,ca)",
            [1.0, 1.0, 1.0, 0.03],
        ),
        (
            "#(argb,8,8,3)color(0.25,0.25,0.25,0.25,ca)",
            [0.25, 0.25, 0.25, 0.25],
        ),
    ]
    for procedural, expected in examples:
        slot = texture_index.parse_slot_name(
            f"P3D: {procedural} :: absent.rvmat"
        )
        assert texture_index._slot_constant(slot) == expected

    unsupported = texture_index.parse_slot_name(
        "P3D: #(argb,8,8,3)color(0.25,0.25,0.25,0.25,sm) :: absent.rvmat"
    )
    assert texture_index._slot_constant(unsupported) is None


def test_ca_slot_only_constant_blend_and_undecodable_issue(tmp_path, monkeypatch):
    ca = "#(argb,8,8,3)color(0,0,0,0.135,ca)"
    unsupported = "#(argb,8,8,3)color(0.25,0.25,0.25,0.25,sm)"
    setup = make_slot_only_setup(
        tmp_path,
        monkeypatch,
        {
            MODEL: [
                f"P3D: {ca} :: absent.rvmat",
                f"P3D: {unsupported} :: absent2.rvmat",
            ]
        },
    )
    run_basic_survey(setup)
    survey = json.loads(setup["survey"].read_text(encoding="utf-8"))
    assert len(survey["slot_only"]) == 1
    assert survey["slot_only"][0]["constant"] == [0.0, 0.0, 0.0, 0.135]
    assert survey["counts"]["slot_only"] == 1
    assert survey["counts"]["slot_only_constants"] == 1
    assert len(survey["slot_issues"]) == 1
    assert survey["slot_issues"][0]["message"] == (
        "generated slot colour is not a decodable colour"
    )

    write_json(setup["mapping"], {"schema_version": 1, "shaders": {}})
    run_basic_convert(setup)
    materials = json.loads(
        (setup["survey"].parent / "materials.json").read_text(encoding="utf-8")
    )
    key = "const:0.0,0.0,0.0,0.135|-"
    material = materials["materials"][key]
    assert material["rvmat"] is None
    assert material["shader"] == "none"
    assert material["base_color"] == {
        "constant": [0.0, 0.0, 0.0, 0.135]
    }
    assert material["alpha"] == "blend"
    assert material["two_sided"] is False
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )


def test_ca_rvmat_constant_merges_and_uses_blend(tmp_path, monkeypatch):
    ca = "#(argb,8,8,3)color(0,0,0,0.135,ca)"
    second_model = "dz/test/near/second.p3d"
    setup = make_slot_only_setup(
        tmp_path,
        monkeypatch,
        {
            MODEL: [f"P3D: {ca} :: wall.rvmat"],
            second_model: [f"P3D: {ca} :: WALL.RVMAT.001"],
        },
    )
    run_basic_survey(setup)
    write_json(
        setup["mapping"],
        {
            "schema_version": 1,
            "shaders": {
                "Multi": {
                    "base_color": {"source": "slot"},
                    "alpha": "cutout",
                    "two_sided": True,
                }
            },
        },
    )
    run_basic_convert(setup)
    materials = json.loads(
        (setup["survey"].parent / "materials.json").read_text(encoding="utf-8")
    )
    rvmat = "dz/test/near/wall.rvmat"
    key = f"const:0.0,0.0,0.0,0.135|{rvmat}"
    assert set(materials["materials"]) == {key}
    material = materials["materials"][key]
    assert material["rvmat"] == rvmat
    assert material["slot_texture"] is None
    assert material["base_color"] == {
        "constant": [0.0, 0.0, 0.0, 0.135]
    }
    assert material["alpha"] == "blend"
    assert material["two_sided"] is False
    assert len(material["slot_names"]) == 2
    assert set(material["models"]) == {MODEL, second_model}
    jsonschema.validate(
        materials,
        json.loads((TOOLS_DIR / "schemas" / "materials.schema.json").read_text()),
    )


def test_rvmat_backed_co_constant_alpha_modes():
    entry = SurveyEntry(
        game_path="dz/test/near/wall.rvmat",
        shader="Multi",
        stages=[],
        models=[MODEL],
    )
    mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "shaders": {
                "Multi": {
                    "base_color": {"source": "slot"},
                    "alpha": "cutout",
                    "two_sided": True,
                }
            },
        }
    )
    for alpha, expected in ((1.0, "opaque"), (0.25, "blend")):
        procedural = (
            f"#(argb,8,8,3)color(0.25,0.25,0.25,{alpha},co)"
        )
        parsed = texture_index.parse_slot_name(
            f"P3D: {procedural} :: wall.rvmat"
        )
        constant = texture_index._slot_constant(parsed)
        assert constant is not None
        slot = texture_index.SurveySlot(
            constant=constant,
            slot_names=[f"P3D: {procedural} :: wall.rvmat"],
            models=[MODEL],
        )
        plan = pack_maps._plan_material(entry, mapping, slot)
        material = pack_maps._material_entry(plan, {})
        assert material.base_color.constant == constant
        assert material.alpha == expected
        # a translucent constant is one sided; an opaque one keeps what the shader plan says
        assert material.two_sided is (False if expected == "blend" else plan.two_sided)


def test_a_constant_slot_keeps_the_shader_alpha_when_it_is_not_the_base_colour():
    """Antigravity review of PR 34: the alpha override needs base_color to come from the slot."""
    entry = SurveyEntry(
        game_path="dz/test/near/wall.rvmat",
        shader="Multi",
        stages=[],
        models=[MODEL],
    )
    mapping = MappingDocument.model_validate(
        {
            "schema_version": 1,
            "shaders": {"Multi": {"base_color": None, "alpha": "cutout", "two_sided": True}},
        }
    )
    procedural = "#(argb,8,8,3)color(0.25,0.25,0.25,0.25,ca)"
    constant = texture_index._slot_constant(texture_index.parse_slot_name(f"P3D: {procedural} :: wall.rvmat"))
    slot = texture_index.SurveySlot(constant=constant, slot_names=[f"P3D: {procedural} :: wall.rvmat"], models=[MODEL])
    plan = pack_maps._plan_material(entry, mapping, slot)
    assert plan.choices["base_color"].source_slot is False
    material = pack_maps._material_entry(plan, {})
    assert material.alpha == "cutout" and material.two_sided is True


def test_safe_output_path_holds_while_a_file_is_being_written_and_replaced(tmp_path):
    """A parallel convert job writes and replaces files next to the ones other jobs check.

    On Windows `Path.resolve()` of a file in that state used to fail the containment check
    ("output path escapes the output directory") for a path that is fine."""
    import threading

    relative = "source_png/dz/x/data/a_smdi.png"
    folder = tmp_path / "source_png" / "dz" / "x" / "data"
    folder.mkdir(parents=True)
    failures: list[str] = []
    done = threading.Event()

    def checker():
        while not done.is_set():
            try:
                material_common.safe_output_path(tmp_path, relative)
            except Exception as error:  # noqa: BLE001
                failures.append(repr(error))

    threads = [threading.Thread(target=checker, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        for _ in range(600):
            target = folder / "a_smdi.png"
            try:
                target.write_bytes(b"x" * 64)
                target.replace(folder / "b.png")
                (folder / "b.png").unlink()
            except OSError:
                pass  # the test is about the checkers, not about the writer
    finally:
        done.set()
        for thread in threads:
            thread.join(timeout=10)
    assert failures == []


def test_safe_output_path_does_not_resolve_the_file_itself(tmp_path, monkeypatch):
    """Deterministic version of the race: resolving the leaf file would give a different spelling."""
    folder = tmp_path / "source_png"
    folder.mkdir()
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self.name == "a.png":
            return Path("Z:/somewhere/else/a.png")  # what a file being replaced can resolve to
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert material_common.safe_output_path(tmp_path, "source_png/a.png").name == "a.png"


def test_safe_output_path_still_refuses_an_escape_and_a_symlinked_file(tmp_path):
    with pytest.raises(ValueError):
        material_common.safe_output_path(tmp_path, "../outside.png")
    folder = tmp_path / "source_png"
    folder.mkdir()
    link = folder / "link.png"
    try:
        link.symlink_to(tmp_path.parent / "elsewhere.png")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    with pytest.raises(ValueError):
        material_common.safe_output_path(tmp_path, "source_png/link.png")


def test_safe_output_path_refuses_a_symlinked_parent_inside_the_output_folder(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    try:
        (out_dir / "source_png").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    with pytest.raises(ValueError):
        material_common.safe_output_path(out_dir, "source_png/a.png")


def test_safe_output_path_never_resolves_anything(tmp_path, monkeypatch):
    """Deterministic version of the folder race: any resolve() could give another spelling."""
    (tmp_path / "source_png" / "dz").mkdir(parents=True)

    def resolve(self, *args, **kwargs):
        raise AssertionError(f"resolve() called on {self}")

    monkeypatch.setattr(Path, "resolve", resolve)
    path = material_common.safe_output_path(tmp_path, "source_png/dz/a.png")
    assert path == tmp_path / "source_png" / "dz" / "a.png"
    # A folder that does not exist yet (another job is about to create it) is fine too.
    assert material_common.safe_output_path(tmp_path, "source_png/new/a.png").name == "a.png"


@pytest.mark.parametrize(
    "relative", ["../a.png", "source_png/../../a.png", "/abs/a.png", "C:/a.png", "a//b.png"]
)
def test_safe_output_path_refuses_unsafe_relative_paths(tmp_path, relative):
    with pytest.raises(ValueError):
        material_common.safe_output_path(tmp_path, relative)


def test_safe_output_path_refuses_a_deeper_symlinked_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    out_dir = tmp_path / "out"
    (out_dir / "source_png").mkdir(parents=True)
    try:
        (out_dir / "source_png" / "dz").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    with pytest.raises(ValueError, match="symlinked parent"):
        material_common.safe_output_path(out_dir, "source_png/dz/x/a.png")


def test_safe_output_path_refuses_a_colon_after_the_first_character(tmp_path):
    with pytest.raises(ValueError, match="colon"):
        material_common.safe_output_path(tmp_path, "source_png/a.png:stream")
    with pytest.raises(ValueError, match="colon"):
        material_common.safe_output_path(tmp_path, "source_png/xy:z/a.png")


def test_safe_output_path_refuses_a_junction_inside_the_output_folder(tmp_path, monkeypatch):
    """Windows junctions are not symlinks for is_symlink(); they are found with os.path.isjunction."""
    folder = tmp_path / "source_png" / "dz"
    folder.mkdir(parents=True)
    real_isjunction = getattr(os.path, "isjunction", lambda _path: False)
    monkeypatch.setattr(
        os.path, "isjunction", lambda path: Path(path) == folder or real_isjunction(path), raising=False
    )
    with pytest.raises(ValueError, match="symlinked parent"):
        material_common.safe_output_path(tmp_path, "source_png/dz/a.png")
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path).name == "a.png", raising=False)
    with pytest.raises(ValueError, match="must not be a symlink"):
        material_common.safe_output_path(tmp_path, "source_png/dz/a.png")
