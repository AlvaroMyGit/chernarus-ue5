import json
import sys
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))

import census
import extract
from model_list import ModelsList

BS = chr(92)
PLANT = BS.join(["DZ", "Plants", "Tree", "Synthetic_Pine.P3D"])
OTHER_A = BS.join(["dz", "other", "synthetic_alpha.p3d"])
OTHER_B = BS.join(["dz", "other", "synthetic_beta.p3d"])
OTHER_C = BS.join(["dz", "water", "synthetic_gamma.p3d"])
ROAD = BS.join(["dz", "structures", "roads", "synthetic_road.p3d"])
ROCK = BS.join(["dz", "rocks", "synthetic_boulder.p3d"])
SHED = BS.join(["dz", "structures", "residential", "synthetic_shed.p3d"])
MODEL_COUNTS = [
    (PLANT, 5),
    (OTHER_A, 4),
    (OTHER_B, 4),
    (ROAD, 2),
    (ROCK, 2),
    (SHED, 1),
    (OTHER_C, 1),
]


def make_record(identifier, model_index):
    return {
        "id": identifier,
        "model": model_index,
        "m": [1, 0, 0, 0, 1, 0, 0, 0, 1, identifier, 0, identifier],
    }


class ObjectStream:
    def __init__(self, records):
        self.records = records

    def __iter__(self):
        return iter(self.records)


def normalized(value):
    return census.normalize_census_model(value)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_synthetic(tmp_path, monkeypatch, **overrides):
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "synthetic.wrp"
    if not source.exists():  # a second call must not change the files the cache is keyed on
        source.write_bytes(b"synthetic reader fixture")
    output = tmp_path / "census.json"
    list_output = tmp_path / "models.json"
    manifest = tmp_path / "manifest.json"
    if not manifest.exists():
        manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "models": [
                        {"model": PLANT, "status": "ok"},
                        {"model": OTHER_A, "status": "ok"},
                        {"model": OTHER_B, "status": "failed"},
                        {"model": ROAD, "status": "failed"},
                    ],
                }
            ),
            encoding="utf-8",
        )
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir(exist_ok=True)
    resolvable = {normalized(PLANT), normalized(OTHER_A), normalized(ROCK)}

    class FakeResolver:
        def resolve(self, model):
            if normalized(model) in resolvable:
                return object()
            return None

    models = [model for model, _count in MODEL_COUNTS]
    records = [
        make_record(identifier, model_index)
        for model_index, (_model, count) in enumerate(MODEL_COUNTS)
        for identifier in range(1, count + 1)
    ]

    class FakeWrp:
        @classmethod
        def load(cls, _path, **load_kwargs):
            assert load_kwargs["want_objects"] is True
            return SimpleNamespace(models=models, objects=ObjectStream(records))

    monkeypatch.setattr(census, "load_wrp_class", lambda _reader_path: FakeWrp)
    monkeypatch.setattr(
        census,
        "_make_resolver",
        lambda path: FakeResolver() if path is not None else None,
    )
    options = {
        "models_manifest": manifest,
        "unpacked_root": unpacked,
        "models_list": list_output,
        "force": True,
    }
    options.update(overrides)
    plan = census.run_census(source, output, **options)
    return plan, output, list_output


def list_document(path):
    document = read_json(path)
    jsonschema.validate(
        document,
        json.loads(
            (TOOLS_DIR / "schemas" / "models_list.schema.json").read_text(
                encoding="utf-8"
            )
        ),
    )
    ModelsList.model_validate(document)
    return document


def test_models_list_uses_a3_contract_and_is_byte_deterministic(tmp_path, monkeypatch):
    plan, report_path, list_path = run_synthetic(tmp_path, monkeypatch)
    document = list_document(list_path)
    assert plan["models_list_model_count"] == 7
    assert plan["models_list_object_count"] == 19
    assert document["model_count"] == 7
    assert document["object_count"] == 19
    assert [row["model"] for row in document["models"]] == sorted(
        row["model"] for row in document["models"]
    )
    assert all("\\" in row["model"] for row in document["models"])
    assert all(row["model"] == row["model"].lower() for row in document["models"])

    first_report = report_path.read_bytes()
    first_list = list_path.read_bytes()
    run_synthetic(tmp_path, monkeypatch)
    assert report_path.read_bytes() == first_report
    assert list_path.read_bytes() == first_list


@pytest.mark.parametrize(
    "filters, expected",
    [
        ({"list_groups": ["vegetation"]}, {PLANT}),
        ({"list_groups": ["roads", "rocks"]}, {ROAD, ROCK}),
        ({"list_statuses": ["ok"]}, {PLANT, OTHER_A}),
        ({"list_statuses": ["failed"]}, {OTHER_B, ROAD}),
        ({"list_statuses": ["absent"]}, {ROCK, SHED, OTHER_C}),
        ({"list_resolvable_only": True}, {PLANT, OTHER_A, ROCK}),
    ],
)
def test_each_list_filter_alone(tmp_path, monkeypatch, filters, expected):
    _plan, report_path, list_path = run_synthetic(
        tmp_path, monkeypatch, **filters
    )
    document = list_document(list_path)
    assert {normalized(row["model"]) for row in document["models"]} == {
        normalized(model) for model in expected
    }
    assert read_json(report_path)["summary"]["model_count"] == 7


def test_list_filters_combine_and_limit_uses_count_then_path(tmp_path, monkeypatch):
    _plan, _report_path, list_path = run_synthetic(
        tmp_path,
        monkeypatch,
        list_groups=["roads", "rocks", "other"],
        list_statuses=["failed", "absent"],
        list_resolvable_only=True,
    )
    document = list_document(list_path)
    assert [normalized(row["model"]) for row in document["models"]] == [
        normalized(ROCK)
    ]

    _plan, _report_path, list_path = run_synthetic(
        tmp_path / "limit", monkeypatch, list_limit=2
    )
    document = list_document(list_path)
    assert [normalized(row["model"]) for row in document["models"]] == [
        normalized(OTHER_A),
        normalized(PLANT),
    ]
    assert document["object_count"] == 9


def test_empty_selection_writes_empty_a3_list(tmp_path, monkeypatch):
    plan, _report_path, list_path = run_synthetic(
        tmp_path,
        monkeypatch,
        list_groups=["vegetation"],
        list_statuses=["failed"],
    )
    assert plan["models_list_empty"] is True
    assert list_document(list_path) == {
        "schema_version": 1,
        "object_count": 0,
        "model_count": 0,
        "models": [],
    }


def test_list_dependencies_have_clear_errors(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="--list-status requires --models-manifest"):
        run_synthetic(
            tmp_path / "status",
            monkeypatch,
            models_manifest=None,
            list_statuses=["ok"],
        )
    with pytest.raises(
        ValueError, match="--list-resolvable-only requires --unpacked-root"
    ):
        run_synthetic(
            tmp_path / "resolvable",
            monkeypatch,
            unpacked_root=None,
            list_resolvable_only=True,
        )


def test_cli_dry_run_writes_neither_report_nor_list(tmp_path, monkeypatch, capsys):
    source = tmp_path / "synthetic.wrp"
    source.write_bytes(b"synthetic reader fixture")
    output = tmp_path / "census.json"
    list_output = tmp_path / "models.json"
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    monkeypatch.setattr(
        census,
        "load_wrp_class",
        lambda _reader_path: pytest.fail("dry run must not read the WRP"),
    )
    exit_code = extract.main(
        [
            "census",
            "--wrp",
            str(source),
            "--output",
            str(output),
            "--models-list",
            str(list_output),
            "--list-group",
            "vegetation",
            "--list-resolvable-only",
            "--unpacked-root",
            str(unpacked),
            "--list-limit",
            "2",
            "--dry-run",
        ]
    )
    assert exit_code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["models_list"] == str(list_output)
    assert plan["models_list_empty"] is None
    assert not output.exists()
    assert not list_output.exists()
    assert not (tmp_path / ".extract_cache.json").exists()


def test_cli_list_status_without_manifest_is_a_clear_error(tmp_path, capsys):
    source = tmp_path / "synthetic.wrp"
    source.write_bytes(b"synthetic reader fixture")
    exit_code = extract.main(
        [
            "census",
            "--wrp",
            str(source),
            "--output",
            str(tmp_path / "census.json"),
            "--models-list",
            str(tmp_path / "models.json"),
            "--list-status",
            "ok",
        ]
    )
    assert exit_code == 2
    assert "--list-status requires --models-manifest" in capsys.readouterr().err


def report_for_models(models):
    accumulator = census._Accumulator(None, 480.0)
    for index, model in enumerate(models):
        accumulator.add(make_record(index + 1, index), model)
    return accumulator.report({}, None)


def test_asset_path_collisions_invalid_names_and_clean_set():
    collision_a = "dz/synthetic/a b.p3d"
    collision_b = "dz/synthetic/a_b.p3d"
    invalid = "dz/synthetic/bad!name.p3d"
    report = report_for_models(
        [collision_a, collision_b, invalid, "dz/synthetic/clean.p3d"]
    )
    assert report["asset_path_collisions"] == [
        {
            "asset_path": "/Game/Meshes/dz/synthetic/a_b",
            "models": sorted([collision_a, collision_b]),
        }
    ]
    assert report["invalid_asset_names"] == [invalid]

    clean = report_for_models(["dz/synthetic/clean.p3d", "dz/synthetic/other.p3d"])
    assert clean["asset_path_collisions"] == []
    assert clean["invalid_asset_names"] == []


def test_other_objects_are_sorted_by_count_then_path(tmp_path, monkeypatch):
    _plan, report_path, _list_path = run_synthetic(tmp_path, monkeypatch)
    assert read_json(report_path)["other_objects"] == [
        {
            "model": normalized(OTHER_A),
            "category": "dz/other",
            "objects": 4,
        },
        {
            "model": normalized(OTHER_B),
            "category": "dz/other",
            "objects": 4,
        },
        {
            "model": normalized(OTHER_C),
            "category": "dz/water",
            "objects": 1,
        },
    ]


def test_version_two_schema_and_old_version_refusal(tmp_path, monkeypatch):
    _plan, output, _list_path = run_synthetic(tmp_path, monkeypatch)
    report = read_json(output)
    assert report["schema_version"] == 2
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "census.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(report, schema)

    old = json.loads(json.dumps(report))
    old["schema_version"] = 1
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(old, schema)
    output.write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported census schema version 1"):
        run_synthetic(tmp_path, monkeypatch)


def test_list_limit_breaks_ties_in_the_order_of_the_written_path():
    rows = [
        {"model": "dz/a/x.p3d", "objects": 5, "group": "other", "status": "absent", "resolvable": True},
        {"model": "dz/a0/x.p3d", "objects": 5, "group": "other", "status": "absent", "resolvable": True},
    ]
    # In the written list the backslash sorts after the digits, so "dz\\a0" comes first.
    chosen = census._build_models_list(rows, limit=1)
    assert [row.model for row in chosen.models] == [BS.join(["dz", "a0", "x.p3d"])]


def test_list_is_rewritten_identically_on_a_cache_hit(tmp_path, monkeypatch):
    first_plan, _report, list_path = run_synthetic(tmp_path, monkeypatch, force=False)
    first = list_path.read_bytes()
    list_path.unlink()
    second_plan, _report, _list = run_synthetic(tmp_path, monkeypatch, force=False)
    assert second_plan["skipped"] is True and first_plan["skipped"] is False
    assert list_path.read_bytes() == first


def test_cli_list_resolvable_only_without_unpacked_root_is_a_clear_error(tmp_path, capsys):
    source = tmp_path / "synthetic.wrp"
    source.write_bytes(b"synthetic reader fixture")
    exit_code = extract.main(
        [
            "census",
            "--wrp",
            str(source),
            "--output",
            str(tmp_path / "census.json"),
            "--models-list",
            str(tmp_path / "models.json"),
            "--list-resolvable-only",
        ]
    )
    assert exit_code == 2
    assert "--list-resolvable-only requires --unpacked-root" in capsys.readouterr().err
