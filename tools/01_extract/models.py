"""Pydantic models for extraction manifests (raw DayZ input and UE5 output)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

IDENTITY_3X3 = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
UNIT_SCALE = [1.0, 1.0, 1.0]


class RawPlacement(BaseModel):
    """One object placement in DayZ coordinates (meters)."""

    id: str
    type: str
    position: List[float] = Field(min_length=3, max_length=3)
    orientation_dayz: List[float] = Field(
        default_factory=lambda: list(IDENTITY_3X3), min_length=9, max_length=9
    )
    scale: List[float] = Field(default_factory=lambda: list(UNIT_SCALE), min_length=3, max_length=3)


class RawManifest(BaseModel):
    """Raw placements dumped from a .wrp file by an external extractor."""

    tile: str
    objects: List[RawPlacement]


class PlacementUE5(BaseModel):
    """One object placement in UE5 coordinates (centimeters)."""

    id: str
    type: str
    position: List[float] = Field(min_length=3, max_length=3)
    orientation_ue5: List[float] = Field(min_length=9, max_length=9)
    scale: List[float] = Field(
        default_factory=lambda: list(UNIT_SCALE), min_length=3, max_length=3
    )


class PlacementShard(BaseModel):
    """World Partition shard metadata stored on a sharded manifest."""

    row: int
    col: int
    size_m: float = Field(gt=0)


class PlacementsManifest(BaseModel):
    """Validated UE5 placements manifest, ready for Editor Python ingestion."""

    schema_version: Literal[2]
    tile: str
    objects: List[PlacementUE5]
    shard: Optional[PlacementShard] = None


class ShardBounds(BaseModel):
    """UE5 XY bounds for one placement shard, in centimeters."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float


class ShardIndexEntry(BaseModel):
    """One non-empty shard in ``shards_index.json``."""

    file: str
    row: int
    col: int
    object_count: int = Field(ge=0)
    bounds_ue_cm: ShardBounds


class ShardsIndex(BaseModel):
    """Index and totals for a directory of placement shards."""

    schema_version: Literal[2]
    tile: str
    objects_in: int = Field(ge=0)
    objects_out: int = Field(ge=0)
    shard_count: int = Field(ge=0)
    shards: List[ShardIndexEntry]
    out_of_world: List[ShardIndexEntry]
    out_of_world_objects: int = Field(ge=0)


class TerrainGridManifest(BaseModel):
    """Paths, shape, and orientation for one cropped terrain grid."""

    npy: str
    png: str
    shape: List[int] = Field(min_length=2, max_length=2)
    dtype: str
    png_dtype: str
    crop_bbox: List[float] = Field(min_length=4, max_length=4)
    npy_orientation: str
    png_orientation: str


class HeightmapTerrainGridManifest(TerrainGridManifest):
    """Terrain grid plus the metadata needed to decode its 16-bit PNG."""

    min_m: float
    max_m: float
    png_min_m: float
    png_scale_m: float
    # Id of the fixed global encoding (config.HEIGHT_ENCODING_ID); absent in v1 exports.
    height_encoding: Optional[str] = None


class TerrainManifest(BaseModel):
    """Validated metadata for a WRP heightmap and index/splatmap export."""

    schema_version: int = 2
    tile: str
    source: str
    source_sha256: str
    requested_bbox: Optional[List[float]] = Field(default=None, min_length=4, max_length=4)
    crop_bbox: List[float] = Field(min_length=4, max_length=4)
    world_size_m: float
    terrain_cell_size_m: float
    layer_cell_size_m: float
    terrain_grid: List[int] = Field(min_length=2, max_length=2)
    layer_grid: List[int] = Field(min_length=2, max_length=2)
    heightmap: HeightmapTerrainGridManifest
    surface_index: TerrainGridManifest
    material_index: TerrainGridManifest
    geography: TerrainGridManifest
    sound_map: TerrainGridManifest
    materials: List[str]
    coordinate_note: str


class LandscapeManifest(BaseModel):
    """UE5 Landscape import description for one native-resolution window.

    ``heightmap_png``/``heightmap_r16`` are already in UE orientation: image
    row index = +Y_UE (east), column index = +X_UE (north).
    """

    schema_version: int = 1
    tile: str
    source_terrain: str
    source_sha256: str
    height_encoding: str
    size: int
    quads: int
    cell_size_m: float
    window_cells: List[int] = Field(min_length=2, max_length=2)
    # Extra vertices [columns, rows] appended on the east and north edges by --full-map.
    padding_cells: List[int] = Field(default=[0, 0], min_length=2, max_length=2)
    origin_dayz_m: List[float] = Field(min_length=2, max_length=2)
    extent_m: float
    location_ue_cm: List[float] = Field(min_length=3, max_length=3)
    scale_ue: List[float] = Field(min_length=3, max_length=3)
    min_elevation_m: float
    max_elevation_m: float
    center_dayz_m: List[float] = Field(min_length=2, max_length=2)
    center_ue_cm: List[float] = Field(min_length=3, max_length=3)
    heightmap_png: str
    heightmap_r16: str
    orientation_note: str
