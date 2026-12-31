"""Named sandbox tile presets for the 1km x 1km spatial filter.

Presets live in sandbox_tiles.json next to this module. A tile's bbox stays
null until it has been measured against known landmarks; until then the CLI
asks for an explicit --bbox instead of guessing coordinates.
"""

from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from common import load_json

DEFAULT_TILES_PATH = Path(__file__).resolve().parent / "sandbox_tiles.json"


def bbox_around(center_x: float, center_z: float, size: float = 1000.0) -> List[float]:
    """Square bbox [minX, minZ, maxX, maxZ] (DayZ meters) centered on a landmark."""
    if size <= 0:
        raise ValueError("size must be positive")
    half = size / 2.0
    return [center_x - half, center_z - half, center_x + half, center_z + half]


def load_tiles(path: Optional[Path] = None) -> dict:
    return load_json(path or DEFAULT_TILES_PATH)


def resolve_tile(
    raw_tile: str,
    tile_name: Optional[str],
    bbox: Optional[Sequence[float]],
    sandbox: bool,
    tiles: dict,
) -> Tuple[str, Optional[Sequence[float]]]:
    """Resolve the output tile label and the effective bbox.

    An explicit --bbox always wins over a preset's stored bbox.
    """
    if tile_name is not None:
        if tile_name not in tiles:
            known = ", ".join(sorted(tiles)) or "(none)"
            raise ValueError(f"unknown tile '{tile_name}'; known tiles: {known}")
        if bbox is None:
            bbox = tiles[tile_name].get("bbox")
            if bbox is None:
                raise ValueError(
                    f"tile '{tile_name}' has no measured bbox yet; "
                    "pass --bbox or fill in sandbox_tiles.json"
                )
        return tile_name, bbox
    if sandbox:
        if bbox is None:
            raise ValueError("--sandbox requires --bbox or --tile")
        return "1km_sandbox", bbox
    return f"{raw_tile}_ue5", bbox
