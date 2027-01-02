#!/usr/bin/env python3
"""Convert a complete satellite or mask tile grid into a ground mosaic."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Optional

from ground import DEFAULT_MAX_SEAM_RATIO, run_mosaic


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
    mosaic = subparsers.add_parser("mosaic", help="build the north-up ground colour mosaic")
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
    mosaic.add_argument("--grid-size", type=int, default=32)
    mosaic.add_argument("--metres-per-tile", type=int, default=480)
    mosaic.set_defaults(func=_mosaic_command)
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
