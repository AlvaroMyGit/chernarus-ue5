#!/usr/bin/env python3
"""Command-line interface for CLE XML parsing and instance verification."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import sys
from pathlib import Path
from typing import Optional

from cle_parse import DEFAULT_OUTPUT_DIR, DEFAULT_SOURCE_DIR, run_parse
from cle_verify import run_verify_instances


def _parse_command(args: argparse.Namespace) -> dict:
    return run_parse(
        source_dir=args.source_dir,
        output_dir=args.output_dir,
        tile_name=args.tile,
        bbox=args.bbox,
        sandbox=args.sandbox,
        tiles_file=args.tiles_file,
        dry_run=args.dry_run,
        force=args.force,
    )


def _verify_command(args: argparse.Namespace) -> dict:
    return run_verify_instances(
        instances_path=args.instances,
        placements_path=args.placements,
        output_path=args.output,
        radius=args.radius,
        min_match=args.min_match,
        dry_run=args.dry_run,
    )


def _number_arg(value: str):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return value
    # Keep invalid lexical forms available to the command's strict validator.
    if "_" in value or not math.isfinite(result):
        return value
    return result


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return build_parser().parse_args(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        lines = [line for line in errors.getvalue().splitlines() if line.strip()]
        message = lines[-1] if lines else f"argument parsing failed with code {error.code}"
        raise ValueError(message) from error
    except argparse.ArgumentError as error:
        raise ValueError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cle_cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse = subparsers.add_parser("parse", help="parse CLE XML into validated JSON outputs")
    parse.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parse.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parse.add_argument("--tile", dest="tile", help="named tile preset")
    parse.add_argument(
        "--bbox",
        type=_number_arg,
        nargs=4,
        metavar=("MINX", "MINZ", "MAXX", "MAXZ"),
        help="DayZ-meter instance filter; edges are inclusive",
    )
    parse.add_argument("--sandbox", action="store_true")
    parse.add_argument("--tiles-file", type=Path)
    parse.add_argument("--dry-run", action="store_true")
    parse.add_argument("--force", action="store_true")
    parse.set_defaults(func=_parse_command)

    verify = subparsers.add_parser(
        "verify-instances", help="learn group models from raw WRP placements"
    )
    verify.add_argument("--instances", type=Path, required=True)
    verify.add_argument("--placements", type=Path, required=True)
    verify.add_argument("--output", type=Path, required=True)
    verify.add_argument("--radius", type=_number_arg, default=0.05)
    verify.add_argument("--min-match", type=_number_arg, default=0.95)
    verify.add_argument("--dry-run", action="store_true")
    verify.set_defaults(func=_verify_command)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    try:
        args = _parse_args(argv)
        report = args.func(args)
        output = json.dumps(report, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError) as error:
        message = " ".join(str(error).splitlines())
        print(f"error: {message}", file=sys.stderr)
        return 2
    print(output)
    if args.command == "verify-instances" and not report.get("success", False):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
