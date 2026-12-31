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
LANDSCAPE_Z_SCALE = 200.0
LANDSCAPE_HEIGHT_MID = 32768
# Elevation (m) of sample value 0 and meters per sample step.
HEIGHT_SCALE_M = LANDSCAPE_Z_SCALE / (METERS_TO_CM * 128.0)
HEIGHT_MIN_M = -LANDSCAPE_HEIGHT_MID * HEIGHT_SCALE_M
HEIGHT_MAX_M = HEIGHT_MIN_M + 65535 * HEIGHT_SCALE_M
# Bump when the encoding above changes so stale cached exports are rejected.
HEIGHT_ENCODING_ID = "ue-landscape-z200-mid32768-v1"

# Vertex counts UE accepts per Landscape side (63x63-quad sections).
LANDSCAPE_VALID_SIZES = (127, 253, 505, 1009, 2017, 4033, 8129)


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
