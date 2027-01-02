import json
import sys
from pathlib import Path

import jsonschema
import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR / "01_extract"))
sys.path.insert(0, str(TOOLS_DIR / "04_cle_parser"))

from cle_cli import build_parser, main as cle_main
import cle_parse
import cle_models
from cle_parse import DEFAULT_OUTPUT_DIR, DEFAULT_SOURCE_DIR, run_parse
from cle_verify import run_verify_instances


TYPES_XML = """<types>
  <type name="TestCrate">
    <nominal>5</nominal><lifetime>10</lifetime><restock>2</restock>
    <min>7</min><quantmin>-1</quantmin><quantmax>-1</quantmax><cost>3</cost>
    <flags count_in_cargo="1" count_in_hoarder="0" count_in_map="1" count_in_player="0" crafted="0" deloot="1"/>
    <category name="CategoryA"/><usage name="UsageA"/>
    <value name="ValueA"/><tag name="TagA"/>
  </type>
</types>
"""

LIMITS_XML = """<lists>
  <categories><category name="CategoryA"/></categories>
  <tags><tag name="TagA"/></tags>
  <usageflags><usage name="UsageA"/></usageflags>
  <valueflags><value name="ValueA"/></valueflags>
</lists>
"""

USER_LIMITS_XML = """<user_lists>
  <usageflags><user name="UserA"><usage name="UsageA"/></user></usageflags>
  <valueflags><user name="UserA"><value name="ValueA"/></user></valueflags>
</user_lists>
"""

PROTOTYPE_XML = """<prototype>
  <defaults><default name="DefaultA" lootmax="2" enabled="yes" de="SomeName" width="1.5" height="2"/><default name="DefaultB"/></defaults>
  <group name="Land_TestHut">
    <usage name="UsageA"/>
    <container name="ContainerA">
      <category name="CategoryA"/><tag name="TagA"/>
      <point pos="10 2 20" range="1.5" height="2" flags="32"/>
      <point pos="11 2 21" range="1" height="2"/>
    </container>
    <container name="EmptyContainer"/>
    <dispatch><proxy type="TestCrate" pos="1 2 3" rpy="0 0 90"/></dispatch>
  </group>
  <group name="Unused_TestGroup">
    <container name="UnusedContainer">
      <point pos="30 2 30" range="1" height="2" flags="0"/>
    </container>
  </group>
</prototype>
"""

POSITIONS_XML = """<map>
  <group name="land_testhut" pos="10 2 20" rpy="0 0 90" a="0"/>
  <group name="LAND_TESTHUT" pos="500 2 500" rpy="0 0 90" a="10"/>
  <group name="Missing_TestGroup" pos="10 2 20" rpy="0 0 90" a="0"/>
  <group name="Land_TestHut" pos="20 2 20" rpy="0 0 90" a="0"/>
</map>
"""


def make_source(root: Path) -> Path:
    source = root / "source"
    source.mkdir()
    (source / "db").mkdir()
    (source / "db" / "types.xml").write_text(TYPES_XML, encoding="utf-8")
    (source / "cfglimitsdefinition.xml").write_text(LIMITS_XML, encoding="utf-8")
    (source / "cfglimitsdefinitionuser.xml").write_text(USER_LIMITS_XML, encoding="utf-8")
    (source / "mapgroupproto.xml").write_text(PROTOTYPE_XML, encoding="utf-8")
    (source / "mapgrouppos.xml").write_text(POSITIONS_XML, encoding="utf-8")
    return source


def read_output(output: Path, name: str):
    return json.loads((output / name).read_text(encoding="utf-8"))


def make_symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False):
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError:
        pytest.skip("symlink creation is not available")


def test_parse_preserves_raw_values_and_writes_all_schemas(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    report = run_parse(source, output, bbox=[0, 0, 100, 100])
    assert report["types"] == 1
    assert report["groups"] == 2
    assert report["containers"] == 3
    assert report["points"] == 3
    assert report["proxies"] == 1
    assert report["instances_in"] == 4
    assert report["instances_out"] == 3
    assert report["types_min_above_nominal"] == 1
    assert report["containers_without_points"] == 1
    assert report["case_corrected_instances"] == 2
    assert report["instances_without_group"] == 1
    assert report["unused_groups"] == 1
    assert report["heading_mismatches"] == 1
    assert report["repeated_container_categories"] == 0
    assert report["defaults"] == 2
    assert report["undefined_limits"] == []
    assert report["proxy_types_not_in_types"] == []
    assert "undefined_limit_count" not in report
    assert "proxy_types_not_in_types_count" not in report

    types = read_output(output, "loot_types.json")
    assert types[0]["Nominal"] == 5
    assert types[0]["Min"] == 7
    assert types[0]["QuantMin"] == types[0]["QuantMax"] == -1
    assert types[0]["bCountInCargo"] is True
    assert types[0]["Category"] == "CategoryA"
    assert types[0]["Usages"] == ["UsageA"]

    groups = read_output(output, "loot_groups.json")
    group = groups[0]
    assert group["LootMax"] is None
    assert group["DispatchDeChance"] is None
    assert group["Containers"][0]["LootMax"] is None
    assert group["Containers"][0]["Points"][0]["Flags"] == 32
    assert group["Containers"][0]["Points"][1]["Flags"] is None
    assert group["Proxies"][0]["DeChance"] is None
    assert groups[1]["Containers"][0]["Points"][0]["Flags"] == 0

    instances = read_output(output, "loot_instances.json")
    assert [row["id"] for row in instances["instances"]] == [
        "mapgroup_0", "mapgroup_2", "mapgroup_3"
    ]
    assert instances["instances"][0]["group"] == "Land_TestHut"
    assert instances["instances"][1]["group"] == "Missing_TestGroup"

    manifest = read_output(output, "cle_manifest.json")
    assert manifest["schema_version"] == 1
    assert manifest["bbox"] == [0.0, 0.0, 100.0, 100.0]
    assert manifest["inputs"]["db/types.xml"]["sha256"]
    assert manifest["outputs"]["loot_types.json"]["rows"] == 1
    assert manifest["defaults"][0]["lootmax"] == "2"
    assert manifest["defaults"][0]["enabled"] == "yes"
    assert manifest["defaults"][0]["de"] == "SomeName"
    assert manifest["defaults"][1]["lootmax"] is None
    assert manifest["defaults"][1]["enabled"] is None
    assert manifest["statistics"]["repeated_container_categories"] == 0
    assert manifest["statistics"]["defaults"] == 2
    assert manifest["limits"]["usageflags"] == ["UsageA"]
    assert manifest["user_aliases"]["usageflags"]["UserA"] == ["UsageA"]

    for filename, schema_name in (
        ("loot_types.json", "loot_types.schema.json"),
        ("loot_groups.json", "loot_groups.schema.json"),
        ("loot_instances.json", "loot_instances.schema.json"),
        ("cle_manifest.json", "cle_manifest.schema.json"),
    ):
        schema = json.loads((TOOLS_DIR / "schemas" / schema_name).read_text(encoding="utf-8"))
        jsonschema.validate(read_output(output, filename), schema)

    incomplete_manifest = dict(manifest)
    incomplete_manifest["inputs"] = dict(manifest["inputs"])
    del incomplete_manifest["inputs"]["db/types.xml"]
    manifest_schema = json.loads(
        (TOOLS_DIR / "schemas" / "cle_manifest.schema.json").read_text(encoding="utf-8")
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(incomplete_manifest, manifest_schema)


def test_default_paths_are_repository_rooted():
    assert DEFAULT_SOURCE_DIR.is_absolute()
    assert DEFAULT_OUTPUT_DIR.is_absolute()
    assert DEFAULT_SOURCE_DIR == TOOLS_DIR.parent / "raw_data/cle/chernarusplus"
    assert DEFAULT_OUTPUT_DIR == TOOLS_DIR.parent / "staging/cle"


def test_lootmax_and_dechance_numeric_contract(tmp_path):
    source = make_source(tmp_path)
    prototype = source / "mapgroupproto.xml"
    text = prototype.read_text(encoding="utf-8")
    text = text.replace('<group name="Land_TestHut">', '<group name="Land_TestHut" lootmax="4">', 1)
    text = text.replace('<container name="ContainerA">', '<container name="ContainerA" lootmax="3">', 1)
    text = text.replace("<dispatch>", '<dispatch dechance="1.75">', 1)
    text = text.replace('rpy="0 0 90"/>', 'rpy="0 0 90" dechance="2.5"/>', 1)
    prototype.write_text(text, encoding="utf-8")
    output = tmp_path / "numeric-out"
    run_parse(source, output)
    groups = read_output(output, "loot_groups.json")
    group = groups[0]
    assert group["LootMax"] == 4 and isinstance(group["LootMax"], int)
    assert group["Containers"][0]["LootMax"] == 3
    assert isinstance(group["Containers"][0]["LootMax"], int)
    assert group["DispatchDeChance"] == 1.75
    assert group["Proxies"][0]["DeChance"] == 2.5


def test_repeated_defaults_are_preserved_in_file_order(tmp_path):
    source = make_source(tmp_path)
    prototype = source / "mapgroupproto.xml"
    text = prototype.read_text(encoding="utf-8").replace(
        '<default name="DefaultB"/>',
        '<default name="DefaultA" enabled="no"/><default name="DefaultB"/>',
        1,
    )
    prototype.write_text(text, encoding="utf-8")
    output = tmp_path / "repeated-defaults"
    run_parse(source, output)
    defaults = read_output(output, "cle_manifest.json")["defaults"]
    assert [entry["name"] for entry in defaults] == ["DefaultA", "DefaultA", "DefaultB"]
    assert defaults[1]["enabled"] == "no"


def test_default_name_is_preserved_as_a_raw_string(tmp_path):
    source = make_source(tmp_path)
    prototype = source / "mapgroupproto.xml"
    prototype.write_text(
        prototype.read_text(encoding="utf-8").replace(
            'name="DefaultA"', 'name=" DefaultA "', 1
        ),
        encoding="utf-8",
    )
    output = tmp_path / "raw-default-name"
    run_parse(source, output)
    assert read_output(output, "cle_manifest.json")["defaults"][0]["name"] == " DefaultA "


def test_repeated_container_categories_are_preserved_and_counted(tmp_path):
    source = make_source(tmp_path)
    limits = source / "cfglimitsdefinition.xml"
    limits.write_text(
        limits.read_text(encoding="utf-8").replace(
            '<categories><category name="CategoryA"/></categories>',
            '<categories><category name="CategoryA"/><category name="CategoryB"/></categories>',
            1,
        ),
        encoding="utf-8",
    )
    prototype = source / "mapgroupproto.xml"
    prototype.write_text(
        prototype.read_text(encoding="utf-8").replace(
            '<category name="CategoryA"/><tag name="TagA"/>',
            '<category name="CategoryA"/><category name="CategoryB"/><category name="CategoryA"/><tag name="TagA"/>',
            1,
        ),
        encoding="utf-8",
    )
    output = tmp_path / "repeated-categories"
    report = run_parse(source, output)
    groups = read_output(output, "loot_groups.json")
    assert groups[0]["Containers"][0]["Categories"] == ["CategoryA", "CategoryB", "CategoryA"]
    assert report["repeated_container_categories"] == 1
    assert read_output(output, "cle_manifest.json")["statistics"]["repeated_container_categories"] == 1


def test_repeated_container_tag_is_rejected(tmp_path):
    source = make_source(tmp_path)
    prototype = source / "mapgroupproto.xml"
    prototype.write_text(
        prototype.read_text(encoding="utf-8").replace(
            '<tag name="TagA"/>', '<tag name="TagA"/><tag name="TagA"/>', 1
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate name"):
        run_parse(source, tmp_path / "repeated-tag", dry_run=True)


def test_bbox_edges_and_ids_are_stable_and_dry_run_writes_nothing(tmp_path):
    source = make_source(tmp_path)
    dry_output = tmp_path / "dry"
    report = run_parse(source, dry_output, bbox=[10, 20, 10, 20], dry_run=True)
    assert report["instances_out"] == 2  # the two instances at (10, 20)
    assert not dry_output.exists()

    output = tmp_path / "out"
    run_parse(source, output, bbox=[10, 20, 10, 20])
    instances = read_output(output, "loot_instances.json")["instances"]
    assert [row["id"] for row in instances] == ["mapgroup_0", "mapgroup_2"]


def test_cache_hit_and_input_change_miss(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    first = run_parse(source, output)
    assert first["skipped"] is False
    second = run_parse(source, output)
    assert second["skipped"] is True

    types_path = source / "db" / "types.xml"
    types_path.write_text(types_path.read_text(encoding="utf-8").replace("<nominal>5</nominal>", "<nominal>6</nominal>"), encoding="utf-8")
    third = run_parse(source, output)
    assert third["skipped"] is False
    assert read_output(output, "loot_types.json")[0]["Nominal"] == 6


def test_foreign_output_folder_is_refused(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "foreign"
    output.mkdir()
    (output / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized output directory"):
        run_parse(source, output)
    assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_invalid_cache_file_is_owned_and_rebuilt(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "recovered-cache"
    output.mkdir()
    (output / ".cle_cache.json").write_text(
        json.dumps({"request": {}, "report": {}, "outputs": {}}), encoding="utf-8"
    )
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert (output / "loot_types.json").is_file()


def test_missing_cached_output_is_rebuilt(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    (output / "loot_groups.json").unlink()
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert (output / "loot_groups.json").is_file()


def test_corrupt_cache_is_rebuilt_even_with_force(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    cache_path = output / ".cle_cache.json"
    cache_path.write_text("not json", encoding="utf-8")
    report = run_parse(source, output, force=True)
    assert report["skipped"] is False
    assert json.loads(cache_path.read_text(encoding="utf-8"))["schema_version"] == 1


def test_incomplete_cached_report_is_rebuilt(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    cache_path = output / ".cle_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["report"] = {"command": "parse", "skipped": False}
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert report["types"] == 1


def test_extra_file_in_owned_folder_is_left_alone(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    model_map = output / "classname_model_map.json"
    model_map.write_text('{"GroupA": "ModelA"}\n', encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is True
    assert model_map.read_text(encoding="utf-8") == '{"GroupA": "ModelA"}\n'


def test_tampered_output_is_rebuilt(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    (output / "loot_types.json").write_text("{", encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert isinstance(read_output(output, "loot_types.json"), list)


def test_older_cache_schema_is_rebuilt(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    cache_path = output / ".cle_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["schema_version"] = 0
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert json.loads(cache_path.read_text(encoding="utf-8"))["schema_version"] == 1


def test_interrupted_first_write_recovers(tmp_path, monkeypatch):
    source = make_source(tmp_path)
    output = tmp_path / "out"

    def interrupt_write(path, _data):
        Path(path).write_text("{", encoding="utf-8")
        raise RuntimeError("interrupted write")

    monkeypatch.setattr(cle_parse, "write_json", interrupt_write)
    with pytest.raises(RuntimeError, match="interrupted write"):
        run_parse(source, output)
    assert (output / ".cle_cache.json").is_file()
    assert (output / "loot_types.json").read_text(encoding="utf-8") == "{"

    monkeypatch.undo()
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert isinstance(read_output(output, "loot_types.json"), list)


@pytest.mark.parametrize(
    "filename,old,new,message",
    [
        ("db/types.xml", "<nominal>5</nominal>", "", "nominal"),
        ("db/types.xml", "<nominal>5</nominal>", "<nominal>five</nominal>", "integer"),
        ("db/types.xml", 'count_in_cargo="1"', 'count_in_cargo="2"', "flag"),
        ("db/types.xml", ' count_in_hoarder="0"', "", "count_in_hoarder"),
        ("db/types.xml", "<nominal>5</nominal>", "<nominal>-1</nominal>", "non-negative"),
        ("db/types.xml", "<nominal>5</nominal>", "<nominal>1_5</nominal>", "integer"),
        ("db/types.xml", "<quantmin>-1</quantmin>", "<quantmin>-2</quantmin>", "-1"),
        ("db/types.xml", "<quantmax>-1</quantmax>", "<quantmax>-2</quantmax>", "-1"),
        ("mapgroupproto.xml", 'flags="32"', 'flags="-1"', "non-negative"),
        ("mapgroupproto.xml", 'range="1.5"', 'range="-1"', "non-negative"),
        ("mapgroupproto.xml", 'range="1.5"', 'range="1_5"', "number"),
        ("mapgroupproto.xml", 'height="2" flags="32"', 'height="-1" flags="32"', "non-negative"),
        ("mapgroupproto.xml", "<dispatch>", '<dispatch dechance="-0.5">', "non-negative"),
        ("mapgroupproto.xml", 'rpy="0 0 90"/>', 'rpy="0 0 90" dechance="-0.5"/>', "non-negative"),
        ("mapgroupproto.xml", '<group name="Land_TestHut">', '<group name="Land_TestHut" lootmax="-1">', "non-negative"),
        ("mapgroupproto.xml", '<group name="Land_TestHut">', '<group name="Land_TestHut" lootmax="1.5">', "integer"),
        ("mapgroupproto.xml", 'pos="10 2 20"', 'pos="10 2"', "3 components"),
        ("mapgroupproto.xml", 'range="1.5"', 'range="nan"', "non-finite"),
        ("mapgrouppos.xml", ' a="0"', "", "a"),
        ("db/types.xml", '<usage name="UsageA"/>', '<usage name="UsageA" bogus="x"/>', "unexpected attribute"),
        ("db/types.xml", '<category name="CategoryA"/>', '<category name="CategoryA">unexpected</category>', "unexpected text"),
    ],
)
def test_malformed_xml_is_an_error_naming_file_and_element(tmp_path, filename, old, new, message):
    source = make_source(tmp_path)
    path = source / filename
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        run_parse(source, tmp_path / "out", dry_run=True)
    error_message = str(error.value).replace("\\", "/")
    assert filename in error_message
    assert message in error_message


@pytest.mark.parametrize(
    "filename,old,new,expected",
    [
        (
            "db/types.xml",
            "<nominal>5</nominal>",
            "<nominal>five</nominal>",
            ["type 'TestCrate'", "nominal", "'five'"],
        ),
        (
            "mapgroupproto.xml",
            'range="1.5"',
            'range="nan"',
            ["group 'Land_TestHut'", "container 'ContainerA'", "point 0", "non-finite"],
        ),
        (
            "mapgroupproto.xml",
            'rpy="0 0 90"/>',
            'rpy="0 0 90" dechance="-1"/>',
            ["group 'Land_TestHut'", "proxy 0", "-1"],
        ),
        (
            "mapgrouppos.xml",
            'pos="10 2 20"',
            'pos="10 2"',
            ["instance mapgroup_0", "land_testhut", "3 components"],
        ),
        (
            "mapgroupproto.xml",
            '<group name="Land_TestHut">',
            "<group>",
            ["group 0", "name"],
        ),
        (
            "mapgroupproto.xml",
            '<container name="ContainerA">',
            "<container>",
            ["group 'Land_TestHut'", "container 0", "name"],
        ),
    ],
)
def test_errors_identify_the_record_and_field(tmp_path, filename, old, new, expected):
    source = make_source(tmp_path)
    path = source / filename
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        run_parse(source, tmp_path / "out", dry_run=True)
    message = str(error.value)
    for part in expected:
        assert part in message


def test_structural_errors_include_bad_text_and_sibling_index(tmp_path):
    source = make_source(tmp_path)
    types_path = source / "db" / "types.xml"
    types_path.write_text(
        types_path.read_text(encoding="utf-8").replace("<types>", "<types>bad", 1),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as error:
        run_parse(source, tmp_path / "out-text", dry_run=True)
    assert "bad" in str(error.value)

    second_root = tmp_path / "second"
    second_root.mkdir()
    source = make_source(second_root)
    positions_path = source / "mapgrouppos.xml"
    positions_path.write_text(
        positions_path.read_text(encoding="utf-8").replace(
            "<map>", '<map><unexpected name="X"/>', 1
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as error:
        run_parse(source, tmp_path / "out-child", dry_run=True)
    assert "unexpected 0" in str(error.value)


@pytest.mark.parametrize(
    "tag,old",
    [("usage", '<usage name="UsageA"/>'), ("value", '<value name="ValueA"/>')],
)
def test_user_alias_name_counts_as_a_defined_limit(tmp_path, tag, old):
    source = make_source(tmp_path)
    path = source / "db" / "types.xml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(old, f'<{tag} name="UserA"/>', 1),
        encoding="utf-8",
    )
    report = run_parse(source, tmp_path / "out", dry_run=True)
    assert report["undefined_limits"] == []


@pytest.mark.parametrize("heading", ["359.995", "0.005", "360"])
def test_heading_difference_wraps_around_zero(tmp_path, heading):
    source = make_source(tmp_path)
    path = source / "mapgrouppos.xml"
    old = '<group name="land_testhut" pos="10 2 20" rpy="0 0 90" a="0"/>'
    new = f'<group name="land_testhut" pos="10 2 20" rpy="0 0 90" a="{heading}"/>'
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    report = run_parse(source, tmp_path / "out", dry_run=True)
    # The second fixture instance still has the intentional mismatch.
    assert report["heading_mismatches"] == 1


def test_tile_labels_and_named_tile_resolution(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    report = run_parse(source, output, dry_run=True)
    assert report["tile"] == "source"
    report = run_parse(source, output, bbox=[0, 0, 100, 100], dry_run=True)
    assert report["tile"] == "source_bbox"

    tiles_file = tmp_path / "tiles.json"
    tiles_file.write_text(json.dumps({"TestTile": {"bbox": [0, 0, 100, 100]}}), encoding="utf-8")
    report = run_parse(
        source, output, tile_name="TestTile", tiles_file=tiles_file, dry_run=True
    )
    assert report["tile"] == "TestTile"
    report = run_parse(source, output, sandbox=True, bbox=[0, 0, 100, 100], dry_run=True)
    assert report["tile"] == "1km_sandbox"
    assert not output.exists()


@pytest.mark.parametrize(
    "payload",
    [[], {"TestTile": None}, {"TestTile": {"bbox": [0, 1]}}],
)
def test_malformed_tiles_file_is_one_cli_error(tmp_path, capsys, payload):
    source = make_source(tmp_path)
    tiles_file = tmp_path / "tiles.json"
    tiles_file.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "out"
    exit_code = cle_main(
        [
            "parse",
            "--source-dir", str(source),
            "--output-dir", str(output),
            "--tile", "TestTile",
            "--tiles-file", str(tiles_file),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not output.exists()


def test_parse_cli_rejects_python_number_forms_in_bbox(tmp_path, capsys):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    exit_code = cle_main(
        [
            "parse",
            "--source-dir", str(source),
            "--output-dir", str(output),
            "--bbox", "1_5", "0", "100", "100",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not output.exists()


def test_unknown_xml_encoding_is_one_cli_error(tmp_path, capsys):
    source = make_source(tmp_path)
    path = source / "db" / "types.xml"
    path.write_bytes(
        b'<?xml version="1.0" encoding="NoSuchEncoding"?>\n' + TYPES_XML.encode("utf-8")
    )
    output = tmp_path / "out"
    exit_code = cle_main(
        ["parse", "--source-dir", str(source), "--output-dir", str(output)]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not output.exists()


def test_cli_argument_error_is_one_line(capsys):
    exit_code = cle_main(["parse", "--not-an-option"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err


def test_force_ignores_a_valid_cache(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    assert run_parse(source, output)["skipped"] is True
    assert run_parse(source, output, force=True)["skipped"] is False


def test_cache_without_defaults_statistic_is_a_miss(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    cache_path = output / ".cle_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    del cache["report"]["defaults"]
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert report["defaults"] == 2


@pytest.mark.parametrize("field,value", [("defaults", None), ("tile", "WrongTile")])
def test_cache_with_invalid_report_values_is_a_miss(tmp_path, field, value):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    cache_path = output / ".cle_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["report"][field] = value
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    report = run_parse(source, output)
    assert report["skipped"] is False
    assert report["defaults"] == 2


def test_foreign_output_folder_is_refused_on_dry_run(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "foreign"
    output.mkdir()
    (output / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrecognized output directory"):
        run_parse(source, output, dry_run=True)
    assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("dry_run", [False, True])
def test_output_parent_file_is_refused(tmp_path, dry_run):
    source = make_source(tmp_path)
    parent = tmp_path / "parent-file"
    parent.write_text("keep", encoding="utf-8")
    output = parent / "child" / "out"
    with pytest.raises(ValueError, match="output parent"):
        run_parse(source, output, dry_run=dry_run)
    assert parent.read_text(encoding="utf-8") == "keep"
    assert not output.exists()


def test_output_folder_refuses_symlink_and_folder_output(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    output.mkdir()
    (output / ".cle_cache.json").write_text("{}", encoding="utf-8")
    (output / "loot_types.json").mkdir()
    with pytest.raises(ValueError, match="unrecognized output directory"):
        run_parse(source, output, dry_run=True)

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    make_symlink_or_skip(link, target, target_is_directory=True)
    with pytest.raises(ValueError, match="unrecognized output directory"):
        run_parse(source, link, dry_run=True)


def test_case_colliding_prototypes_are_rejected(tmp_path):
    source = make_source(tmp_path)
    path = source / "mapgroupproto.xml"
    extra = """  <group name="land_testhut"><container name="OtherContainer"/></group>\n"""
    path.write_text(path.read_text(encoding="utf-8").replace("</prototype>", extra + "</prototype>"), encoding="utf-8")
    with pytest.raises(ValueError, match="case-insensitive"):
        run_parse(source, tmp_path / "out", dry_run=True)


def test_numeric_limits_are_enforced_by_models_and_schemas(tmp_path):
    source = make_source(tmp_path)
    output = tmp_path / "out"
    run_parse(source, output)
    types = read_output(output, "loot_types.json")
    groups = read_output(output, "loot_groups.json")

    bad_type = dict(types[0])
    bad_type["Nominal"] = -1
    with pytest.raises(ValueError):
        cle_models.LootTypeRow.model_validate(bad_type)
    type_schema = json.loads(
        (TOOLS_DIR / "schemas" / "loot_types.schema.json").read_text(encoding="utf-8")
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate([bad_type], type_schema)

    point = groups[0]["Containers"][0]["Points"][0]
    with pytest.raises(ValueError):
        cle_models.LootPoint.model_validate(dict(point, Height=-1))
    proxy = groups[0]["Proxies"][0]
    with pytest.raises(ValueError):
        cle_models.LootProxy.model_validate(dict(proxy, DeChance=-1))

    bad_groups = json.loads(json.dumps(groups))
    bad_groups[0]["Containers"][0]["Points"][0]["Range"] = -1
    group_schema = json.loads(
        (TOOLS_DIR / "schemas" / "loot_groups.schema.json").read_text(encoding="utf-8")
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_groups, group_schema)
    bad_groups = json.loads(json.dumps(groups))
    bad_groups[0]["DispatchDeChance"] = -1
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_groups, group_schema)


def test_classname_model_map_schema_requires_non_empty_strings():
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "classname_model_map.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate({"GroupA": "ModelA"}, schema)
    for bad_value in ({"GroupA": ""}, {"GroupA": 1}, ["ModelA"]):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad_value, schema)


def write_instances(path: Path, rows):
    payload = {"schema_version": 1, "tile": "TestTile", "instances": rows}
    path.write_text(json.dumps(payload), encoding="utf-8")


def instance(identifier, group, position):
    return {
        "id": identifier,
        "group": group,
        "position": position,
        "rpy": [0, 0, 90],
        "a": 0,
    }


def write_placements(path: Path, rows):
    objects = [
        {"id": identifier, "type": model, "position": position}
        for identifier, model, position in rows
    ]
    path.write_text(json.dumps({"tile": "TestTile", "objects": objects}), encoding="utf-8")


def test_verify_cli_default_radius():
    args = build_parser().parse_args(
        ["verify-instances", "--instances", "i", "--placements", "p", "--output", "o"]
    )
    assert args.radius == 0.05
    args = build_parser().parse_args(
        [
            "verify-instances", "--instances", "i", "--placements", "p", "--output", "o",
            "--radius", "0.5", "--min-match", "0.8",
        ]
    )
    assert args.radius == 0.5
    assert args.min_match == 0.8


def test_verify_full_match_and_vertical_offset(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 1, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 3, 0])])
    report = run_verify_instances(instances, placements, output)
    assert report["success"] is True
    assert report["verified"] == 1
    assert report["match_ratio"] == 1.0
    assert report["vertical_offset"]["min"] == 2
    assert report["single_instance_groups"] == ["GroupA"]
    assert "weak_groups" not in report
    assert "weak_evidence_groups" not in report
    assert "min_vertical_offset" not in report
    assert "unmatched_group_count" not in report
    assert "tie_count" not in report
    assert json.loads(output.read_text(encoding="utf-8")) == {"GroupA": "ModelA"}


def test_verify_neighbour_model_gets_one_vote_and_loses(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(
        instances,
        [
            instance("mapgroup_0", "GroupA", [0, 0, 0]),
            instance("mapgroup_1", "GroupA", [10, 0, 10]),
        ],
    )
    write_placements(
        placements,
        [
            ("p0", "ModelA", [0, 1, 0]),
            ("p1", "ModelA", [10, 1, 10]),
            ("p2", "ModelB", [0.1, 1, 0.1]),
        ],
    )
    report = run_verify_instances(instances, placements, output, radius=0.5)
    assert report["verified"] == 2
    assert report["model_map"] == {"GroupA": "ModelA"}
    assert report["ties"] == []


def test_verify_tie_breaks_by_distance_then_name(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(
        placements,
        [("p0", "ModelB", [-0.2, 2, 0]), ("p1", "ModelA", [0.2, 2, 0])],
    )
    report = run_verify_instances(instances, placements, output, radius=0.5)
    assert report["ties"] == ["GroupA"]
    assert report["model_map"] == {"GroupA": "ModelA"}
    assert report["vertical_offset"]["median"] == 2


def test_verify_below_threshold_and_zero_instances_do_not_write(tmp_path, capsys):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(
        instances,
        [
            instance("mapgroup_0", "GroupA", [0, 0, 0]),
            instance("mapgroup_1", "GroupA", [10, 0, 10]),
        ],
    )
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    exit_code = cle_main(
        [
            "verify-instances", "--instances", str(instances), "--placements", str(placements),
            "--output", str(output), "--min-match", "0.95",
        ]
    )
    assert exit_code == 1
    assert not output.exists()
    assert json.loads(capsys.readouterr().out)["match_ratio"] == 0.5

    write_instances(instances, [])
    report = run_verify_instances(instances, placements, output)
    assert report["success"] is False
    assert report["instances"] == 0
    assert not output.exists()


def test_verify_all_winning_pairs_and_dry_run(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 1, 0])])
    write_placements(
        placements,
        [("p0", "ModelA", [0, 3, 0]), ("p1", "ModelA", [0.1, 5, 0])],
    )
    dry = run_verify_instances(instances, placements, output, radius=0.5, dry_run=True)
    assert dry["success"] is True
    assert dry["verified"] == 1
    assert dry["vertical_offset"] == {"min": 2, "median": 3, "max": 4}
    assert not output.exists()

    report = run_verify_instances(instances, placements, output, radius=0.5)
    assert report["written"] is True
    assert report["vertical_offset"]["median"] == 3
    assert json.loads(output.read_text(encoding="utf-8")) == {"GroupA": "ModelA"}


def test_verify_multiple_objects_still_give_one_vote(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(
        instances,
        [
            instance("mapgroup_0", "GroupA", [0, 0, 0]),
            instance("mapgroup_1", "GroupA", [10, 0, 10]),
        ],
    )
    write_placements(
        placements,
        [
            ("p0", "ModelA", [0, 1, 0]),
            ("p1", "ModelA", [0.1, 1, 0]),
            ("p2", "ModelB", [0.2, 1, 0]),
            ("p3", "ModelB", [10, 1, 10]),
        ],
    )
    report = run_verify_instances(instances, placements, output, radius=0.5)
    # ModelA has two objects near one instance but only one vote.  ModelB
    # has votes from both instances and therefore wins.
    assert report["model_map"] == {"GroupA": "ModelB"}
    assert report["verified"] == 2
    assert report["ties"] == []


def test_verify_case_insensitive_models_use_first_placement_spelling(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(
        instances,
        [
            instance("mapgroup_0", "GroupA", [0, 0, 0]),
            instance("mapgroup_1", "GroupA", [10, 0, 10]),
        ],
    )
    write_placements(
        placements,
        [
            # This distant first occurrence still determines output spelling.
            ("p0", "Models/First", [100, 0, 100]),
            ("p1", "MODELS/FIRST", [0, 2, 0]),
            ("p2", "Models/First", [10, 2, 10]),
            ("p3", "OtherModel", [0.2, 2, 0]),
        ],
    )
    report = run_verify_instances(instances, placements, output, radius=0.5)
    assert report["model_map"] == {"GroupA": "Models/First"}
    assert report["verified"] == 2
    assert report["vertical_offset"] == {"min": 2.0, "median": 2.0, "max": 2.0}
    schema = json.loads(
        (TOOLS_DIR / "schemas" / "classname_model_map.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(json.loads(output.read_text(encoding="utf-8")), schema)


def test_verify_tie_breaks_by_mean_distance(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(
        placements,
        [("p0", "ModelB", [-0.1, 2, 0]), ("p1", "ModelA", [0.2, 2, 0])],
    )
    report = run_verify_instances(instances, placements, output, radius=0.5)
    assert report["ties"] == ["GroupA"]
    assert report["model_map"] == {"GroupA": "ModelB"}


def test_verify_unmatched_group_is_not_written_to_map(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(
        instances,
        [
            instance("mapgroup_0", "GroupA", [0, 0, 0]),
            instance("mapgroup_1", "GroupB", [20, 0, 20]),
        ],
    )
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    report = run_verify_instances(instances, placements, output, radius=0.5, min_match=0.5)
    assert report["success"] is True
    assert report["unmatched_groups"] == ["GroupB"]
    assert report["model_map"] == {"GroupA": "ModelA"}
    assert json.loads(output.read_text(encoding="utf-8")) == {"GroupA": "ModelA"}


def test_verify_overwrites_a_valid_existing_model_map(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    output.write_text('{"OldGroup": "OldModel"}', encoding="utf-8")
    report = run_verify_instances(instances, placements, output)
    assert report["written"] is True
    assert json.loads(output.read_text(encoding="utf-8")) == {"GroupA": "ModelA"}


@pytest.mark.parametrize("input_name", ["instances", "placements"])
def test_verify_refuses_output_that_is_an_input(tmp_path, input_name):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    output = instances if input_name == "instances" else placements
    output.write_text("not json", encoding="utf-8")
    before = output.read_bytes()
    with pytest.raises(ValueError, match="overwrite input"):
        run_verify_instances(instances, placements, output, dry_run=True)
    assert output.read_bytes() == before


def test_verify_refuses_hard_link_and_symlink_to_input(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "linked.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    before = instances.read_bytes()
    output.hardlink_to(instances)
    with pytest.raises(ValueError, match="overwrite input"):
        run_verify_instances(instances, placements, output)
    assert instances.read_bytes() == before
    output.unlink()
    make_symlink_or_skip(output, instances)
    with pytest.raises(ValueError, match="overwrite input"):
        run_verify_instances(instances, placements, output, dry_run=True)
    assert instances.read_bytes() == before


@pytest.mark.parametrize("contents", ['{"GroupA": 1}', '{"GroupA": ""}', "[]", "not json"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_verify_refuses_invalid_existing_output_without_changes(
    tmp_path, contents, dry_run
):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    output.write_text(contents, encoding="utf-8")
    before = output.read_bytes()
    with pytest.raises(ValueError, match="existing output"):
        run_verify_instances(instances, placements, output, dry_run=dry_run)
    assert output.read_bytes() == before


def test_verify_validation_error_is_one_line(tmp_path, capsys):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    instances.write_text("{}", encoding="utf-8")
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    exit_code = cle_main(
        [
            "verify-instances",
            "--instances", str(instances),
            "--placements", str(placements),
            "--output", str(output),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not output.exists()


def test_verify_cli_refused_output_exits_two_without_traceback(tmp_path, capsys):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    before = instances.read_bytes()
    exit_code = cle_main(
        [
            "verify-instances",
            "--instances", str(instances),
            "--placements", str(placements),
            "--output", str(instances),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert instances.read_bytes() == before


def test_verify_refuses_output_folder_and_symlink(tmp_path):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    output.mkdir()
    with pytest.raises(ValueError, match="output must be a file"):
        run_verify_instances(instances, placements, output)
    output.rmdir()
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    make_symlink_or_skip(output, target)
    with pytest.raises(ValueError, match="output symlink"):
        run_verify_instances(instances, placements, output)


@pytest.mark.parametrize(
    "kwargs",
    [{"radius": 0}, {"radius": -1}, {"radius": float("nan")}, {"min_match": -0.1}, {"min_match": 1.1}],
)
def test_verify_rejects_invalid_radius_and_threshold(tmp_path, kwargs):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    with pytest.raises(ValueError):
        run_verify_instances(instances, placements, output, **kwargs)
    assert not output.exists()


@pytest.mark.parametrize("option", ["--radius", "--min-match"])
def test_verify_cli_rejects_python_number_forms(tmp_path, capsys, option):
    instances = tmp_path / "instances.json"
    placements = tmp_path / "placements.json"
    output = tmp_path / "map.json"
    write_instances(instances, [instance("mapgroup_0", "GroupA", [0, 0, 0])])
    write_placements(placements, [("p0", "ModelA", [0, 1, 0])])
    exit_code = cle_main(
        [
            "verify-instances",
            "--instances", str(instances),
            "--placements", str(placements),
            "--output", str(output),
            option, "1_5",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert len(captured.err.splitlines()) == 1
    assert "Traceback" not in captured.err
    assert not output.exists()
