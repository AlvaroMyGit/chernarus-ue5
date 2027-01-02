#!/usr/bin/env python3
"""Build ground layer tables, cell tables and ground mosaics."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Optional

from ground import DEFAULT_MAX_SEAM_RATIO, REAL_TILE_MARGIN, REAL_TILE_SIZE, run_mosaic, run_resample
from ground_cells import run_cells
from ground_layers import run_layers


def _layers_command(args: argparse.Namespace) -> dict:
    return run_layers(
        unpacked_surfaces=args.unpacked_surfaces,
        layers_dir=args.layers_dir,
        out_dir=args.out_dir,
        imagetopaa_cmd=args.imagetopaa_cmd,
        cfgconvert_cmd=args.cfgconvert_cmd,
        jobs=args.jobs,
        force=args.force,
        dry_run=args.dry_run,
    )


def _cells_command(args: argparse.Namespace) -> dict:
    return run_cells(
        terrain_manifest=args.terrain_manifest,
        material_index=args.material_index,
        out_dir=args.out_dir,
        layers_json=args.layers_json,
        grid_size=args.grid_size,
        cell_size_m=args.cell_size_m,
        a9_tile_grid=args.a9_tile_grid,
        cells_per_tile=args.cells_per_tile,
        dry_run=args.dry_run,
        force=args.force,
    )


def _resample_command(args: argparse.Namespace) -> dict:
    return run_resample(args.input, args.output, args.size, force=args.force)


def _mosaic_command(args: argparse.Namespace) -> dict:
    return run_mosaic(
        layers_dir=args.layers_dir,
        out_dir=args.out_dir,
        imagetopaa_cmd=args.imagetopaa_cmd,
        kind=args.kind,
        orientation=args.orientation,
        jobs=args.jobs,
        force=args.force,
        dry_run=args.dry_run,
        max_seam_ratio=args.max_seam_ratio,
        tile_size=args.tile_size,
        grid_size=args.grid_size,
        metres_per_tile=args.metres_per_tile,
        tile_margin=(
            args.tile_margin
            if args.tile_margin is not None
            else (REAL_TILE_MARGIN if args.tile_size == REAL_TILE_SIZE else 0)
        ),
    )


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return build_parser().parse_args(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        lines = [line for line in errors.getvalue().splitlines() if line.strip()]
        message = lines[-1] if lines else "argument parsing failed"
        raise ValueError(message) from error
    except argparse.ArgumentError as error:
        raise ValueError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ground_cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    layers = subparsers.add_parser("layers", help="decode ground layers and convert their textures")
    layers.add_argument("--unpacked-surfaces", required=True, type=Path)
    layers.add_argument("--layers-dir", required=True, type=Path)
    layers.add_argument("--out-dir", required=True, type=Path)
    layers.add_argument("--imagetopaa-cmd", required=True)
    layers.add_argument("--cfgconvert-cmd", required=True)
    layers.add_argument("--jobs", type=int, default=4)
    layers.add_argument("--force", action="store_true")
    layers.add_argument("--dry-run", action="store_true")
    layers.set_defaults(func=_layers_command)

    cells = subparsers.add_parser("cells", help="build the cell material and layer table")
    cells.add_argument("--terrain-manifest", required=True, type=Path)
    cells.add_argument("--material-index", required=True, type=Path)
    cells.add_argument("--out-dir", required=True, type=Path)
    cells.add_argument("--layers-json", type=Path)
    cells.add_argument("--grid-size", type=int, default=256)
    cells.add_argument("--cell-size-m", type=int, default=60)
    cells.add_argument("--a9-tile-grid", type=int, default=32)
    cells.add_argument("--cells-per-tile", type=int, default=8)
    cells.add_argument("--force", action="store_true")
    cells.add_argument("--dry-run", action="store_true")
    cells.set_defaults(func=_cells_command)

    mosaic = subparsers.add_parser("mosaic", help="build a ground colour or mask mosaic")
    mosaic.add_argument("--layers-dir", required=True, type=Path)
    mosaic.add_argument("--out-dir", required=True, type=Path)
    mosaic.add_argument("--imagetopaa-cmd", required=True)
    mosaic.add_argument("--kind", choices=("satellite", "mask"), default="satellite")
    mosaic.add_argument(
        "--orientation",
        choices=("auto", "none", "flip-v", "flip-h", "flip-vh"),
        default="auto",
    )
    mosaic.add_argument("--jobs", type=int, default=4)
    mosaic.add_argument("--force", action="store_true")
    mosaic.add_argument("--dry-run", action="store_true")
    mosaic.add_argument("--max-seam-ratio", type=float, default=DEFAULT_MAX_SEAM_RATIO)
    # These defaults are the real island contract.  The small overrides are
    # intentionally available for generated, fast synthetic grids.
    mosaic.add_argument("--tile-size", type=int, default=512)
    # Pixels cut from every side of every tile. Default: the real 16 px for real 512 px tiles, otherwise 0.
    mosaic.add_argument("--tile-margin", type=int, default=None)
    mosaic.add_argument("--grid-size", type=int, default=32)
    mosaic.add_argument("--metres-per-tile", type=int, default=480)
    mosaic.set_defaults(func=_mosaic_command)

    resample = subparsers.add_parser(
        "resample", help="resize a square mosaic to a power-of-two side for Unreal"
    )
    resample.add_argument("--input", type=Path, required=True)
    resample.add_argument("--output", type=Path, required=True)
    resample.add_argument("--size", type=int, default=8192)
    resample.add_argument("--force", action="store_true")
    resample.set_defaults(func=_resample_command)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    try:
        args = _parse_args(argv)
        report = args.func(args)
        output = json.dumps(report, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = " ".join(str(error).splitlines())
        print(f"error: {message}", file=sys.stderr)
        return 2
    print(output)
    return int(report.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
