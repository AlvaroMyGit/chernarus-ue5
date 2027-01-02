"""Put the A9 satellite mosaic on the Landscape as its ground colour (slice B10, step 1).

Run inside the editor, for example headless (with the level's project closed in the editor):

    UnrealEditor-Cmd.exe Project.uproject /Game/Maps/Chernarus_Island -unattended -nullrhi
        -ExecCmds="py <launcher.py>,QUIT_EDITOR"

where the launcher sets ``sys.argv`` (``-ExecCmds`` splits on commas and cannot carry paths with
spaces) and runs this file. Arguments:

    mosaic_png          the mosaic written by ``tools/06_ground/ground_cli.py mosaic`` (for
                        example ground_color_8192.png); it covers the whole island, north at the top
    --level PATH        level to change and save (default: the level that is open)
    --texture-path P    where the texture goes (default /Game/Maps/Ground/T_GroundColor)
    --material-path P   where the material goes (default /Game/Maps/Ground/M_ChernarusGround)
    --extent-m N        side of the square the mosaic covers, in metres (default 15360 = 32 tiles of 480 m)
    --no-save           do everything except saving the level (the assets are still written)

What it does
------------
1. imports the mosaic as a virtual texture (sRGB colour; above 8192 px the engine needs it),
2. builds the material: the world position of each pixel gives the texture position,
   ``U = Y / extent`` and ``V = 1 - X / extent`` (UE X is north and UE Y is east, both in cm from the
   DayZ origin; the mosaic has north at the top and west at the left), sampled as virtual
   texture colour into Base Color, rough and non-metallic,
3. assigns it to the Landscape and to every streaming proxy of the level, and saves the level.

The last log line is ``RESULT PASS`` or ``RESULT FAIL``.
"""

import shutil
import sys
import tempfile
from pathlib import Path

import unreal

DEFAULT_TEXTURE = "/Game/Maps/Ground/T_GroundColor"
DEFAULT_MATERIAL = "/Game/Maps/Ground/M_ChernarusGround"
DEFAULT_EXTENT_M = 15360.0


def log(message):
    unreal.log("B10: " + message)


def parse_args(argv):
    options = {
        "mosaic": None,
        "level": None,
        "texture_path": DEFAULT_TEXTURE,
        "material_path": DEFAULT_MATERIAL,
        "extent_m": DEFAULT_EXTENT_M,
        "save": True,
    }
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--no-save":
            options["save"] = False
        elif arg in ("--level", "--texture-path", "--material-path", "--extent-m"):
            if not args:
                raise ValueError("%s needs a value" % arg)
            value = args.pop(0)
            key = arg[2:].replace("-", "_")
            options[key] = float(value) if key == "extent_m" else value
        elif arg.startswith("--"):
            raise ValueError("unknown option %s" % arg)
        elif options["mosaic"] is None:
            options["mosaic"] = arg
        else:
            raise ValueError("unexpected argument %s" % arg)
    if options["mosaic"] is None:
        raise ValueError("usage: apply_ground_color.py mosaic_png [--level P] [--texture-path P] [--material-path P] [--extent-m N] [--no-save]")
    if not Path(options["mosaic"]).is_file():
        raise ValueError("mosaic not found: %s" % options["mosaic"])
    if not options["extent_m"] > 0:
        raise ValueError("--extent-m must be positive")
    return options


def split_path(asset_path):
    folder, _, name = asset_path.rpartition("/")
    return folder, name


def png_width(path):
    """Width of a PNG read from its header (the engine's Python has no imaging library)."""
    with open(path, "rb") as handle:
        header = handle.read(24)
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file: %s" % path)
    return int.from_bytes(header[16:20], "big")


def import_texture(mosaic, asset_path):
    folder, name = split_path(asset_path)
    # The engine's importer treats files such as ground_color_4096.png and ground_color_8192.png that sit side
    # by side as numbered image tiles of one texture (a 4-digit number at the end of the name) and imports them
    # as blocks of one texture: the result was the 4096 px picture. So the mosaic is copied alone into a
    # fresh folder under a neutral name, and a texture left from an earlier import is deleted first.
    # Everything that can be checked on the file alone is checked before the old texture is touched.
    wanted = png_width(mosaic)
    if wanted & (wanted - 1):
        raise RuntimeError(
            "the mosaic is %d px wide; the engine only keeps the virtual texture flag (and full mips) on powers of two. "
            "Make one with ground_cli.py resample." % wanted)
    old = unreal.load_asset(asset_path)
    if old is not None:
        unreal.EditorAssetLibrary.delete_loaded_asset(old)
    staging = tempfile.mkdtemp(prefix="ground_import_")
    try:
        source = Path(staging) / "groundcolor.png"
        shutil.copyfile(str(Path(mosaic)), str(source))
        task = unreal.AssetImportTask()
        task.set_editor_property("filename", str(source))
        task.set_editor_property("destination_path", folder)
        task.set_editor_property("destination_name", name)
        task.set_editor_property("automated", True)
        task.set_editor_property("replace_existing", True)
        task.set_editor_property("save", False)
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    texture = unreal.load_asset(asset_path)
    if texture is None:
        raise RuntimeError("the mosaic could not be imported as %s" % asset_path)
    if texture.blueprint_get_size_x() != wanted or texture.blueprint_get_size_y() != wanted:
        raise RuntimeError("the texture is %d x %d but the mosaic is %d x %d" % (
            texture.blueprint_get_size_x(), texture.blueprint_get_size_y(), wanted, wanted))
    texture.set_editor_property("virtual_texture_streaming", True)
    texture.set_editor_property("srgb", True)
    texture.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
    texture.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_FROM_TEXTURE_GROUP)
    texture.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
    texture.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    if not texture.get_editor_property("virtual_texture_streaming"):
        raise RuntimeError("the engine did not keep the virtual texture flag on %s" % asset_path)
    texture.modify()
    if not unreal.EditorAssetLibrary.save_loaded_asset(texture):
        raise RuntimeError("the texture %s could not be saved" % asset_path)
    log("imported %s (%d x %d, virtual texture %s)" % (
        asset_path, texture.blueprint_get_size_x(), texture.blueprint_get_size_y(),
        texture.get_editor_property("virtual_texture_streaming")))
    return texture


def _node(material, cls, x, y):
    return unreal.MaterialEditingLibrary.create_material_expression(material, cls, x, y)


def build_material(asset_path, texture, extent_m):
    mel = unreal.MaterialEditingLibrary
    folder, name = split_path(asset_path)
    existing = unreal.load_asset(asset_path)
    if existing is not None:
        unreal.EditorAssetLibrary.delete_loaded_asset(existing)
    material = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if material is None:
        raise RuntimeError("could not create the material %s" % asset_path)

    extent_cm = extent_m * 100.0
    position = _node(material, unreal.MaterialExpressionWorldPosition, -1400, 0)
    # A component mask keeps R and G by default, so every channel is set on purpose: x is X alone, y is Y alone.
    x = _node(material, unreal.MaterialExpressionComponentMask, -1150, -100)
    y = _node(material, unreal.MaterialExpressionComponentMask, -1150, 100)
    for node, keep in ((x, "r"), (y, "g")):
        for channel in "rgba":
            node.set_editor_property(channel, channel == keep)
    mel.connect_material_expressions(position, "", x, "")
    mel.connect_material_expressions(position, "", y, "")

    # U = Y / extent (east), V = 1 - X / extent (north at the top of the image)
    u = _node(material, unreal.MaterialExpressionDivide, -900, 100)
    u.set_editor_property("const_b", extent_cm)
    mel.connect_material_expressions(y, "", u, "A")
    v_div = _node(material, unreal.MaterialExpressionDivide, -900, -100)
    v_div.set_editor_property("const_b", extent_cm)
    mel.connect_material_expressions(x, "", v_div, "A")
    v = _node(material, unreal.MaterialExpressionOneMinus, -650, -100)
    mel.connect_material_expressions(v_div, "", v, "")
    uv = _node(material, unreal.MaterialExpressionAppendVector, -400, 0)
    mel.connect_material_expressions(u, "", uv, "A")
    mel.connect_material_expressions(v, "", uv, "B")

    sample = _node(material, unreal.MaterialExpressionTextureSampleParameter2D, -150, 0)
    sample.set_editor_property("parameter_name", "GroundColor")
    sample.set_editor_property("texture", texture)
    sample.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_VIRTUAL_COLOR)
    mel.connect_material_expressions(uv, "", sample, "UVs")
    mel.connect_material_property(sample, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)

    roughness = _node(material, unreal.MaterialExpressionConstant, -150, 300)
    roughness.set_editor_property("r", 0.92)
    mel.connect_material_property(roughness, "", unreal.MaterialProperty.MP_ROUGHNESS)

    mel.recompile_material(material)
    errors = mel.get_statistics(material)
    log("material statistics: %s" % (errors,))
    if not unreal.EditorAssetLibrary.save_loaded_asset(material):
        raise RuntimeError("the material %s could not be saved" % material_path)
    log("created material %s" % asset_path)
    return material


def landscapes():
    actors = unreal.EditorLevelLibrary.get_all_level_actors()
    return [a for a in actors if isinstance(a, unreal.LandscapeProxy)]


def main(argv):
    options = parse_args(argv)
    if options["level"]:
        if not unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).load_level(options["level"]):
            raise RuntimeError("could not load %s" % options["level"])
    texture = import_texture(options["mosaic"], options["texture_path"])
    material = build_material(options["material_path"], texture, options["extent_m"])

    changed = 0
    for landscape in landscapes():
        landscape.set_editor_property("landscape_material", material)
        landscape.modify()
        changed += 1
    log("assigned the material to %d Landscape actors" % changed)
    if changed == 0:
        raise RuntimeError("the level has no Landscape")
    wrong = [a.get_name() for a in landscapes() if a.get_editor_property("landscape_material") != material]
    if wrong:
        raise RuntimeError("material not set on: %s" % ", ".join(wrong[:5]))

    if options["save"]:
        if not unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level():
            raise RuntimeError("could not save the level")
        log("saved the level")
    return True


try:
    ok = main(sys.argv[1:])
except Exception as error:  # the log line is the contract with the caller
    unreal.log_error("B10: %r" % (error,))
    ok = False
unreal.log("B10: RESULT %s" % ("PASS" if ok else "FAIL"))
if not ok:
    raise SystemExit(1)
