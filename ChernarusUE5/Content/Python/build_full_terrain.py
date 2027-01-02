"""Build the whole-island terrain level (slice B4b).

Run inside the editor, for example headless:

    UnrealEditor-Cmd.exe Project.uproject -unattended -nullrhi -ExecCmds=
        "py Content/Python/build_full_terrain.py <landscape_dir> [options],QUIT_EDITOR"

(`-ExecCmds` splits on commas: pass options separated by spaces and keep paths free
of commas.)

Input is the folder written by `tools/01_extract/extract.py landscape --full-map`:
`landscape_manifest.json` and `landscape_heightmap.r16` (2080 x 2080 vertices at the
native 7.5 m spacing, encoding ue-landscape-z250-mid32768-v2). The script

1. makes a new World Partition level from the engine's OpenWorld template and removes
   the template's own Landscape (it keeps the sky, light and fog actors),
2. imports our Landscape with ChernarusLandscapeLibrary.import_landscape_from_r16,
3. splits it into World Partition streaming proxies
   (ChernarusLandscapeLibrary.partition_landscape, GRID_SIZE components per proxy),
4. gives it a simple terrain material tinted by height (sea floor, sand, grass, earth,
   rock), built in code so that nothing from the game is used,
5. checks the result (below) and saves the level only when every check passed.

Options:

    --grid-size N       components per streaming proxy per axis, 1 to 16 (default 4)
    --save-level PATH   save the level as this asset (default /Game/Maps/Chernarus_Full)
    --material-path P   where to create the material (default /Game/Maps/Materials/M_ChernarusTerrain)
    --streamed          let World Partition load proxies by distance (default: every proxy is
                        always loaded, so the whole island is visible when the level opens)
    --no-material       leave the default engine material on the Landscape
    --no-save           run every step and check but do not save (this also skips the material,
                        which is a file on disk and is only replaced by a run that passes and saves)

Checks, as in import_landscape.py (slice B2): every vertex is read back from the
heightmap texture and compared with the .r16 as raw uint16 (the hard gate); sampled
interior vertices are read through the engine's collision at their world position;
the actor transform matches the manifest; and the expected number of streaming
proxies exists. The last log line is `RESULT PASS` or `RESULT FAIL`.
"""

import array
import json
import math
import random
import sys
from pathlib import Path

import unreal

LABEL = "Chernarus_Landscape"
TEMPLATE = "/Engine/Maps/Templates/OpenWorld"
EXPECTED_ENCODING = "ue-landscape-z250-mid32768-v2"
EXPECTED_Z_SCALE = 250.0
QUADS_PER_COMPONENT = 63
DEFAULT_GRID_SIZE = 4
DEFAULT_LEVEL = "/Game/Maps/Chernarus_Full"
DEFAULT_MATERIAL = "/Game/Maps/Materials/M_ChernarusTerrain"
SAMPLE_COUNT = 40
TOLERANCE_CM = 0.5  # one height step is 250 / 128 = 1.953 cm; sampling at a vertex is exact

# Height bands in metres above sea level: (colour, from, to). Linear RGB.
# Below the first band the sea floor colour is used, above the last the rock colour.
BAND_COLOURS = {
    "seabed": (0.015, 0.045, 0.110),
    "sand": (0.420, 0.380, 0.250),
    "grass": (0.090, 0.180, 0.050),
    "earth": (0.200, 0.150, 0.090),
    "rock": (0.350, 0.340, 0.330),
}
BANDS = (("sand", -60.0, 0.0), ("grass", 0.0, 40.0), ("earth", 150.0, 350.0), ("rock", 350.0, 560.0))


def log(message):
    unreal.log("B4b: " + message)


def parse_args(argv):
    options = {
        "landscape_dir": None,
        "grid_size": DEFAULT_GRID_SIZE,
        "save_level": DEFAULT_LEVEL,
        "material_path": DEFAULT_MATERIAL,
        "material": True,
        "save": True,
        "streamed": False,
    }
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--no-material":
            options["material"] = False
        elif arg == "--streamed":
            options["streamed"] = True
        elif arg == "--no-save":
            options["save"] = False
        elif arg in ("--grid-size", "--save-level", "--material-path"):
            if not args:
                raise SystemExit("%s needs a value" % arg)
            value = args.pop(0)
            if arg == "--grid-size":
                try:
                    value = int(value)
                except ValueError:
                    raise SystemExit("--grid-size needs a whole number, got %r" % value)
            options[arg[2:].replace("-", "_")] = value
        elif arg.startswith("--"):
            raise SystemExit("unknown option %s" % arg)
        elif options["landscape_dir"] is None:
            options["landscape_dir"] = arg
        else:
            raise SystemExit("unexpected argument %s (keep paths free of spaces or quote them)" % arg)
    if options["landscape_dir"] is None:
        raise SystemExit("usage: build_full_terrain.py <landscape_export_dir> [--grid-size N] [--save-level P] "
                         "[--material-path P] [--no-material] [--no-save] [--streamed]")
    if not 1 <= options["grid_size"] <= 16:
        raise SystemExit("--grid-size must be 1 to 16")
    return options


def load_manifest(directory):
    manifest = json.loads((directory / "landscape_manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise SystemExit("unsupported landscape manifest schema_version %r" % manifest["schema_version"])
    if manifest["height_encoding"] != EXPECTED_ENCODING:
        raise SystemExit("height encoding %r does not match %r; re-export with the current tools"
                         % (manifest["height_encoding"], EXPECTED_ENCODING))
    if abs(manifest["scale_ue"][2] - EXPECTED_Z_SCALE) > 1e-6:
        raise SystemExit("manifest Z scale %r disagrees with config.LANDSCAPE_Z_SCALE" % manifest["scale_ue"][2])
    if manifest["quads"] % QUADS_PER_COMPONENT != 0:
        raise SystemExit("manifest quads %r is not a whole number of %d-quad components"
                         % (manifest["quads"], QUADS_PER_COMPONENT))
    return manifest


def open_world_partition_map():
    """New World Partition level from the OpenWorld template, never over unsaved work."""
    utils = unreal.EditorLoadingAndSavingUtils
    unsaved = list(utils.get_dirty_map_packages()) + list(utils.get_dirty_content_packages())
    if unsaved:
        raise SystemExit("unsaved changes in the editor; save or discard them first: %s"
                         % ", ".join(package.get_name() for package in unsaved))
    world = utils.new_map_from_template(TEMPLATE, False)
    if world is None:
        raise SystemExit("could not create a map from %s" % TEMPLATE)
    return world


def remove_template_landscape():
    """The OpenWorld template ships its own Landscape and proxies; ours replaces them."""
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    doomed = [actor for actor in subsystem.get_all_level_actors()
              if actor.get_class().get_name() in ("Landscape", "LandscapeStreamingProxy")]
    for actor in doomed:
        subsystem.destroy_actor(actor)
    log("removed %d template Landscape actors" % len(doomed))
    kept = sorted(set(actor.get_class().get_name() for actor in subsystem.get_all_level_actors()))
    log("template actors kept: %s" % ", ".join(kept))


def count_proxies():
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    return sum(1 for actor in subsystem.get_all_level_actors()
               if actor.get_class().get_name() == "LandscapeStreamingProxy")


def make_proxies_always_loaded():
    """A World Partition level opens with only the cells near the origin loaded. The terrain is
    the one thing that must always be there, so its proxies are not spatially loaded."""
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    changed = 0
    for actor in subsystem.get_all_level_actors():
        if actor.get_class().get_name() == "LandscapeStreamingProxy":
            actor.set_editor_property("is_spatially_loaded", False)
            changed += 1
    log("%d streaming proxies set to always loaded" % changed)
    return changed


def expected_world_z(manifest, heights, row, col):
    size = manifest["size"]
    value = heights[row * size + col]
    return manifest["location_ue_cm"][2] + (value - 32768) / 128.0 * manifest["scale_ue"][2]


def vertex_world_xy(manifest, row, col):
    """Image row is +Y (east), image column is +X (north); actor origin is vertex (0, 0)."""
    cell_cm = manifest["scale_ue"][0]
    return (manifest["location_ue_cm"][0] + col * cell_cm, manifest["location_ue_cm"][1] + row * cell_cm)


def verify(landscape, manifest, directory, options):
    size = manifest["size"]
    heights = array.array("H")
    with open(directory / manifest["heightmap_r16"], "rb") as handle:
        heights.frombytes(handle.read())
    if sys.byteorder != "little":
        heights.byteswap()

    location = landscape.get_actor_location()
    scale = landscape.get_actor_scale3d()
    transform_ok = all(
        abs(have - want) < 1e-3
        for have, want in zip((location.x, location.y, location.z, scale.x, scale.y, scale.z),
                              list(manifest["location_ue_cm"]) + list(manifest["scale_ue"]))
    )
    log("actor location (%.1f, %.1f, %.1f) scale (%.1f, %.1f, %.1f): %s"
        % (location.x, location.y, location.z, scale.x, scale.y, scale.z, "matches manifest" if transform_ok else "DIFFERS"))

    components = manifest["quads"] // QUADS_PER_COMPONENT
    per_side = int(math.ceil(components / float(options["grid_size"])))
    want_proxies = per_side * per_side
    have_proxies = count_proxies()
    proxies_ok = have_proxies == want_proxies
    log("%d x %d components, %d per proxy: expected %d streaming proxies, found %d%s"
        % (components, components, options["grid_size"], want_proxies, have_proxies, "" if proxies_ok else " MISMATCH"))

    result = unreal.ChernarusLandscapeLibrary.verify_landscape_against_r16(
        landscape, str(directory / manifest["heightmap_r16"]), size)
    exact_ok = bool(result) and result[0] == 0
    log("exact readback of %d vertices: %s" % (size * size, "0 mismatches" if exact_ok else "MISMATCH %r" % (result,)))

    # Through the engine's collision, interior vertices only (the outermost row and column are
    # unreliable in Chaos' height lookup, see import_landscape.py).
    last = size - 1
    picks = [(1, 1), (last // 2, last // 2), (1, last - 1), (last - 1, 1), (last - 1, last - 1)]
    rng = random.Random(1)
    picks += [(rng.randrange(1, last), rng.randrange(1, last)) for _ in range(SAMPLE_COUNT)]
    worst = 0.0
    misses = 0
    for row, col in picks:
        x, y = vertex_world_xy(manifest, row, col)
        want = expected_world_z(manifest, heights, row, col)
        got = unreal.ChernarusLandscapeLibrary.get_landscape_height_at_xy(landscape, unreal.Vector2D(x, y))
        if got is None:
            misses += 1
            log("no collision height at vertex (row %d, col %d) world (%.0f, %.0f)" % (row, col, x, y))
            continue
        worst = max(worst, abs(got - want))
        if abs(got - want) > TOLERANCE_CM:
            log("MISMATCH vertex (row %d, col %d): engine %.3f cm, expected %.3f cm" % (row, col, got, want))
    log("collision-sampled %d interior vertices, misses %d, worst |engine - expected| = %.3f cm"
        % (len(picks), misses, worst))

    passed = transform_ok and proxies_ok and exact_ok and misses == 0 and worst <= TOLERANCE_CM
    log("checks: transform=%s proxies=%s exact=%s collision=%s" % (transform_ok, proxies_ok, exact_ok, misses == 0 and worst <= TOLERANCE_CM))
    return passed


def _expression(material, cls, x, y):
    return unreal.MaterialEditingLibrary.create_material_expression(material, cls, x, y)


def _band_alpha(material, world_z, low_m, high_m, x, y):
    """saturate((z - low) / (high - low)) with z in cm."""
    mel = unreal.MaterialEditingLibrary
    subtract = _expression(material, unreal.MaterialExpressionSubtract, x, y)
    subtract.set_editor_property("const_b", low_m * 100.0)
    mel.connect_material_expressions(world_z, "", subtract, "A")
    divide = _expression(material, unreal.MaterialExpressionDivide, x + 160, y)
    divide.set_editor_property("const_b", (high_m - low_m) * 100.0)
    mel.connect_material_expressions(subtract, "", divide, "A")
    saturate = _expression(material, unreal.MaterialExpressionSaturate, x + 320, y)
    mel.connect_material_expressions(divide, "", saturate, "")
    return saturate


def build_material(path):
    """A flat material whose colour depends only on world height; nothing comes from the game."""
    mel = unreal.MaterialEditingLibrary
    folder, _, name = path.rpartition("/")
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        unreal.EditorAssetLibrary.delete_asset(path)
    material = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if material is None:
        raise RuntimeError("could not create %s" % path)

    position = _expression(material, unreal.MaterialExpressionWorldPosition, -1400, 0)
    world_z = _expression(material, unreal.MaterialExpressionComponentMask, -1150, 0)
    for channel in ("r", "g", "a"):
        world_z.set_editor_property(channel, False)
    world_z.set_editor_property("b", True)
    mel.connect_material_expressions(position, "", world_z, "")

    def colour(name_, x, y):
        node = _expression(material, unreal.MaterialExpressionConstant3Vector, x, y)
        r, g, b = BAND_COLOURS[name_]
        node.set_editor_property("constant", unreal.LinearColor(r, g, b, 1.0))
        return node

    current = colour("seabed", -900, -400)
    for index, (band, low, high) in enumerate(BANDS):
        row = 250 * index
        alpha = _band_alpha(material, world_z, low, high, -900, 300 + row)
        target = colour(band, -300, 300 + row)
        mix = _expression(material, unreal.MaterialExpressionLinearInterpolate, 100 + 250 * index, -300 + row)
        mel.connect_material_expressions(current, "", mix, "A")
        mel.connect_material_expressions(target, "", mix, "B")
        mel.connect_material_expressions(alpha, "", mix, "Alpha")
        current = mix
    mel.connect_material_property(current, "", unreal.MaterialProperty.MP_BASE_COLOR)

    roughness = _expression(material, unreal.MaterialExpressionConstant, 600, 250)
    roughness.set_editor_property("r", 0.95)
    mel.connect_material_property(roughness, "", unreal.MaterialProperty.MP_ROUGHNESS)

    mel.recompile_material(material)
    unreal.EditorAssetLibrary.save_asset(path)
    log("created material %s" % path)
    return material


def main(argv):
    options = parse_args(argv)
    directory = Path(options["landscape_dir"])
    manifest = load_manifest(directory)

    open_world_partition_map()
    remove_template_landscape()

    landscape = unreal.ChernarusLandscapeLibrary.import_landscape_from_r16(
        str(directory / manifest["heightmap_r16"]), manifest["size"],
        unreal.Vector(*manifest["location_ue_cm"]), unreal.Vector(*manifest["scale_ue"]), LABEL)
    if landscape is None:
        raise SystemExit("Landscape import failed; see the log above")
    proxies = unreal.ChernarusLandscapeLibrary.partition_landscape(landscape, options["grid_size"])
    if proxies < 0:
        raise SystemExit("could not split the Landscape into streaming proxies; see the log above")
    log("Landscape split into %d streaming proxies" % proxies)
    if not options["streamed"] and make_proxies_always_loaded() != proxies:
        raise SystemExit("could not set every streaming proxy to always loaded")

    if not verify(landscape, manifest, directory, options):
        log("RESULT FAIL")
        raise SystemExit("terrain verification failed; the level was not saved")

    # The material is an asset on disk, so it is only replaced once the terrain has passed and
    # the run is going to save (a --no-save run, or a failed check, leaves existing assets alone).
    if options["material"] and not options["save"]:
        log("material step skipped because of --no-save")
    elif options["material"]:
        try:
            material = build_material(options["material_path"])
            landscape.set_editor_property("landscape_material", material)
            log("assigned %s to the Landscape" % options["material_path"])
        except Exception as error:  # the terrain is still usable with the default material
            log("WARNING material step failed, keeping the default material: %r" % (error,))

    if options["save"]:
        world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
        if not unreal.EditorLoadingAndSavingUtils.save_map(world, options["save_level"]):
            log("RESULT FAIL")
            raise SystemExit("could not save the level as %s" % options["save_level"])
        log("saved level %s" % options["save_level"])
    log("RESULT PASS" + ("" if options["save"] else " (not saved)"))


if not globals().get("BUILD_FULL_TERRAIN_IMPORT_ONLY"):
    main(sys.argv[1:])
