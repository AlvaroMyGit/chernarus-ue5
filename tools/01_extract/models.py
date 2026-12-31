"""Pydantic models for extraction manifests (raw DayZ input and UE5 output)."""

from typing import List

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
