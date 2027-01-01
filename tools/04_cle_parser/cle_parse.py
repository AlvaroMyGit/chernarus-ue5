"""Strict parsers and the cached ``parse`` command for DayZ CLE XML files.

Only the five documented XML inputs are read.  The parser deliberately keeps
raw DayZ numbers and spellings in the output; in particular, it does not
repair unusual lifetime values or convert instance rotations to UE axes.
"""

from __future__ import annotations

import math
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# Make the sibling extraction tools available when this file is executed as a
# script as well as when tests put several tool directories on sys.path.
_EXTRACT_DIR = Path(__file__).resolve().parents[1] / "01_extract"
if str(_EXTRACT_DIR) not in sys.path:
    sys.path.insert(0, str(_EXTRACT_DIR))

from common import load_cache, save_cache, sha256_file, write_json
from pipeline import in_bbox
from tiles import load_tiles, resolve_tile

from cle_models import (
    CLE_INPUT_FILENAMES,
    CLE_OUTPUT_FILENAMES,
    CLEDefault,
    CLEInput,
    CLELimits,
    CLEManifest,
    CLEOutput,
    CLEStatistics,
    CLEUserAliases,
    LootContainer,
    LootGroupRow,
    LootInstance,
    LootInstancesManifest,
    LootPoint,
    LootProxy,
    LootTypeRow,
)

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE_DIR = REPO_ROOT / "raw_data/cle/chernarusplus"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "staging/cle"
CACHE_FILENAME = ".cle_cache.json"
INPUT_FILENAMES = CLE_INPUT_FILENAMES
OUTPUT_FILENAMES = CLE_OUTPUT_FILENAMES
TYPE_FLAGS = (
    "count_in_cargo",
    "count_in_hoarder",
    "count_in_map",
    "count_in_player",
    "crafted",
    "deloot",
)
_INTEGER = re.compile(r"^[+-]?[0-9]+$")


def _fail(path: Path, element: str, message: str) -> None:
    raise ValueError(f"{path}: {element}: {message}")


def _read_xml(path: Path) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as error:
        raise ValueError(f"{path}: XML: {error}") from error
    return root


def _check_root(root: ET.Element, expected: str, path: Path) -> None:
    if root.tag != expected:
        _fail(path, root.tag, f"expected root element <{expected}>")


def _check_attributes(element: ET.Element, allowed: Iterable[str], path: Path) -> None:
    allowed_set = set(allowed)
    for attribute in element.attrib:
        if attribute not in allowed_set:
            _fail(path, element.tag, f"unexpected attribute {attribute!r}")


def _check_leaf(element: ET.Element, path: Path, allow_text: bool = False) -> None:
    if len(element):
        _fail(path, element.tag, "unexpected child element")
    if not allow_text and element.text and element.text.strip():
        _fail(path, element.tag, "unexpected text content")


def _required_child(parent: ET.Element, tag: str, path: Path) -> ET.Element:
    matches = [child for child in parent if child.tag == tag]
    if len(matches) != 1:
        _fail(path, parent.tag, f"expected exactly one <{tag}> child, found {len(matches)}")
    return matches[0]


def _optional_child(parent: ET.Element, tag: str, path: Path, maximum: int = 1) -> List[ET.Element]:
    matches = [child for child in parent if child.tag == tag]
    if len(matches) > maximum:
        _fail(path, parent.tag, f"expected at most {maximum} <{tag}> children")
    return matches


def _check_children(parent: ET.Element, allowed: Iterable[str], path: Path) -> None:
    if parent.text and parent.text.strip():
        _fail(path, parent.tag, "unexpected text content")
    allowed_set = set(allowed)
    for child in parent:
        if child.tail and child.tail.strip():
            _fail(path, child.tag, "unexpected text content")
        if child.tag not in allowed_set:
            _fail(path, child.tag, f"unexpected child of <{parent.tag}>")


def _name(element: ET.Element, path: Path) -> str:
    value = element.get("name")
    if value is None or not value.strip():
        _fail(path, element.tag, "missing or empty name attribute")
    return value.strip()


def _integer_text(value: Optional[str], path: Path, element: str) -> int:
    if value is None or not _INTEGER.fullmatch(value.strip()):
        _fail(path, element, f"expected an integer, got {value!r}")
    return int(value.strip(), 10)


def _float_value(value: Optional[str], path: Path, element: str) -> float:
    if value is None:
        _fail(path, element, "missing numeric value")
    try:
        result = float(value.strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path}: {element}: expected a number, got {value!r}") from error
    if not math.isfinite(result):
        _fail(path, element, f"non-finite number {value!r}")
    return result


def _float_attribute(element: ET.Element, attribute: str, path: Path, required: bool = True) -> Optional[float]:
    value = element.get(attribute)
    if value is None:
        if required:
            _fail(path, element.tag, f"missing {attribute!r} attribute")
        return None
    return _float_value(value, path, f"{element.tag}[@{attribute}]")


def _flag_text(value: Optional[str], path: Path, element: str) -> bool:
    if value is None or value.strip() not in ("0", "1"):
        _fail(path, element, f"unknown flag value {value!r}; expected '0' or '1'")
    return value.strip() == "1"


def _nonnegative_int_attribute(
    element: ET.Element, attribute: str, path: Path
) -> Optional[int]:
    value = element.get(attribute)
    if value is None:
        return None
    result = _integer_text(value, path, f"{element.tag}[@{attribute}]")
    if result < 0:
        _fail(path, f"{element.tag}[@{attribute}]", "expected a non-negative integer")
    return result


def _vector_attribute(element: ET.Element, attribute: str, path: Path) -> List[float]:
    value = element.get(attribute)
    if value is None:
        _fail(path, element.tag, f"missing {attribute!r} attribute")
    parts = value.split()
    if len(parts) != 3:
        _fail(path, f"{element.tag}[@{attribute}]", f"expected 3 components, got {len(parts)}")
    return [_float_value(part, path, f"{element.tag}[@{attribute}]") for part in parts]


def _name_list(
    parent: ET.Element, tag: str, path: Path, allow_repeated: bool = False
) -> List[str]:
    result: List[str] = []
    seen = set()
    for child in parent:
        if child.tag != tag:
            continue
        _check_attributes(child, {"name"}, path)
        _check_leaf(child, path)
        value = _name(child, path)
        key = value.lower()
        if key in seen and not allow_repeated:
            _fail(path, f"{tag}[name={value!r}]", "duplicate name")
        seen.add(key)
        result.append(value)
    return result


def _parse_type(path: Path, element: ET.Element) -> LootTypeRow:
    _check_attributes(element, {"name"}, path)
    _check_children(
        element,
        {"nominal", "lifetime", "restock", "min", "quantmin", "quantmax", "cost", "flags", "category", "usage", "value", "tag"},
        path,
    )
    name = _name(element, path)
    scalar_tags = ("nominal", "lifetime", "restock", "min", "quantmin", "quantmax", "cost")
    values: Dict[str, int] = {}
    for tag in scalar_tags:
        child = _required_child(element, tag, path)
        _check_attributes(child, set(), path)
        _check_leaf(child, path, allow_text=True)
        values[tag] = _integer_text(child.text, path, tag)

    flags = _required_child(element, "flags", path)
    _check_attributes(flags, set(TYPE_FLAGS), path)
    _check_leaf(flags, path)
    flag_values: Dict[str, bool] = {}
    for tag in TYPE_FLAGS:
        if tag not in flags.attrib:
            _fail(path, f"flags[@{tag}]", "missing required flag attribute")
        flag_values[tag] = _flag_text(
            flags.attrib[tag], path, f"flags[@{tag}]"
        )

    categories = _optional_child(element, "category", path)
    if len(categories) > 1:
        _fail(path, "category", "expected at most one category")
    category = ""
    if categories:
        _check_attributes(categories[0], {"name"}, path)
        _check_leaf(categories[0], path)
        category = _name(categories[0], path)

    return LootTypeRow(
        Name=name,
        Nominal=values["nominal"],
        Min=values["min"],
        Lifetime=values["lifetime"],
        Restock=values["restock"],
        QuantMin=values["quantmin"],
        QuantMax=values["quantmax"],
        Cost=values["cost"],
        bCountInCargo=flag_values["count_in_cargo"],
        bCountInHoarder=flag_values["count_in_hoarder"],
        bCountInMap=flag_values["count_in_map"],
        bCountInPlayer=flag_values["count_in_player"],
        bCrafted=flag_values["crafted"],
        bDeloot=flag_values["deloot"],
        Category=category,
        Usages=_name_list(element, "usage", path),
        Values=_name_list(element, "value", path),
        Tags=_name_list(element, "tag", path),
    )


def parse_types(path: Path) -> List[LootTypeRow]:
    """Parse ``types.xml`` without changing any of its integer values."""

    path = Path(path)
    root = _read_xml(path)
    _check_root(root, "types", path)
    _check_attributes(root, set(), path)
    _check_children(root, {"type"}, path)
    result: List[LootTypeRow] = []
    seen = set()
    for element in root:
        row = _parse_type(path, element)
        key = row.Name.lower()
        if key in seen:
            _fail(path, f"type[name={row.Name!r}]", "duplicate name")
        seen.add(key)
        result.append(row)
    return result


def _parse_limit_list(container: ET.Element, child_tag: str, path: Path) -> List[str]:
    _check_attributes(container, set(), path)
    _check_children(container, {child_tag}, path)
    return _name_list(container, child_tag, path)


def parse_limits(path: Path) -> CLELimits:
    """Read the four base limit lists in their original file order."""

    path = Path(path)
    root = _read_xml(path)
    _check_root(root, "lists", path)
    _check_attributes(root, set(), path)
    _check_children(root, {"categories", "tags", "usageflags", "valueflags"}, path)
    categories = _required_child(root, "categories", path)
    tags = _required_child(root, "tags", path)
    usageflags = _required_child(root, "usageflags", path)
    valueflags = _required_child(root, "valueflags", path)
    return CLELimits(
        categories=_parse_limit_list(categories, "category", path),
        tags=_parse_limit_list(tags, "tag", path),
        usageflags=_parse_limit_list(usageflags, "usage", path),
        valueflags=_parse_limit_list(valueflags, "value", path),
    )


def _parse_user_list(container: ET.Element, child_tag: str, path: Path) -> Dict[str, List[str]]:
    _check_attributes(container, set(), path)
    _check_children(container, {"user"}, path)
    result: Dict[str, List[str]] = {}
    seen_users = set()
    for user in container:
        _check_attributes(user, {"name"}, path)
        _check_children(user, {child_tag}, path)
        user_name = _name(user, path)
        user_key = user_name.lower()
        if user_key in seen_users:
            _fail(path, f"user[name={user_name!r}]", "duplicate name")
        seen_users.add(user_key)
        aliases = _name_list(user, child_tag, path)
        result[user_name] = aliases
    return result


def parse_user_limits(path: Path) -> CLEUserAliases:
    """Read named usage/value aliases from the user limits file."""

    path = Path(path)
    root = _read_xml(path)
    _check_root(root, "user_lists", path)
    _check_attributes(root, set(), path)
    _check_children(root, {"usageflags", "valueflags"}, path)
    usageflags = _required_child(root, "usageflags", path)
    valueflags = _required_child(root, "valueflags", path)
    return CLEUserAliases(
        usageflags=_parse_user_list(usageflags, "usage", path),
        valueflags=_parse_user_list(valueflags, "value", path),
    )


def parse_limits_files(base_path: Path, user_path: Path) -> Tuple[CLELimits, CLEUserAliases]:
    return parse_limits(base_path), parse_user_limits(user_path)


def _parse_default(path: Path, element: ET.Element) -> CLEDefault:
    allowed = {"name", "lootmax", "enabled", "de", "width", "height"}
    _check_attributes(element, allowed, path)
    _check_leaf(element, path)
    name = _name(element, path)
    values = {key: element.attrib.get(key) for key in allowed - {"name"}}
    return CLEDefault(name=name, **values)


def _parse_point(path: Path, element: ET.Element) -> LootPoint:
    _check_attributes(element, {"pos", "range", "height", "flags"}, path)
    _check_leaf(element, path)
    return LootPoint(
        Position=_vector_attribute(element, "pos", path),
        Range=_float_attribute(element, "range", path),
        Height=_float_attribute(element, "height", path),
        Flags=_nonnegative_int_attribute(element, "flags", path),
    )


def _parse_container(path: Path, element: ET.Element) -> LootContainer:
    _check_attributes(element, {"name", "lootmax"}, path)
    _check_children(element, {"category", "tag", "point"}, path)
    name = _name(element, path)
    lootmax = _nonnegative_int_attribute(element, "lootmax", path)
    categories = _name_list(element, "category", path, allow_repeated=True)
    tags = _name_list(element, "tag", path)
    points = []
    for point in element:
        if point.tag == "point":
            points.append(_parse_point(path, point))
    return LootContainer(
        Name=name,
        LootMax=lootmax,
        Categories=categories,
        Tags=tags,
        Points=points,
    )


def _parse_proxy(path: Path, element: ET.Element) -> LootProxy:
    _check_attributes(element, {"type", "pos", "rpy", "dechance"}, path)
    _check_leaf(element, path)
    proxy_type = element.get("type")
    if proxy_type is None or not proxy_type.strip():
        _fail(path, "proxy", "missing or empty type attribute")
    return LootProxy(
        Type=proxy_type.strip(),
        Position=_vector_attribute(element, "pos", path),
        Rpy=_vector_attribute(element, "rpy", path),
        DeChance=_float_attribute(element, "dechance", path, required=False),
    )


def _parse_group(path: Path, element: ET.Element) -> LootGroupRow:
    _check_attributes(element, {"name", "lootmax"}, path)
    _check_children(element, {"usage", "container", "dispatch"}, path)
    name = _name(element, path)
    lootmax = _nonnegative_int_attribute(element, "lootmax", path)
    usages = _name_list(element, "usage", path)

    container_elements = [child for child in element if child.tag == "container"]
    if not container_elements:
        _fail(path, f"group[name={name!r}]", "expected at least one container")
    containers = []
    seen_containers = set()
    for container in container_elements:
        row = _parse_container(path, container)
        key = row.Name.lower()
        if key in seen_containers:
            _fail(path, f"container[name={row.Name!r}]", "duplicate name")
        seen_containers.add(key)
        containers.append(row)

    dispatch_elements = _optional_child(element, "dispatch", path)
    dispatch_chance: Optional[float] = None
    proxies: List[LootProxy] = []
    if dispatch_elements:
        dispatch = dispatch_elements[0]
        _check_attributes(dispatch, {"dechance"}, path)
        _check_children(dispatch, {"proxy"}, path)
        dispatch_chance = _float_attribute(dispatch, "dechance", path, required=False)
        proxies = [_parse_proxy(path, proxy) for proxy in dispatch if proxy.tag == "proxy"]

    return LootGroupRow(
        Name=name,
        LootMax=lootmax,
        Usages=usages,
        Containers=containers,
        DispatchDeChance=dispatch_chance,
        Proxies=proxies,
    )


def parse_prototype(path: Path) -> Tuple[List[LootGroupRow], List[CLEDefault]]:
    """Parse groups and retain the raw default attribute entries."""

    path = Path(path)
    root = _read_xml(path)
    _check_root(root, "prototype", path)
    _check_attributes(root, set(), path)
    _check_children(root, {"defaults", "group"}, path)
    defaults_element = _required_child(root, "defaults", path)
    _check_attributes(defaults_element, set(), path)
    _check_children(defaults_element, {"default"}, path)
    defaults = [_parse_default(path, element) for element in defaults_element]

    groups: List[LootGroupRow] = []
    seen_groups = set()
    for element in root:
        if element.tag != "group":
            continue
        group = _parse_group(path, element)
        key = group.Name.lower()
        if key in seen_groups:
            _fail(path, f"group[name={group.Name!r}]", "duplicate name after case-insensitive join")
        seen_groups.add(key)
        groups.append(group)
    return groups, defaults


def parse_mapgrouppos(path: Path) -> List[LootInstance]:
    """Parse instances, assigning IDs from the unfiltered file index."""

    path = Path(path)
    root = _read_xml(path)
    _check_root(root, "map", path)
    _check_attributes(root, set(), path)
    _check_children(root, {"group"}, path)
    result: List[LootInstance] = []
    for index, element in enumerate(root):
        _check_attributes(element, {"name", "pos", "rpy", "a"}, path)
        _check_leaf(element, path)
        name = _name(element, path)
        result.append(
            LootInstance(
                id=f"mapgroup_{index}",
                group=name,
                position=_vector_attribute(element, "pos", path),
                rpy=_vector_attribute(element, "rpy", path),
                a=_float_attribute(element, "a", path),
            )
        )
    return result


@dataclass
class ParsedCLE:
    types: List[LootTypeRow]
    groups: List[LootGroupRow]
    instances: List[LootInstance]
    limits: CLELimits
    user_aliases: CLEUserAliases
    defaults: List[CLEDefault]
    input_hashes: Dict[str, str]
    statistics: CLEStatistics


def _hash_inputs(source_dir: Path) -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    for filename in INPUT_FILENAMES:
        path = source_dir / filename
        if not path.is_file():
            raise ValueError(f"{path}: input file is missing")
        hashes[filename] = sha256_file(path)
    return hashes


def _heading_mismatch(instance: LootInstance) -> bool:
    expected = (90.0 - instance.rpy[2]) % 360.0
    difference = (instance.a - expected + 180.0) % 360.0 - 180.0
    return abs(difference) > 0.01


def _defined_limit_names(limits: CLELimits, aliases: CLEUserAliases) -> Dict[str, set[str]]:
    return {
        "category": set(limits.categories),
        "tag": set(limits.tags),
        "usage": set(limits.usageflags)
        | {name for values in aliases.usageflags.values() for name in values},
        "value": set(limits.valueflags)
        | {name for values in aliases.valueflags.values() for name in values},
    }


def _used_limit_names(types: Sequence[LootTypeRow], groups: Sequence[LootGroupRow]) -> set[Tuple[str, str]]:
    used: set[Tuple[str, str]] = set()
    for row in types:
        if row.Category:
            used.add(("category", row.Category))
        used.update(("usage", name) for name in row.Usages)
        used.update(("value", name) for name in row.Values)
        used.update(("tag", name) for name in row.Tags)
    for group in groups:
        used.update(("usage", name) for name in group.Usages)
        for container in group.Containers:
            used.update(("category", name) for name in container.Categories)
            used.update(("tag", name) for name in container.Tags)
    return used


def parse_source(source_dir: Path, input_hashes: Optional[Dict[str, str]] = None) -> ParsedCLE:
    """Parse and cross-check every input before any output is written."""

    source_dir = Path(source_dir)
    hashes = input_hashes or _hash_inputs(source_dir)
    types = parse_types(source_dir / "db" / "types.xml")
    limits, aliases = parse_limits_files(
        source_dir / "cfglimitsdefinition.xml",
        source_dir / "cfglimitsdefinitionuser.xml",
    )
    groups, defaults = parse_prototype(source_dir / "mapgroupproto.xml")
    raw_instances = parse_mapgrouppos(source_dir / "mapgrouppos.xml")

    groups_by_name = {group.Name.lower(): group for group in groups}
    type_names = {row.Name for row in types}
    instances: List[LootInstance] = []
    used_groups = set()
    case_corrected = 0
    without_group = 0
    heading_mismatches = 0
    for raw in raw_instances:
        key = raw.group.lower()
        group = groups_by_name.get(key)
        output_group = raw.group
        if group is None:
            without_group += 1
        else:
            used_groups.add(key)
            output_group = group.Name
            if raw.group != group.Name:
                case_corrected += 1
        if _heading_mismatch(raw):
            heading_mismatches += 1
        instances.append(raw.model_copy(update={"group": output_group}))

    defined = _defined_limit_names(limits, aliases)
    undefined = {
        name
        for kind, name in _used_limit_names(types, groups)
        if name not in defined[kind]
    }
    proxy_types = {
        proxy.Type
        for group in groups
        for proxy in group.Proxies
        if proxy.Type not in type_names
    }
    statistics = CLEStatistics(
        types=len(types),
        groups=len(groups),
        containers=sum(len(group.Containers) for group in groups),
        points=sum(len(container.Points) for group in groups for container in group.Containers),
        proxies=sum(len(group.Proxies) for group in groups),
        instances_in=len(raw_instances),
        instances_out=len(raw_instances),
        types_min_above_nominal=sum(row.Min > row.Nominal for row in types),
        containers_without_points=sum(
            not container.Points for group in groups for container in group.Containers
        ),
        case_corrected_instances=case_corrected,
        instances_without_group=without_group,
        unused_groups=sum(group.Name.lower() not in used_groups for group in groups),
        heading_mismatches=heading_mismatches,
        repeated_container_categories=sum(
            len(container.Categories)
            - len({name.lower() for name in container.Categories})
            for group in groups
            for container in group.Containers
        ),
        undefined_limits=sorted(undefined),
        proxy_types_not_in_types=sorted(proxy_types),
    )
    return ParsedCLE(
        types=types,
        groups=groups,
        instances=instances,
        limits=limits,
        user_aliases=aliases,
        defaults=defaults,
        input_hashes=hashes,
        statistics=statistics,
    )


def _canonical_bbox(bbox: Optional[Sequence[float]]) -> Optional[List[float]]:
    if bbox is None:
        return None
    if len(bbox) != 4:
        raise ValueError("bbox must contain minX minZ maxX maxZ")
    values = [_float_value(str(value), Path("<bbox>"), "bbox") for value in bbox]
    if values[0] > values[2] or values[1] > values[3]:
        raise ValueError("bbox minimums must not exceed maximums")
    return values


def build_cle_outputs(parsed: ParsedCLE, tile: str, bbox: Optional[Sequence[float]] = None) -> Dict[str, object]:
    """Build all four output payloads and their report in memory."""

    bbox = _canonical_bbox(bbox)
    selected = [
        instance
        for instance in parsed.instances
        if bbox is None or in_bbox(instance.position, bbox)
    ]
    instances_manifest = LootInstancesManifest(
        schema_version=SCHEMA_VERSION,
        tile=tile,
        instances=selected,
    )
    statistics = parsed.statistics.model_copy(update={"instances_out": len(selected)})
    statistics = CLEStatistics.model_validate(statistics.model_dump())

    # Validate every row again at the output boundary, rather than relying on
    # the constructors used by the XML readers.
    type_rows = [LootTypeRow.model_validate(row.model_dump()).model_dump(mode="json") for row in parsed.types]
    group_rows = [LootGroupRow.model_validate(row.model_dump()).model_dump(mode="json") for row in parsed.groups]
    instance_payload = instances_manifest.model_dump(mode="json")
    LootInstancesManifest.model_validate(instance_payload)

    input_entries = {
        filename: CLEInput(file=filename, sha256=parsed.input_hashes[filename]).model_dump(mode="json")
        for filename in INPUT_FILENAMES
    }
    row_counts = {
        "loot_types.json": len(type_rows),
        "loot_groups.json": len(group_rows),
        "loot_instances.json": len(selected),
        # The manifest is a single top-level object, so its row count is one.
        "cle_manifest.json": 1,
    }
    output_entries = {
        filename: CLEOutput(file=filename, rows=row_counts[filename]).model_dump(mode="json")
        for filename in OUTPUT_FILENAMES
    }
    manifest = CLEManifest(
        schema_version=SCHEMA_VERSION,
        tile=tile,
        bbox=bbox,
        inputs=input_entries,
        outputs=output_entries,
        limits=parsed.limits,
        user_aliases=parsed.user_aliases,
        defaults=parsed.defaults,
        statistics=statistics,
    )
    # Missing optional XML values, including default lootmax, are explicit
    # nulls rather than zero or omitted fields.
    manifest_payload = manifest.model_dump(mode="json")
    CLEManifest.model_validate(manifest_payload)

    report = {
        "command": "parse",
        "tile": tile,
        "bbox": bbox,
        "schema_version": SCHEMA_VERSION,
        **statistics.model_dump(mode="json"),
        "dry_run": False,
        "skipped": False,
    }
    return {
        "loot_types.json": type_rows,
        "loot_groups.json": group_rows,
        "loot_instances.json": instance_payload,
        "cle_manifest.json": manifest_payload,
        "report": report,
    }


def _read_own_cache(cache_path: Path) -> Optional[dict]:
    """Return a current cache, or ``None`` when the next run must rebuild."""

    if not cache_path.is_file() or cache_path.is_symlink():
        return None
    try:
        value = load_cache(cache_path)
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    version = value.get("schema_version")
    if version is None and isinstance(value.get("request"), dict):
        # Caches written by the previous layout kept the version in request.
        version = value["request"].get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != SCHEMA_VERSION:
        return None
    return value


def _check_output_folder(output_dir: Path) -> Optional[dict]:
    if not output_dir.exists():
        return None
    if not output_dir.is_dir():
        raise ValueError(f"output must be a directory: {output_dir}")
    if not any(output_dir.iterdir()):
        return None

    cache_path = output_dir / CACHE_FILENAME
    if not cache_path.is_file() or cache_path.is_symlink():
        raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    allowed_entries = set(OUTPUT_FILENAMES) | {CACHE_FILENAME}
    if {entry.name for entry in output_dir.iterdir()} - allowed_entries:
        raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    for filename in OUTPUT_FILENAMES:
        path = output_dir / filename
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    # The marker, not the cache's contents, establishes ownership.  A damaged
    # or old cache therefore becomes a miss instead of blocking recovery.
    return _read_own_cache(cache_path)


def _cache_hit(
    cache: Optional[dict],
    request: dict,
    output_dir: Path,
) -> Optional[dict]:
    if not cache or cache.get("request") != request:
        return None
    output_metadata = cache.get("outputs")
    report = cache.get("report")
    if not isinstance(output_metadata, dict) or not isinstance(report, dict):
        return None
    required_report = {
        "command", "tile", "bbox", "schema_version", "source_dir", "output_dir",
        "dry_run", "skipped",
    } | set(CLEStatistics.model_fields)
    if not required_report.issubset(report) or report.get("command") != "parse":
        return None
    if (
        isinstance(report.get("schema_version"), bool)
        or not isinstance(report.get("schema_version"), int)
        or report.get("schema_version") != SCHEMA_VERSION
        or report.get("dry_run") is not False
    ):
        return None
    for filename in OUTPUT_FILENAMES:
        path = output_dir / filename
        metadata = output_metadata.get(filename)
        if not path.is_file() or not isinstance(metadata, dict):
            return None
        try:
            if path.stat().st_size != metadata.get("size") or sha256_file(path) != metadata.get("sha256"):
                return None
        except OSError:
            return None
    result = dict(report)
    result["skipped"] = True
    return result


def run_parse(
    source_dir: Path = DEFAULT_SOURCE_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    tile_name: Optional[str] = None,
    bbox: Optional[Sequence[float]] = None,
    sandbox: bool = False,
    tiles: Optional[dict] = None,
    tiles_file: Optional[Path] = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Run the cached parse command and return its JSON-serializable report."""

    source_dir = Path(source_dir)
    output_dir = Path(output_dir)
    bbox = _canonical_bbox(bbox)
    if tiles_file is not None:
        tiles = load_tiles(Path(tiles_file))
    elif tiles is None and tile_name is not None:
        tiles = load_tiles()
    tiles = tiles or {}
    tile, resolved_bbox = resolve_tile(source_dir.name, tile_name, bbox, sandbox, tiles)
    resolved_bbox = _canonical_bbox(resolved_bbox)
    input_hashes = _hash_inputs(source_dir)
    request = {
        "input_sha256": input_hashes,
        "tile": tile,
        "bbox": resolved_bbox,
        "schema_version": SCHEMA_VERSION,
    }

    cache_path = output_dir / CACHE_FILENAME
    cached = None
    if not dry_run:
        cached = _check_output_folder(output_dir)
        if not force:
            hit = _cache_hit(cached, request, output_dir)
            if hit is not None:
                return hit

    parsed = parse_source(source_dir, input_hashes)
    built = build_cle_outputs(parsed, tile, resolved_bbox)
    report = dict(built["report"])
    report.update(
        {
            "source_dir": str(source_dir),
            "output_dir": str(output_dir),
            "dry_run": bool(dry_run),
            "skipped": False,
        }
    )
    if dry_run:
        return report

    # All XML and all four payloads have been validated by this point.  Write
    # the ownership marker before the first output so an interrupted first run
    # is also recognized and rebuilt on the next invocation.
    output_dir.mkdir(parents=True, exist_ok=True)
    save_cache(cache_path, {"schema_version": SCHEMA_VERSION})
    for filename in OUTPUT_FILENAMES:
        write_json(output_dir / filename, built[filename])
    output_metadata = {
        filename: {
            "size": (output_dir / filename).stat().st_size,
            "sha256": sha256_file(output_dir / filename),
        }
        for filename in OUTPUT_FILENAMES
    }
    save_cache(
        cache_path,
        {
            "schema_version": SCHEMA_VERSION,
            "request": request,
            "report": report,
            "outputs": output_metadata,
        },
    )
    return report
