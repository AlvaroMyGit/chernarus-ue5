"""DayZ -> UE5 placement transforms.

Position mapping comes from tools/03_coord_transform/config.py (single source
of truth). Orientation uses an explicit basis-vector remap instead of naive
Euler angle negation (see AGENTS.md section 4):

    v_ue = M * v_dayz   and   R_ue = M * R_dayz * M^T

M is an orthogonal permutation matrix, so M^-1 == M^T and the remap is exact
for any 3x3 orientation matrix, row- or column-major convention alike.
"""

import sys
from pathlib import Path
from typing import List, Sequence

_COORD_DIR = Path(__file__).resolve().parents[1] / "03_coord_transform"
if str(_COORD_DIR) not in sys.path:
    sys.path.insert(0, str(_COORD_DIR))

import config

BASIS = [
    [0.0, 0.0, 1.0],
    [1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
]


def mat_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> List[List[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def mat_transpose(m: Sequence[Sequence[float]]) -> List[List[float]]:
    return [[m[j][i] for j in range(3)] for i in range(3)]


def position_dayz_to_ue5(position: Sequence[float]) -> List[float]:
    if len(position) != 3:
        raise ValueError(f"expected 3 position components, got {len(position)}")
    return list(config.dayz_to_ue5(*position))


def dayz_orientation_to_ue5(orientation_dayz: Sequence[float]) -> List[float]:
    """Remap a flat row-major 3x3 DayZ orientation matrix into the UE5 basis."""
    if len(orientation_dayz) != 9:
        raise ValueError(f"expected 9 matrix components, got {len(orientation_dayz)}")
    matrix = [
        list(orientation_dayz[0:3]),
        list(orientation_dayz[3:6]),
        list(orientation_dayz[6:9]),
    ]
    remapped = mat_mul(mat_mul(BASIS, matrix), mat_transpose(BASIS))
    return [value for row in remapped for value in row]
