"""Pydantic models for extraction manifests (raw DayZ input and UE5 output)."""

from typing import List, Optional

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
    scale: List[float] = Field(min_length=3, max_length=3)


class PlacementsManifest(BaseModel):
    """Validated UE5 placements manifest, ready for Editor Python ingestion."""

    tile: str
    objects: List[PlacementUE5]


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


class TerrainManifest(BaseModel):
    """Validated metadata for a WRP heightmap and index/splatmap export."""

    schema_version: int = 1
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
