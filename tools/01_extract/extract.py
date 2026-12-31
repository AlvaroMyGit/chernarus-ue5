#!/usr/bin/env python3
"""Phase 1 extraction CLI.

Subcommands:
  placements  Raw .wrp placements JSON -> schema-validated UE5 manifest,
              with --bbox spatial filtering and --sandbox labeling.
  unpack      Unpack a .pbo archive via an external extractor.
  heightmap   Export heightmap and splatmaps from a .wrp via an external tool.

All subcommands support --dry-run; batch runs are cached by source
hash/mtime and can be forced with --force. See README.md in this directory.
"""

import argparse
import json
import sys
from pathlib import Path

from external import HEIGHTMAP_CANDIDATES, UNPACK_CANDIDATES, run_external
from pipeline import run_placements
from tiles import bbox_around, load_tiles


def cmd_tile_bbox(args: argparse.Namespace) -> dict:
    bbox = bbox_around(args.center[0], args.center[1], args.size)
    return {
        "command": "tile-bbox",
        "center": args.center,
        "size": args.size,
        "bbox": bbox,
        "preset_entry": {"bbox": bbox},
    }


def cmd_placements(args: argparse.Namespace) -> dict:
    tiles = load_tiles(args.tiles_file) if args.tile else None
    return run_placements(
        input_path=args.input,
        output_path=args.output,
        bbox=args.bbox,
        sandbox=args.sandbox,
        dry_run=args.dry_run,
        force=args.force,
        tile_name=args.tile,
        tiles=tiles,
    )


def cmd_unpack(args: argparse.Namespace) -> dict:
    report = run_external(
        source=args.pbo,
        output=args.output,
        cmd_template=args.extractor_cmd,
        candidates=UNPACK_CANDIDATES,
        dry_run=args.dry_run,
        force=args.force,
    )
    report["command"] = "unpack"
    return report


def cmd_heightmap(args: argparse.Namespace) -> dict:
    report = run_external(
        source=args.wrp,
        output=args.output,
        cmd_template=args.extractor_cmd,
        candidates=HEIGHTMAP_CANDIDATES,
        dry_run=args.dry_run,
        force=args.force,
    )
    report["command"] = "heightmap"
    return report


def add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="print the plan without writing")
    parser.add_argument("--force", action="store_true", help="ignore the hash/mtime cache")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="extract", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    placements = subparsers.add_parser(
        "placements", help="convert raw placements JSON to a validated UE5 manifest"
    )
    placements.add_argument("--input", required=True, type=Path, help="raw placements JSON")
    placements.add_argument("--output", required=True, type=Path, help="UE5 placements JSON")
    placements.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("MINX", "MINZ", "MAXX", "MAXZ"),
        help="spatial filter in DayZ meters (X east, Z north)",
    )
    placements.add_argument(
        "--sandbox", action="store_true", help="label output tile 1km_sandbox (requires --bbox or --tile)"
    )
    placements.add_argument(
        "--tile",
        help="named sandbox tile preset; bbox comes from the presets file unless --bbox is given",
    )
    placements.add_argument(
        "--tiles-file",
        type=Path,
        help="override tile presets JSON (default: bundled sandbox_tiles.json)",
    )
    add_common_flags(placements)
    placements.set_defaults(func=cmd_placements)

    unpack = subparsers.add_parser("unpack", help="unpack a .pbo archive")
    unpack.add_argument("--pbo", required=True, type=Path, help="input .pbo archive")
    unpack.add_argument("--output", required=True, type=Path, help="output directory")
    unpack.add_argument(
        "--extractor-cmd",
        help="command template with {input} and {output} placeholders",
    )
    add_common_flags(unpack)
    unpack.set_defaults(func=cmd_unpack)

    heightmap = subparsers.add_parser(
        "heightmap", help="export heightmap and splatmaps from a .wrp"
    )
    heightmap.add_argument("--wrp", required=True, type=Path, help="input .wrp file")
    heightmap.add_argument("--output", required=True, type=Path, help="output directory")
    heightmap.add_argument(
        "--extractor-cmd",
        help="command template with {input} and {output} placeholders",
    )
    add_common_flags(heightmap)
    heightmap.set_defaults(func=cmd_heightmap)

    tile_bbox = subparsers.add_parser(
        "tile-bbox", help="compute a square sandbox bbox around a landmark center"
    )
    tile_bbox.add_argument(
        "--center",
        required=True,
        type=float,
        nargs=2,
        metavar=("X", "Z"),
        help="landmark center in DayZ meters (X east, Z north)",
    )
    tile_bbox.add_argument(
        "--size", type=float, default=1000.0, help="bbox edge length in meters (default 1000)"
    )
    tile_bbox.set_defaults(func=cmd_tile_bbox)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = args.func(args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
