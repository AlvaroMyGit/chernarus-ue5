"""DayZ -> UE5 coordinate transform configuration.

Single source of truth for axis mapping and scaling. Import from here and
never hardcode transforms elsewhere. Verify against known landmarks in the
1 km x 1 km sandbox tile before full-map builds (see AGENTS.md section 4).
"""

METERS_TO_CM = 100.0

# Landscape origin offset (Z) in UE5 centimeters. Set per map tile.
LANDSCAPE_ORIGIN_OFFSET_Z = 0.0

# --- UE5 Landscape height encoding (global, identical for every tile) -------
# UE decodes a 16-bit height sample v as
#     z_cm = (v - 32768) / 128 * LandscapeScaleZ
# Keeping the actor Z scale and this encoding fixed means any two tiles share
# one encoding and stitch without per-tile rescaling.  Sea level (0 m) maps to
# v = 32768, so the actor sits at Z = LANDSCAPE_ORIGIN_OFFSET_Z.
# Version 2 (scale 250) holds -640 m to +640 m in steps of 1.95 cm. Version 1 (scale 200)
# held only -512 m to +512 m, and the full map runs from -231.8 m to +550.4 m.
LANDSCAPE_Z_SCALE = 250.0
LANDSCAPE_HEIGHT_MID = 32768
# Elevation (m) of sample value 0 and meters per sample step.
HEIGHT_SCALE_M = LANDSCAPE_Z_SCALE / (METERS_TO_CM * 128.0)
HEIGHT_MIN_M = -LANDSCAPE_HEIGHT_MID * HEIGHT_SCALE_M
HEIGHT_MAX_M = HEIGHT_MIN_M + 65535 * HEIGHT_SCALE_M
# Bump when the encoding above changes so stale cached exports are rejected.
HEIGHT_ENCODING_ID = "ue-landscape-z250-mid32768-v2"

# Landscape sizes the importer supports, in vertices per side (N * 63 + 1).
# ChernarusLandscapeLibrary.cpp mirrors this list; a test compares the two.
# 2080 = 33 components: the whole map at its native 7.5 m spacing. The source has 2048
# samples (2047 quads); 33 components of 63 quads is the smallest whole number of
# components that covers them, so no resampling is needed. The extra 32 vertices on the
# north and east edges lie outside the map and repeat the last row and column.
LANDSCAPE_FULL_MAP_SIZE = 2080
LANDSCAPE_VALID_SIZES = (127, 253, 505, 1009, 2017, LANDSCAPE_FULL_MAP_SIZE, 4033)


def dayz_to_ue5(
    x_east: float, y_elevation: float, z_north: float
) -> tuple[float, float, float]:
    """Convert a DayZ world position (meters) to a UE5 position (centimeters).

    DayZ axes: (X_east, Y_elevation, Z_north).
    UE5 axes:  X_UE = Z_north, Y_UE = X_east, Z_UE = Y_elevation + origin offset.
    """
    x_ue = z_north * METERS_TO_CM
    y_ue = x_east * METERS_TO_CM
    z_ue = y_elevation * METERS_TO_CM + LANDSCAPE_ORIGIN_OFFSET_Z
    return (x_ue, y_ue, z_ue)


def scale_dayz_to_ue5(
    scale_x: float, scale_y: float, scale_z: float
) -> tuple[float, float, float]:
    """Permute a DayZ per-axis local scale into the UE5 local axis order.

    Orientation is remapped with R_ue = M R M^T, which also relabels the
    object's local axes (UE local X = DayZ local Z, UE local Y = DayZ local X,
    UE local Z = DayZ local Y).  Per-axis scale must follow the same relabel.
    A negative component (mirror) keeps its sign.  This is only correct if the
    imported mesh's local axes were converted the same way (see the mesh-axis
    contract).
    """
    return (scale_z, scale_x, scale_y)


# --- Placement shards -------------------------------------------------------
# Full-map placements (~3 million objects) are written as one file per square
# cell so UE assembly can load a World Partition cell at a time.  480 m divides
# the 15360 m world exactly, giving a 32 x 32 shard grid.
WORLD_SIZE_M = 15360.0
PLACEMENT_SHARD_SIZE_M = 480.0
PLACEMENT_SHARD_COUNT = int(WORLD_SIZE_M // PLACEMENT_SHARD_SIZE_M)


def placement_shard(x_east_m: float, z_north_m: float) -> tuple[int, int]:
    """Return the ``(row, col)`` shard of a DayZ position given in meters.

    ``row`` counts north (UE X) and ``col`` counts east (UE Y), matching the
    Landscape and placement axes.  Indices are plain floors: a position outside
    the world yields an index outside ``0..PLACEMENT_SHARD_COUNT-1`` and the
    caller must report it rather than clamp it.
    """
    row = int(z_north_m // PLACEMENT_SHARD_SIZE_M)
    col = int(x_east_m // PLACEMENT_SHARD_SIZE_M)
    return (row, col)
