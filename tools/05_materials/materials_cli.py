#!/usr/bin/env python3
"""Survey rvmat materials and convert their referenced textures."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Optional

from pack_maps import run_convert
from texture_index import run_survey


def _survey_command(args: argparse.Namespace) -> dict:
    return run_survey(
        models_path=args.models,
        unpacked_root=args.unpacked_root,
        output=args.output,
        cfgconvert_cmd=args.cfgconvert_cmd,
        only=args.only,
        limit=args.limit,
        force=args.force,
        dry_run=args.dry_run,
        max_failure_ratio=args.max_failure_ratio,
    )


def _convert_command(args: argparse.Namespace) -> dict:
    return run_convert(
        survey_path=args.survey,
        mapping_path=args.mapping,
        unpacked_root=args.unpacked_root,
        out_dir=args.out_dir,
        imagetopaa_cmd=args.imagetopaa_cmd,
        only=args.only,
        limit=args.limit,
        jobs=args.jobs,
        force=args.force,
        dry_run=args.dry_run,
        flip_green=args.flip_green,
        max_failure_ratio=args.max_failure_ratio,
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
    parser = argparse.ArgumentParser(prog="materials_cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    survey = subparsers.add_parser("survey", help="index slots and parse distinct rvmats")
    survey.add_argument("--models", required=True, type=Path)
    survey.add_argument("--unpacked-root", required=True, type=Path)
    survey.add_argument("--output", required=True, type=Path)
    survey.add_argument("--cfgconvert-cmd", required=True)
    survey.add_argument("--only", nargs="+", action="extend", metavar="MODEL_OR_RVMAT")
    survey.add_argument("--limit", type=int)
    survey.add_argument("--force", action="store_true")
    survey.add_argument("--dry-run", action="store_true")
    survey.add_argument("--max-failure-ratio", type=float, default=0.05)
    survey.set_defaults(func=_survey_command)

    convert = subparsers.add_parser("convert", help="convert PAA sources and pack material maps")
    convert.add_argument("--survey", required=True, type=Path)
    convert.add_argument("--mapping", required=True, type=Path)
    convert.add_argument("--unpacked-root", required=True, type=Path)
    convert.add_argument("--out-dir", required=True, type=Path)
    convert.add_argument("--imagetopaa-cmd", required=True)
    convert.add_argument("--only", nargs="+", action="extend", metavar="MODEL_OR_RVMAT")
    convert.add_argument("--limit", type=int)
    convert.add_argument("--jobs", type=int, default=4)
    convert.add_argument("--force", action="store_true")
    convert.add_argument("--dry-run", action="store_true")
    convert.add_argument("--flip-green", action="store_true")
    convert.add_argument("--max-failure-ratio", type=float, default=0.05)
    convert.set_defaults(func=_convert_command)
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
