"""Create the Chernarus Landscape from the offline `landscape` export.

Run inside the editor, for example headless:

    UnrealEditor-Cmd.exe Project.uproject -unattended -nullrhi -ExecCmds=
        "py Content/Python/import_landscape.py <landscape_dir>,QUIT_EDITOR"

(`-ExecCmds` splits on commas: pass a single path argument, no commas.)

Requires the ChernarusUE5Editor module (UChernarusLandscapeLibrary). The
manifest is validated first; a stale height encoding or Z scale is refused (the
expected values below mirror tools/03_coord_transform/config.py). The Landscape
is built in a new blank map that is not saved: this script is a check, and world
assembly (slice B4) creates the map that is kept. It stops if the editor has
unsaved changes, and ends with an error if any check fails. After import the
script checks the result two ways:

1. Exact: every vertex is read back from the heightmap texture and compared with
   the source .r16 as raw uint16 (the hard gate; proves the data is preserved).
2. Through the engine: interior vertices are sampled via UE's collision
   (ALandscapeProxy::GetHeightAtLocation) at their world position, which proves
   orientation, scale and height decoding as the game will see them.

Known engine behavior: Chaos' height lookup is unreliable on the outermost row
and column of a Landscape (measured up to 3.3 m off while the texture data is
exact). It is reported as INFO and does not fail the run; interior vertices and
component borders are exact to < 0.2 cm.
"""

import array
import json
import random
import sys
from pathlib import Path

import unreal

LABEL = "Chernarus_Landscape"
EXPECTED_ENCODING = "ue-landscape-z200-mid32768-v1"
EXPECTED_Z_SCALE = 200.0
SAMPLE_COUNT = 20
EDGE_NUDGE_CM = 0.05  # keeps the informational edge samples inside the last cell
TOLERANCE_CM = 0.5  # one height step is 200 / 128 = 1.5625 cm; interior sampling is exact at vertices


def log(message):
    unreal.log("B2: " + message)


def load_manifest(directory):
    manifest = json.loads((directory / "landscape_manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise SystemExit("unsupported landscape manifest schema_version %r" % manifest["schema_version"])
    if manifest["height_encoding"] != EXPECTED_ENCODING:
        raise SystemExit(
            "height encoding %r does not match %r; re-export with the current tools"
            % (manifest["height_encoding"], EXPECTED_ENCODING)
        )
    if abs(manifest["scale_ue"][2] - EXPECTED_Z_SCALE) > 1e-6:
        raise SystemExit("manifest Z scale %r disagrees with config.LANDSCAPE_Z_SCALE" % manifest["scale_ue"][2])
    return manifest


def open_blank_map():
    """Start from an empty level, but never throw away unsaved work."""
    utils = unreal.EditorLoadingAndSavingUtils
    unsaved = list(utils.get_dirty_map_packages()) + list(utils.get_dirty_content_packages())
    if unsaved:
        raise SystemExit("unsaved changes in the editor; save or discard them first: %s"
                         % ", ".join(package.get_name() for package in unsaved))
    utils.new_blank_map(False)


def expected_world_z(manifest, heights, row, col):
    """World Z of vertex (row, col): decode exactly as UE does."""
    size = manifest["size"]
    value = heights[row * size + col]
    return manifest["location_ue_cm"][2] + (value - 32768) / 128.0 * manifest["scale_ue"][2]


def vertex_world_xy(manifest, row, col):
    """Image row is +Y (east), image column is +X (north); actor origin is vertex (0, 0)."""
    cell_cm = manifest["scale_ue"][0]
    return (
        manifest["location_ue_cm"][0] + col * cell_cm,
        manifest["location_ue_cm"][1] + row * cell_cm,
    )


def verify(landscape, manifest, directory):
    size = manifest["size"]
    heights = array.array("H")
    with open(directory / manifest["heightmap_r16"], "rb") as handle:
        heights.frombytes(handle.read())
    if sys.byteorder != "little":
        heights.byteswap()

    location = landscape.get_actor_location()
    scale = landscape.get_actor_scale3d()
    log("actor location (%.1f, %.1f, %.1f) manifest %s" % (location.x, location.y, location.z, manifest["location_ue_cm"]))
    log("actor scale (%.1f, %.1f, %.1f) manifest %s" % (scale.x, scale.y, scale.z, manifest["scale_ue"]))
    transform_ok = (
        abs(location.x - manifest["location_ue_cm"][0]) < 1e-3
        and abs(location.y - manifest["location_ue_cm"][1]) < 1e-3
        and abs(location.z - manifest["location_ue_cm"][2]) < 1e-3
        and abs(scale.x - manifest["scale_ue"][0]) < 1e-3
        and abs(scale.y - manifest["scale_ue"][1]) < 1e-3
        and abs(scale.z - manifest["scale_ue"][2]) < 1e-3
    )

    # 1. Exact gate: every stored vertex against the source file.
    result = unreal.ChernarusLandscapeLibrary.verify_landscape_against_r16(
        landscape, str(directory / manifest["heightmap_r16"]), size
    )
    # Python binding of bool + two out-params: a (mismatches, max_delta) tuple on success.
    exact_ok = bool(result) and result[0] == 0
    log("exact readback of %d vertices: %s" % (size * size, "0 mismatches" if exact_ok else "MISMATCH %r" % (result,)))

    # 2. Through the engine's collision, interior vertices only (see the module docstring).
    last = size - 1
    picks = [(0, 0), (last // 2, last // 2), (0, last - 1), (last - 1, 0), (last - 1, last - 1)]
    rng = random.Random(1)
    picks += [(rng.randrange(last), rng.randrange(last)) for _ in range(SAMPLE_COUNT)]

    worst = 0.0
    misses = 0
    for row, col in picks:
        x, y = vertex_world_xy(manifest, row, col)
        want = expected_world_z(manifest, heights, row, col)
        # Python binding of the bool + out-param UFUNCTION: the height on success, None on failure.
        got = unreal.ChernarusLandscapeLibrary.get_landscape_height_at_xy(landscape, unreal.Vector2D(x, y))
        if got is None:
            misses += 1
            log("no collision height at vertex (row %d, col %d) world (%.0f, %.0f)" % (row, col, x, y))
            continue
        diff = abs(got - want)
        worst = max(worst, diff)
        if diff > TOLERANCE_CM:
            log("MISMATCH vertex (row %d, col %d): engine %.3f cm, expected %.3f cm" % (row, col, got, want))
    log("collision-sampled %d interior vertices, misses %d, worst |engine - expected| = %.3f cm" % (len(picks), misses, worst))

    # Informational: the outermost row/column through Chaos' lookup.
    edge_worst = 0.0
    for index in range(0, size, 12):
        for row, col in ((index, last), (last, index)):
            x, y = vertex_world_xy(manifest, row, col)
            got = unreal.ChernarusLandscapeLibrary.get_landscape_height_at_xy(
                landscape, unreal.Vector2D(x - (EDGE_NUDGE_CM if col == last else 0.0), y - (EDGE_NUDGE_CM if row == last else 0.0))
            )
            if got is not None:
                edge_worst = max(edge_worst, abs(got - expected_world_z(manifest, heights, row, col)))
    log("INFO max-edge collision lookup deviates up to %.1f cm (texture data exact; engine quirk, not gated)" % edge_worst)

    center_x, center_y, center_z = manifest["center_ue_cm"]
    got = unreal.ChernarusLandscapeLibrary.get_landscape_height_at_xy(landscape, unreal.Vector2D(center_x, center_y))
    if got is not None:
        log("firehouse (%.0f, %.0f): engine ground %.1f cm, manifest %.1f cm, delta %.2f cm"
            % (center_x, center_y, got, center_z, got - center_z))
    else:
        log("firehouse (%.0f, %.0f): no collision height" % (center_x, center_y))

    passed = transform_ok and exact_ok and misses == 0 and worst <= TOLERANCE_CM
    log("RESULT %s (transform_ok=%s exact_ok=%s)" % ("PASS" if passed else "FAIL", transform_ok, exact_ok))
    return passed


def main(argv):
    if not argv:
        raise SystemExit("usage: import_landscape.py <landscape_export_dir>")
    directory = Path(argv[0])
    manifest = load_manifest(directory)

    open_blank_map()
    landscape = unreal.ChernarusLandscapeLibrary.import_landscape_from_r16(
        str(directory / manifest["heightmap_r16"]),
        manifest["size"],
        unreal.Vector(*manifest["location_ue_cm"]),
        unreal.Vector(*manifest["scale_ue"]),
        LABEL,
    )
    if landscape is None:
        raise SystemExit("Landscape import failed; see the log above")
    if not verify(landscape, manifest, directory):
        raise SystemExit("Landscape verification failed; see the log above")


main(sys.argv[1:])
