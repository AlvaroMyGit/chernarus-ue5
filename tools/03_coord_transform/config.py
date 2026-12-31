"""DayZ -> UE5 coordinate transform configuration.

Single source of truth for axis mapping and scaling. Import from here and
never hardcode transforms elsewhere. Verify against known landmarks in the
1 km x 1 km sandbox tile before full-map builds (see AGENTS.md section 4).
"""

METERS_TO_CM = 100.0

# Landscape origin offset (Z) in UE5 centimeters. Set per map tile.
LANDSCAPE_ORIGIN_OFFSET_Z = 0.0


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
