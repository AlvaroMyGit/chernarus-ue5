#!/usr/bin/env python3
"""Phase 1 extraction CLI.

Subcommands:
  wrp-placements  Dump .wrp object placements to raw JSON via an external
                  OPRW reader, with optional DayZ-meter bbox filtering.
  census      Stream a .wrp into a small island census report.
  placements  Raw .wrp placements JSON -> schema-validated UE5 manifest,
              with --bbox spatial filtering and --sandbox labeling.
  unpack      Unpack a .pbo archive via an external extractor.
  heightmap   Export heightmap and splatmaps via an external tool or reader.
  landscape   Turn a heightmap export into a UE5-ready Landscape window
              (transposed, fixed global height encoding, native vertex count).

All subcommands support --dry-run; batch runs are cached by source
hash/mtime and can be forced with --force. See README.md in this directory.
"""

import argparse
import json
import sys
from pathlib import Path

from census import GROUPS, LIST_STATUSES, run_census
from external import HEIGHTMAP_CANDIDATES, UNPACK_CANDIDATES, run_external
from landscape import DEFAULT_SIZE, run_landscape
from pipeline import run_placements
from tiles import bbox_around, load_tiles
from wrp_dump import run_wrp_dump
from wrp_terrain import run_wrp_terrain


def cmd_tile_bbox(args: argparse.Namespace) -> dict:
    bbox = bbox_around(args.center[0], args.center[1], args.size)
    return {
        "command": "tile-bbox",
        "center": args.center,
        "size": args.size,
        "bbox": bbox,
        "preset_entry": {"bbox": bbox},
    }


def cmd_wrp_placements(args: argparse.Namespace) -> dict:
    return run_wrp_dump(
        source=args.wrp,
        output=args.output,
        reader_path=args.reader_path,
        bbox=args.bbox,
        dry_run=args.dry_run,
        force=args.force,
        stats_only=args.stats_only,
    )


def cmd_census(args: argparse.Namespace) -> dict:
    tiles = load_tiles(args.tiles_file) if args.tile or args.tiles_file else None
    return run_census(
        source=args.wrp,
        output=args.output,
        reader_path=args.reader_path,
        models_manifest=args.models_manifest,
        unpacked_root=args.unpacked_root,
        bbox=args.bbox,
        tile_name=args.tile,
        tiles=tiles,
        cell_size=args.cell_size,
        dry_run=args.dry_run,
        force=args.force,
        models_list=args.models_list,
        list_groups=args.list_group,
        list_statuses=args.list_status,
        list_resolvable_only=args.list_resolvable_only,
        list_limit=args.list_limit,
    )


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
        shard_dir=args.shard_dir,
        exclude_groups=args.exclude_group,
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
    reader_options = (
        args.bbox is not None
        or args.tile is not None
        or args.sandbox
        or args.tiles_file is not None
    )
    if args.reader_path is not None or reader_options:
        if args.extractor_cmd:
            raise ValueError("--extractor-cmd cannot be combined with reader/tile options")
        if args.reader_path is None:
            raise ValueError("reader-based terrain options require --reader-path")
        tiles = load_tiles(args.tiles_file) if args.tile or args.tiles_file else None
        return run_wrp_terrain(
            source=args.wrp,
            output=args.output,
            reader_path=args.reader_path,
            bbox=args.bbox,
            tile_name=args.tile,
            sandbox=args.sandbox,
            tiles=tiles,
            dry_run=args.dry_run,
            force=args.force,
        )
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


def cmd_landscape(args: argparse.Namespace) -> dict:
    tiles = load_tiles(args.tiles_file) if args.tile and args.tiles_file else None
    return run_landscape(
        terrain_dir=args.terrain_dir,
        output=args.output,
        size=args.size,
        center=args.center,
        tile_name=args.tile,
        tiles=tiles,
        dry_run=args.dry_run,
        force=args.force,
        full_map=args.full_map,
    )


def add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="print the plan without writing")
    parser.add_argument("--force", action="store_true", help="ignore the hash/mtime cache")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="extract", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    wrp_placements = subparsers.add_parser(
        "wrp-placements", help="dump .wrp object placements to raw JSON"
    )
    wrp_placements.add_argument("--wrp", required=True, type=Path, help="input DayZ .wrp file")
    wrp_placements.add_argument("--output", required=False, type=Path, help="raw placements JSON (not used with --stats-only)")
    wrp_placements.add_argument(
        "--stats-only",
        action="store_true",
        help="collect object statistics without writing a placements file",
    )
    wrp_placements.add_argument(
        "--reader-path",
        type=Path,
        help="path to a dayz-wrp-reader checkout (otherwise use PYTHONPATH)",
    )
    wrp_placements.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("MINX", "MINZ", "MAXX", "MAXZ"),
        help="optional DayZ-meter filter applied while dumping (X east, Z north)",
    )
    add_common_flags(wrp_placements)
    wrp_placements.set_defaults(func=cmd_wrp_placements)

    census_parser = subparsers.add_parser(
        "census", help="stream a .wrp into a small island census report"
    )
    census_parser.add_argument("--wrp", required=True, type=Path, help="input DayZ .wrp file")
    census_parser.add_argument(
        "--reader-path",
        type=Path,
        help="path to a dayz-wrp-reader checkout (otherwise use PYTHONPATH)",
    )
    census_parser.add_argument("--output", required=True, type=Path, help="census JSON report")
    census_parser.add_argument(
        "--models-manifest", type=Path, help="optional A3 models_manifest.json"
    )
    census_parser.add_argument(
        "--unpacked-root", type=Path, help="optional folder of unpacked archives"
    )
    census_parser.add_argument(
        "--models-list",
        type=Path,
        help="also write an A3 models list from the census model rows",
    )
    census_parser.add_argument(
        "--list-group",
        action="append",
        choices=GROUPS,
        default=[],
        metavar="NAME",
        help="limit the models list to a group; repeat to combine groups",
    )
    census_parser.add_argument(
        "--list-status",
        action="append",
        choices=LIST_STATUSES,
        default=[],
        metavar="STATUS",
        help="limit the models list to a manifest status; requires --models-manifest",
    )
    census_parser.add_argument(
        "--list-resolvable-only",
        action="store_true",
        help="drop models that do not resolve in --unpacked-root",
    )
    census_parser.add_argument(
        "--list-limit",
        type=int,
        metavar="N",
        help="keep the N models with the most objects in the models list",
    )
    census_parser.add_argument(
        "--cell-size",
        type=float,
        default=480.0,
        metavar="METERS",
        help="census grid size in DayZ meters (default 480)",
    )
    census_parser.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("MINX", "MINZ", "MAXX", "MAXZ"),
        help="optional DayZ-meter filter applied while streaming",
    )
    census_parser.add_argument("--tile", help="named sandbox tile preset for the bbox")
    census_parser.add_argument("--tiles-file", type=Path, help="override tile presets JSON")
    add_common_flags(census_parser)
    census_parser.set_defaults(func=cmd_census)

    placements = subparsers.add_parser(
        "placements", help="convert raw placements JSON to a validated UE5 manifest"
    )
    placements.add_argument("--input", required=True, type=Path, help="raw placements JSON")
    placements.add_argument("--output", required=False, type=Path, help="UE5 placements JSON (single-file mode)")
    placements.add_argument(
        "--shard-dir",
        type=Path,
        help="write one UE5 JSON file per placement shard and shards_index.json",
    )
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
    placements.add_argument(
        "--exclude-group",
        action="append",
        choices=("vegetation", "roads", "rocks", "structures", "other"),
        help="leave this census group out of the shards (repeatable; needs --shard-dir), "
        "for example --exclude-group vegetation",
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
    heightmap.add_argument(
        "--reader-path",
        type=Path,
        help="use dayz-wrp-reader for terrain export instead of an external executable",
    )
    heightmap.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("MINX", "MINZ", "MAXX", "MAXZ"),
        help="crop terrain grids to a DayZ-meter bbox (X east, Z north)",
    )
    heightmap.add_argument(
        "--sandbox", action="store_true", help="label reader-based terrain output 1km_sandbox"
    )
    heightmap.add_argument("--tile", help="named sandbox tile preset for reader-based terrain export")
    heightmap.add_argument(
        "--tiles-file", type=Path, help="override tile presets JSON for reader-based terrain export"
    )
    add_common_flags(heightmap)
    heightmap.set_defaults(func=cmd_heightmap)

    landscape = subparsers.add_parser(
        "landscape",
        help="export a UE5-ready Landscape heightmap window from a terrain export",
    )
    landscape.add_argument(
        "--terrain-dir", required=True, type=Path, help="output directory of 'heightmap'"
    )
    landscape.add_argument("--output", required=True, type=Path, help="landscape output directory")
    landscape.add_argument(
        "--size",
        type=int,
        default=None,
        help=f"Landscape vertex count per side (default {DEFAULT_SIZE}; 2080 with --full-map)",
    )
    landscape.add_argument(
        "--full-map",
        action="store_true",
        help="export the whole map (needs a 'heightmap' export without --bbox) as a 2080 vertex Landscape",
    )
    landscape.add_argument(
        "--center",
        type=float,
        nargs=2,
        metavar=("X", "Z"),
        help="window center in DayZ meters (default: center of the exported crop)",
    )
    landscape.add_argument("--tile", help="center the window on a named sandbox tile preset")
    landscape.add_argument("--tiles-file", type=Path, help="override tile presets JSON")
    add_common_flags(landscape)
    landscape.set_defaults(func=cmd_landscape)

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
