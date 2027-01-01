"""Pydantic contracts for the CLE parser outputs.

The field names on the row models are intentionally PascalCase: they are the
contract used by the Unreal DataTable importer.  All positions and rotations
remain in the raw DayZ units; no coordinate conversion belongs in this module.
"""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator


CLE_INPUT_FILENAMES = (
    "db/types.xml",
    "cfglimitsdefinition.xml",
    "cfglimitsdefinitionuser.xml",
    "mapgroupproto.xml",
    "mapgrouppos.xml",
)
CLE_OUTPUT_FILENAMES = (
    "loot_types.json",
    "loot_groups.json",
    "loot_instances.json",
    "cle_manifest.json",
)


class CLEModel(BaseModel):
    """Base model which rejects accidental contract changes."""

    model_config = ConfigDict(extra="forbid")


class LootTypeRow(CLEModel):
    Name: str
    Nominal: int = Field(ge=0)
    Min: int = Field(ge=0)
    Lifetime: int = Field(ge=0)
    Restock: int = Field(ge=0)
    QuantMin: int = Field(ge=-1)
    QuantMax: int = Field(ge=-1)
    Cost: int = Field(ge=0)
    bCountInCargo: bool
    bCountInHoarder: bool
    bCountInMap: bool
    bCountInPlayer: bool
    bCrafted: bool
    bDeloot: bool
    Category: str
    Usages: List[str]
    Values: List[str]
    Tags: List[str]


class LootPoint(CLEModel):
    Position: List[FiniteFloat] = Field(min_length=3, max_length=3)
    Range: FiniteFloat = Field(ge=0)
    Height: FiniteFloat = Field(ge=0)
    # Point flags are a non-negative integer bitmask; absence is null.
    Flags: Optional[int] = Field(ge=0)


class LootContainer(CLEModel):
    Name: str
    LootMax: Optional[int] = Field(ge=0)
    Categories: List[str]
    Tags: List[str]
    Points: List[LootPoint]


class LootProxy(CLEModel):
    Type: str
    Position: List[FiniteFloat] = Field(min_length=3, max_length=3)
    Rpy: List[FiniteFloat] = Field(min_length=3, max_length=3)
    DeChance: Optional[FiniteFloat] = Field(ge=0)


class LootGroupRow(CLEModel):
    Name: str
    LootMax: Optional[int] = Field(ge=0)
    Usages: List[str]
    Containers: List[LootContainer]
    DispatchDeChance: Optional[FiniteFloat] = Field(ge=0)
    Proxies: List[LootProxy]


class LootInstance(CLEModel):
    id: str = Field(pattern=r"^mapgroup_[0-9]+$")
    group: str
    position: List[FiniteFloat] = Field(min_length=3, max_length=3)
    rpy: List[FiniteFloat] = Field(min_length=3, max_length=3)
    a: FiniteFloat


class LootInstancesManifest(CLEModel):
    schema_version: Literal[1]
    tile: str
    instances: List[LootInstance]


class CLEInput(CLEModel):
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CLEOutput(CLEModel):
    file: str
    rows: int = Field(ge=0)


class CLELimits(CLEModel):
    # These names mirror the four lists in cfglimitsdefinition.xml.
    categories: List[str]
    tags: List[str]
    usageflags: List[str]
    valueflags: List[str]


class CLEUserAliases(CLEModel):
    # Each user name maps to the aliases in file order.
    usageflags: Dict[str, List[str]]
    valueflags: Dict[str, List[str]]


class CLEDefault(CLEModel):
    """A raw default entry; values deliberately remain XML strings."""

    name: str
    lootmax: Optional[str]
    enabled: Optional[str]
    de: Optional[str]
    width: Optional[str]
    height: Optional[str]


class CLEStatistics(CLEModel):
    types: int = Field(ge=0)
    groups: int = Field(ge=0)
    containers: int = Field(ge=0)
    points: int = Field(ge=0)
    proxies: int = Field(ge=0)
    instances_in: int = Field(ge=0)
    instances_out: int = Field(ge=0)
    types_min_above_nominal: int = Field(ge=0)
    containers_without_points: int = Field(ge=0)
    case_corrected_instances: int = Field(ge=0)
    instances_without_group: int = Field(ge=0)
    unused_groups: int = Field(ge=0)
    heading_mismatches: int = Field(ge=0)
    repeated_container_categories: int = Field(ge=0)
    defaults: int = Field(ge=0)
    undefined_limits: List[str]
    proxy_types_not_in_types: List[str]


class CLEManifest(CLEModel):
    schema_version: Literal[1]
    tile: str
    bbox: Optional[List[FiniteFloat]] = Field(min_length=4, max_length=4)
    # Filename-keyed mappings make the hashes and row counts directly
    # addressable by downstream tools.  The file member repeats the key so
    # each entry is also self-describing when copied into another manifest.
    inputs: Dict[str, CLEInput]
    outputs: Dict[str, CLEOutput]
    limits: CLELimits
    user_aliases: CLEUserAliases
    defaults: List[CLEDefault]
    statistics: CLEStatistics

    @field_validator("inputs")
    @classmethod
    def _check_input_filenames(cls, value: Dict[str, CLEInput]) -> Dict[str, CLEInput]:
        if set(value) != set(CLE_INPUT_FILENAMES):
            raise ValueError("manifest inputs must contain exactly the five CLE XML files")
        return value

    @field_validator("outputs")
    @classmethod
    def _check_output_filenames(cls, value: Dict[str, CLEOutput]) -> Dict[str, CLEOutput]:
        if set(value) != set(CLE_OUTPUT_FILENAMES):
            raise ValueError("manifest outputs must contain exactly the four CLE JSON files")
        return value
