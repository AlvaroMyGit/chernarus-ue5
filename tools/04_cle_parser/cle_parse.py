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
_NUMBER = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)


def _fail(path: Path, element: str, message: str, context: str = "") -> None:
    location = f"{context}: " if context else ""
    raise ValueError(f"{path}: {location}{element}: {message}")


def _read_xml(path: Path) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError, LookupError, UnicodeError, ValueError) as error:
        raise ValueError(f"{path}: XML: {error}") from error
    return root


def _check_root(root: ET.Element, expected: str, path: Path) -> None:
    if root.tag != expected:
        _fail(path, root.tag, f"expected root element <{expected}>")


def _check_attributes(
    element: ET.Element, allowed: Iterable[str], path: Path, context: str = ""
) -> None:
    allowed_set = set(allowed)
    for attribute in element.attrib:
        if attribute not in allowed_set:
            _fail(
                path,
                element.tag,
                f"unexpected attribute {attribute!r} with value {element.attrib[attribute]!r}",
                context,
            )


def _check_leaf(
    element: ET.Element, path: Path, allow_text: bool = False, context: str = ""
) -> None:
    if len(element):
        _fail(path, element.tag, "unexpected child element", context)
    if not allow_text and element.text and element.text.strip():
        _fail(
            path,
            element.tag,
            f"unexpected text content {element.text!r}",
            context,
        )


def _required_child(
    parent: ET.Element, tag: str, path: Path, context: str = ""
) -> ET.Element:
    matches = [child for child in parent if child.tag == tag]
    if len(matches) != 1:
        _fail(
            path,
            parent.tag,
            f"expected exactly one <{tag}> child, found {len(matches)}",
            context,
        )
    return matches[0]


def _optional_child(
    parent: ET.Element,
    tag: str,
    path: Path,
    maximum: int = 1,
    context: str = "",
) -> List[ET.Element]:
    matches = [child for child in parent if child.tag == tag]
    if len(matches) > maximum:
        _fail(
            path,
            parent.tag,
            f"expected at most {maximum} <{tag}> children",
            context,
        )
    return matches


def _check_children(
    parent: ET.Element, allowed: Iterable[str], path: Path, context: str = ""
) -> None:
    if parent.text and parent.text.strip():
        _fail(
            path,
            parent.tag,
            f"unexpected text content {parent.text!r}",
            context,
        )
    allowed_set = set(allowed)
    for child_index, child in enumerate(parent):
        child_context = (
            f"{context} {child.tag} {child_index}"
            if context
            else f"{child.tag} {child_index}"
        )
        if child.tail and child.tail.strip():
            _fail(
                path,
                child.tag,
                f"unexpected text content {child.tail!r}",
                child_context,
            )
        if child.tag not in allowed_set:
            _fail(
                path,
                child.tag,
                f"unexpected child of <{parent.tag}>",
                child_context,
            )


def _name(element: ET.Element, path: Path, context: str = "") -> str:
    value = element.get("name")
    if value is None or not value.strip():
        _fail(
            path,
            "name",
            f"missing or empty name attribute, got {value!r}",
            context,
        )
    return value.strip()


def _integer_text(
    value: Optional[str], path: Path, element: str, context: str = ""
) -> int:
    if value is None or not _INTEGER.fullmatch(value.strip()):
        _fail(path, element, f"expected an integer, got {value!r}", context)
    return int(value.strip(), 10)


def _float_value(
    value: Optional[str], path: Path, element: str, context: str = ""
) -> float:
    if value is None:
        _fail(path, element, "missing numeric value", context)
    text = value.strip()
    if not _NUMBER.fullmatch(text):
        # Keep the useful non-finite diagnostic while rejecting Python-only
        # number forms such as 1_5 and hexadecimal notation.
        try:
            parsed = float(text)
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None and not math.isfinite(parsed):
            _fail(path, element, f"non-finite number {value!r}", context)
        _fail(path, element, f"expected a number, got {value!r}", context)
    result = float(text)
    if not math.isfinite(result):
        _fail(path, element, f"non-finite number {value!r}", context)
    return result


def _float_attribute(
    element: ET.Element,
    attribute: str,
    path: Path,
    required: bool = True,
    context: str = "",
    nonnegative: bool = False,
) -> Optional[float]:
    value = element.get(attribute)
    if value is None:
        if required:
            _fail(path, element.tag, f"missing {attribute!r} attribute", context)
        return None
    result = _float_value(
        value, path, f"{element.tag}[@{attribute}]", context
    )
    if nonnegative and result < 0:
        _fail(
            path,
            f"{element.tag}[@{attribute}]",
            f"expected a non-negative number, got {value!r}",
            context,
        )
    return result


def _flag_text(
    value: Optional[str], path: Path, element: str, context: str = ""
) -> bool:
    if value is None or value.strip() not in ("0", "1"):
        _fail(
            path,
            element,
            f"unknown flag value {value!r}; expected '0' or '1'",
            context,
        )
    return value.strip() == "1"


def _nonnegative_int_attribute(
    element: ET.Element, attribute: str, path: Path, context: str = ""
) -> Optional[int]:
    value = element.get(attribute)
    if value is None:
        return None
    result = _integer_text(value, path, f"{element.tag}[@{attribute}]", context)
    if result < 0:
        _fail(
            path,
            f"{element.tag}[@{attribute}]",
            f"expected a non-negative integer, got {value!r}",
            context,
        )
    return result


def _vector_attribute(
    element: ET.Element, attribute: str, path: Path, context: str = ""
) -> List[float]:
    value = element.get(attribute)
    if value is None:
        _fail(path, element.tag, f"missing {attribute!r} attribute", context)
    parts = value.split()
    if len(parts) != 3:
        _fail(
            path,
            f"{element.tag}[@{attribute}]",
            f"expected 3 components, got {len(parts)} in {value!r}",
            context,
        )
    return [
        _float_value(part, path, f"{element.tag}[@{attribute}]", context)
        for part in parts
    ]


def _name_list(
    parent: ET.Element,
    tag: str,
    path: Path,
    allow_repeated: bool = False,
    context: str = "",
) -> List[str]:
    result: List[str] = []
    seen = set()
    tag_index = 0
    for child in parent:
        if child.tag != tag:
            continue
        child_context = f"{context} {tag} {tag_index}" if context else f"{tag} {tag_index}"
        _check_attributes(child, {"name"}, path, child_context)
        _check_leaf(child, path, context=child_context)
        value = _name(child, path, child_context)
        child_context = f"{context} {tag} '{value}'" if context else f"{tag} '{value}'"
        key = value.casefold()
        if key in seen and not allow_repeated:
            _fail(path, tag, "duplicate name", child_context)
        seen.add(key)
        result.append(value)
        tag_index += 1
    return result


def _parse_type(path: Path, element: ET.Element, index: int) -> LootTypeRow:
    name = _name(element, path, f"type {index}")
    context = f"type '{name}'"
    _check_attributes(element, {"name"}, path, context)
    _check_children(
        element,
        {"nominal", "lifetime", "restock", "min", "quantmin", "quantmax", "cost", "flags", "category", "usage", "value", "tag"},
        path,
        context,
    )
    scalar_tags = ("nominal", "lifetime", "restock", "min", "quantmin", "quantmax", "cost")
    values: Dict[str, int] = {}
    for tag in scalar_tags:
        child = _required_child(element, tag, path, context)
        _check_attributes(child, set(), path, context)
        _check_leaf(child, path, allow_text=True, context=context)
        value = _integer_text(child.text, path, tag, context)
        if tag in ("quantmin", "quantmax"):
            if value < -1:
                _fail(
                    path,
                    tag,
                    f"expected an integer greater than or equal to -1, got {child.text!r}",
                    context,
                )
        elif value < 0:
            _fail(
                path,
                tag,
                f"expected a non-negative integer, got {child.text!r}",
                context,
            )
        values[tag] = value

    flags = _required_child(element, "flags", path, context)
    _check_attributes(flags, set(TYPE_FLAGS), path, context)
    _check_leaf(flags, path, context=context)
    flag_values: Dict[str, bool] = {}
    for tag in TYPE_FLAGS:
        if tag not in flags.attrib:
            _fail(path, f"flags[@{tag}]", "missing required flag attribute", context)
        flag_values[tag] = _flag_text(
            flags.attrib[tag], path, f"flags[@{tag}]", context
        )

    categories = _optional_child(element, "category", path, context=context)
    if len(categories) > 1:
        _fail(path, "category", "expected at most one category", context)
    category = ""
    if categories:
        _check_attributes(categories[0], {"name"}, path, context)
        _check_leaf(categories[0], path, context=context)
        category = _name(categories[0], path, context)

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
        Usages=_name_list(element, "usage", path, context=context),
        Values=_name_list(element, "value", path, context=context),
        Tags=_name_list(element, "tag", path, context=context),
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
    for index, element in enumerate(root):
        row = _parse_type(path, element, index)
        key = row.Name.casefold()
        if key in seen:
            _fail(path, "type", "duplicate name", f"type '{row.Name}'")
        seen.add(key)
        result.append(row)
    return result


def _parse_limit_list(
    container: ET.Element, child_tag: str, path: Path, context: str = ""
) -> List[str]:
    _check_attributes(container, set(), path, context)
    _check_children(container, {child_tag}, path, context)
    return _name_list(container, child_tag, path, context=context)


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
        categories=_parse_limit_list(categories, "category", path, "categories"),
        tags=_parse_limit_list(tags, "tag", path, "tags"),
        usageflags=_parse_limit_list(usageflags, "usage", path, "usageflags"),
        valueflags=_parse_limit_list(valueflags, "value", path, "valueflags"),
    )


def _parse_user_list(
    container: ET.Element, child_tag: str, path: Path, context: str = ""
) -> Dict[str, List[str]]:
    _check_attributes(container, set(), path, context)
    _check_children(container, {"user"}, path, context)
    result: Dict[str, List[str]] = {}
    seen_users = set()
    for index, user in enumerate(container):
        user_context = f"{context} user {index}" if context else f"user {index}"
        _check_attributes(user, {"name"}, path, user_context)
        _check_children(user, {child_tag}, path, user_context)
        user_name = _name(user, path, user_context)
        user_context = f"{context} user '{user_name}'" if context else f"user '{user_name}'"
        user_key = user_name.casefold()
        if user_key in seen_users:
            _fail(path, "user", "duplicate name", user_context)
        seen_users.add(user_key)
        aliases = _name_list(user, child_tag, path, context=user_context)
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
        usageflags=_parse_user_list(usageflags, "usage", path, "usageflags"),
        valueflags=_parse_user_list(valueflags, "value", path, "valueflags"),
    )


def parse_limits_files(base_path: Path, user_path: Path) -> Tuple[CLELimits, CLEUserAliases]:
    return parse_limits(base_path), parse_user_limits(user_path)


def _parse_default(path: Path, element: ET.Element, index: int) -> CLEDefault:
    allowed = {"name", "lootmax", "enabled", "de", "width", "height"}
    default_context = f"default {index}"
    name = element.get("name")
    if name is None or not name.strip():
        _fail(
            path,
            "name",
            f"missing or empty name attribute, got {name!r}",
            default_context,
        )
    # Default attributes are raw strings, including whitespace in the name.
    context = f"default '{name}'"
    _check_attributes(element, allowed, path, context)
    _check_leaf(element, path, context=context)
    values = {key: element.attrib.get(key) for key in allowed - {"name"}}
    return CLEDefault(name=name, **values)


def _parse_point(path: Path, element: ET.Element, context: str) -> LootPoint:
    _check_attributes(element, {"pos", "range", "height", "flags"}, path, context)
    _check_leaf(element, path, context=context)
    return LootPoint(
        Position=_vector_attribute(element, "pos", path, context),
        Range=_float_attribute(
            element, "range", path, context=context, nonnegative=True
        ),
        Height=_float_attribute(
            element, "height", path, context=context, nonnegative=True
        ),
        Flags=_nonnegative_int_attribute(element, "flags", path, context),
    )


def _parse_container(
    path: Path, element: ET.Element, group_name: str, index: int
) -> LootContainer:
    container_context = f"group '{group_name}' container {index}"
    name = _name(element, path, container_context)
    context = f"group '{group_name}' container '{name}'"
    _check_attributes(element, {"name", "lootmax"}, path, context)
    _check_children(element, {"category", "tag", "point"}, path, context)
    lootmax = _nonnegative_int_attribute(element, "lootmax", path, context)
    categories = _name_list(element, "category", path, allow_repeated=True, context=context)
    tags = _name_list(element, "tag", path, context=context)
    points = []
    point_elements = [child for child in element if child.tag == "point"]
    for point_index, point in enumerate(point_elements):
        points.append(_parse_point(path, point, f"{context} point {point_index}"))
    return LootContainer(
        Name=name,
        LootMax=lootmax,
        Categories=categories,
        Tags=tags,
        Points=points,
    )


def _parse_proxy(path: Path, element: ET.Element, context: str) -> LootProxy:
    _check_attributes(element, {"type", "pos", "rpy", "dechance"}, path, context)
    _check_leaf(element, path, context=context)
    proxy_type = element.get("type")
    if proxy_type is None or not proxy_type.strip():
        _fail(
            path,
            "type",
            f"missing or empty type attribute, got {proxy_type!r}",
            context,
        )
    return LootProxy(
        Type=proxy_type.strip(),
        Position=_vector_attribute(element, "pos", path, context),
        Rpy=_vector_attribute(element, "rpy", path, context),
        DeChance=_float_attribute(
            element,
            "dechance",
            path,
            required=False,
            context=context,
            nonnegative=True,
        ),
    )


def _parse_group(path: Path, element: ET.Element, index: int) -> LootGroupRow:
    group_context = f"group {index}"
    name = _name(element, path, group_context)
    context = f"group '{name}'"
    _check_attributes(element, {"name", "lootmax"}, path, context)
    _check_children(element, {"usage", "container", "dispatch"}, path, context)
    lootmax = _nonnegative_int_attribute(element, "lootmax", path, context)
    usages = _name_list(element, "usage", path, context=context)

    container_elements = [child for child in element if child.tag == "container"]
    if not container_elements:
        _fail(path, "container", "expected at least one container", context)
    containers = []
    seen_containers = set()
    for container_index, container in enumerate(container_elements):
        row = _parse_container(path, container, name, container_index)
        key = row.Name.casefold()
        if key in seen_containers:
            _fail(
                path,
                "container",
                "duplicate name",
                f"group '{name}' container '{row.Name}'",
            )
        seen_containers.add(key)
        containers.append(row)

    dispatch_elements = _optional_child(element, "dispatch", path, context=context)
    dispatch_chance: Optional[float] = None
    proxies: List[LootProxy] = []
    if dispatch_elements:
        dispatch = dispatch_elements[0]
        dispatch_context = f"group '{name}' dispatch"
        _check_attributes(dispatch, {"dechance"}, path, dispatch_context)
        _check_children(dispatch, {"proxy"}, path, dispatch_context)
        dispatch_chance = _float_attribute(
            dispatch,
            "dechance",
            path,
            required=False,
            context=dispatch_context,
            nonnegative=True,
        )
        proxy_elements = [child for child in dispatch if child.tag == "proxy"]
        proxies = [
            _parse_proxy(path, proxy, f"group '{name}' proxy {proxy_index}")
            for proxy_index, proxy in enumerate(proxy_elements)
        ]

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
    defaults = [
        _parse_default(path, element, index)
        for index, element in enumerate(defaults_element)
    ]

    groups: List[LootGroupRow] = []
    seen_groups = set()
    group_elements = [child for child in root if child.tag == "group"]
    for index, element in enumerate(group_elements):
        group = _parse_group(path, element, index)
        key = group.Name.casefold()
        if key in seen_groups:
            _fail(
                path,
                "group",
                "duplicate name after case-insensitive join",
                f"group '{group.Name}'",
            )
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
        instance_context = f"instance mapgroup_{index}"
        name = _name(element, path, instance_context)
        instance_context = f"instance mapgroup_{index} '{name}'"
        _check_attributes(element, {"name", "pos", "rpy", "a"}, path, instance_context)
        _check_leaf(element, path, context=instance_context)
        result.append(
            LootInstance(
                id=f"mapgroup_{index}",
                group=name,
                position=_vector_attribute(element, "pos", path, instance_context),
                rpy=_vector_attribute(element, "rpy", path, instance_context),
                a=_float_attribute(element, "a", path, context=instance_context),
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
        | set(aliases.usageflags)
        | {name for values in aliases.usageflags.values() for name in values},
        "value": set(limits.valueflags)
        | set(aliases.valueflags)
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

    groups_by_name = {group.Name.casefold(): group for group in groups}
    type_names = {row.Name for row in types}
    instances: List[LootInstance] = []
    used_groups = set()
    case_corrected = 0
    without_group = 0
    heading_mismatches = 0
    for raw in raw_instances:
        key = raw.group.casefold()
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
        unused_groups=sum(group.Name.casefold() not in used_groups for group in groups),
        heading_mismatches=heading_mismatches,
        repeated_container_categories=sum(
            len(container.Categories)
            - len({name.casefold() for name in container.Categories})
            for group in groups
            for container in group.Containers
        ),
        defaults=len(defaults),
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
    if isinstance(bbox, (str, bytes, dict)):
        raise ValueError("bbox must contain minX minZ maxX maxZ")
    try:
        raw_values = list(bbox)
    except TypeError as error:
        raise ValueError("bbox must contain minX minZ maxX maxZ") from error
    if len(raw_values) != 4:
        raise ValueError("bbox must contain minX minZ maxX maxZ")
    values = [
        _float_value(str(value), Path("<bbox>"), "bbox")
        for value in raw_values
    ]
    if values[0] > values[2] or values[1] > values[3]:
        raise ValueError("bbox minimums must not exceed maximums")
    return values


def _validate_tiles(tiles) -> dict:
    if not isinstance(tiles, dict):
        raise ValueError("tiles file must contain a JSON object")
    for tile_name, entry in tiles.items():
        if not isinstance(tile_name, str) or not tile_name:
            raise ValueError("tiles file: tile names must be non-empty strings")
        if not isinstance(entry, dict):
            raise ValueError(f"tiles file: tile {tile_name!r}: expected an object")
        if "bbox" in entry and entry["bbox"] is not None:
            try:
                _canonical_bbox(entry["bbox"])
            except ValueError as error:
                raise ValueError(
                    f"tiles file: tile {tile_name!r}: invalid bbox: {error}"
                ) from error
    return tiles


def _load_cle_tiles(path: Optional[Path]) -> dict:
    try:
        tiles = load_tiles(Path(path)) if path is not None else load_tiles()
    except (OSError, ValueError) as error:
        raise ValueError(f"{path or 'tiles file'}: {error}") from error
    return _validate_tiles(tiles)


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
    if output_dir.is_symlink():
        raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    if not output_dir.exists():
        # A real run would fail while creating parents below a regular file.
        # Check the nearest existing ancestor without creating anything so a
        # dry run refuses the same invalid destination.
        ancestor = output_dir.parent
        while not ancestor.exists():
            if ancestor.is_symlink():
                raise ValueError(f"output parent is not a directory: {ancestor}")
            if ancestor == ancestor.parent:
                break
            ancestor = ancestor.parent
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"output parent is not a directory: {ancestor}")
        return None
    if not output_dir.is_dir():
        raise ValueError(f"output must be a directory: {output_dir}")
    if not any(output_dir.iterdir()):
        return None

    cache_path = output_dir / CACHE_FILENAME
    if cache_path.is_symlink() or not cache_path.is_file():
        raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    # The marker establishes ownership.  Other files, including the model map
    # written by verify-instances, are deliberately left untouched.
    for filename in OUTPUT_FILENAMES:
        path = output_dir / filename
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"refusing to overwrite unrecognized output directory: {output_dir}")
    # A damaged or old cache is a cache miss, not a foreign folder.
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
    try:
        cached_statistics = CLEStatistics.model_validate(
            {key: report[key] for key in CLEStatistics.model_fields}
        )
    except (TypeError, ValueError):
        return None
    if cached_statistics.model_dump(mode="json") != {
        key: report[key] for key in CLEStatistics.model_fields
    }:
        return None
    if (
        report.get("tile") != request.get("tile")
        or report.get("bbox") != request.get("bbox")
        or report.get("skipped") is not False
    ):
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
    result.update(cached_statistics.model_dump(mode="json"))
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
    requested_bbox = bbox is not None
    if tiles_file is not None:
        tiles = _load_cle_tiles(Path(tiles_file))
    elif tiles is None and tile_name is not None:
        tiles = _load_cle_tiles(None)
    elif tiles is not None:
        tiles = _validate_tiles(tiles)
    else:
        tiles = {}
    # Check ownership for dry runs too: they must reject the same folders as a
    # real run, while still creating no files or directories.
    cached = _check_output_folder(output_dir)
    tile, resolved_bbox = resolve_tile(source_dir.name, tile_name, bbox, sandbox, tiles)
    if tile_name is None and not sandbox:
        tile = source_dir.name + ("_bbox" if requested_bbox else "")
    resolved_bbox = _canonical_bbox(resolved_bbox)
    input_hashes = _hash_inputs(source_dir)
    request = {
        "input_sha256": input_hashes,
        "tile": tile,
        "bbox": resolved_bbox,
        "schema_version": SCHEMA_VERSION,
    }

    cache_path = output_dir / CACHE_FILENAME
    if not dry_run and not force:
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
