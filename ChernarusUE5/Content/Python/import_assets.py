"""Import the converted models, textures and materials into Unreal (slice B8).

Run inside the editor, for example headless:

    UnrealEditor-Cmd.exe Project.uproject -unattended -nullrhi -ExecCmds=
        "py Content/Python/import_assets.py [options],QUIT_EDITOR"

(`-ExecCmds` splits on commas and spaces: keep paths free of both, or start the script
through a small launcher that calls runpy.)

This file grows in steps. Step 1, implemented now, builds the three master materials
that every material instance of the island will use. Later steps execute the
`import_plan.json` that slice A5 writes: textures, material instances, static meshes
with their material slots assigned by index, and a read-back check.

The master materials (nothing in them comes from the game)
----------------------------------------------------------
`M_Chernarus_Opaque`, `M_Chernarus_Cutout` (masked, two sided) and `M_Chernarus_Blend`
(translucent). They share one graph and one set of parameters, so an instance can be
moved between them. Each of the three roles is either a texture or a constant:

    BaseColorTex / BaseColorConst (rgba) / UseBaseColorTex (0 or 1)
    NormalTex    / NormalConst    (rgba) / UseNormalTex
    ORMTex       / ORMConst       (rgba) / UseORMTex

The constants use the encoding of `materials.json` (slice A4): the normal constant is a
colour (flat is 0.5, 0.5, 1.0) and the ORM constant is red = ambient occlusion, green =
roughness, blue = metallic. The alpha of the base colour (texture or constant) drives
the mask of the cutout master and the opacity of the blend master.

Step 1 ends by making a throw-away instance of each master, setting one parameter of
every kind and reading it back; the last log line is `RESULT PASS` or `RESULT FAIL`.
"""

import struct
import sys
import tempfile
import zlib
from pathlib import Path

import unreal

DEFAULT_MASTER_ROOT = "/Game/Materials/Masters"
WHITE_TEXTURE = "/Engine/EngineResources/WhiteSquareTexture"
FLAT_NORMAL_TEXTURE = "/Engine/EngineMaterials/DefaultNormal"
MASK_CLIP_VALUE = 0.33
DEFAULT_ORM_NAME = "T_Chernarus_DefaultORM"  # a 1 x 1 white mask texture, see ensure_default_orm()

# name, blend mode (attribute of unreal.BlendMode), default for two sided
MASTERS = (
    ("M_Chernarus_Opaque", "BLEND_OPAQUE", False),
    ("M_Chernarus_Cutout", "BLEND_MASKED", True),
    ("M_Chernarus_Blend", "BLEND_TRANSLUCENT", True),
)

# Parameter names, in one place so that the instance step and the tests agree.
TEXTURE_PARAMETERS = ("BaseColorTex", "NormalTex", "ORMTex")
VECTOR_PARAMETERS = {
    "BaseColorConst": (0.5, 0.5, 0.5, 1.0),
    "NormalConst": (0.5, 0.5, 1.0, 1.0),
    "ORMConst": (1.0, 0.9, 0.0, 1.0),
}
SCALAR_PARAMETERS = ("UseBaseColorTex", "UseNormalTex", "UseORMTex")


def log(message):
    unreal.log("B8: " + message)


def parse_args(argv):
    options = {"master_root": DEFAULT_MASTER_ROOT, "masters": True, "replace": False}
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--replace":
            options["replace"] = True
        elif arg == "--no-masters":
            options["masters"] = False
        elif arg == "--master-root":
            if not args:
                raise SystemExit("--master-root needs a value")
            options["master_root"] = args.pop(0)
        else:
            raise SystemExit("unknown argument %s\nusage: import_assets.py [--master-root PATH] "
                             "[--replace] [--no-masters]" % arg)
    root = options["master_root"]
    if not root.startswith("/Game/") or root.endswith("/") or " " in root:
        raise SystemExit("--master-root must be a /Game/... folder without spaces or a trailing slash")
    return options


# ---- master materials ------------------------------------------------------------

def _node(material, cls, x, y):
    return unreal.MaterialEditingLibrary.create_material_expression(material, cls, x, y)


def _scalar(material, name, default, x, y):
    node = _node(material, unreal.MaterialExpressionScalarParameter, x, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("default_value", default)
    return node


def _vector(material, name, default, x, y):
    node = _node(material, unreal.MaterialExpressionVectorParameter, x, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("default_value", unreal.LinearColor(*default))
    return node


def _texture(material, name, default_path, sampler_type, x, y):
    node = _node(material, unreal.MaterialExpressionTextureSampleParameter2D, x, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("texture", unreal.load_asset(default_path))
    node.set_editor_property("sampler_type", sampler_type)
    return node


def _lerp(material, a, a_pin, b, b_pin, alpha, x, y):
    mel = unreal.MaterialEditingLibrary
    node = _node(material, unreal.MaterialExpressionLinearInterpolate, x, y)
    mel.connect_material_expressions(a, a_pin, node, "A")
    mel.connect_material_expressions(b, b_pin, node, "B")
    mel.connect_material_expressions(alpha, "", node, "Alpha")
    return node


def _mask(material, source, channel, x, y):
    node = _node(material, unreal.MaterialExpressionComponentMask, x, y)
    for name in ("r", "g", "b", "a"):
        node.set_editor_property(name, name == channel)
    unreal.MaterialEditingLibrary.connect_material_expressions(source, "", node, "")
    return node


def white_pixel_png():
    """A valid 1 x 1 white RGB PNG, so that the default mask texture needs no file from anywhere."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


def ensure_default_orm(root, replace):
    """The texture an ORM slot shows when an instance uses a constant instead.

    The engine's white texture is sRGB colour data, and a Masks sampler warns about it, so
    the masters get their own linear white texture (sRGB off, Masks compression).
    """
    path = "%s/%s" % (root, DEFAULT_ORM_NAME)
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        if not replace:
            return path
        unreal.EditorAssetLibrary.delete_asset(path)
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / (DEFAULT_ORM_NAME + ".png")
        source.write_bytes(white_pixel_png())
        task = unreal.AssetImportTask()
        task.set_editor_property("filename", str(source))
        task.set_editor_property("destination_path", root)
        task.set_editor_property("automated", True)
        task.set_editor_property("save", False)
        task.set_editor_property("replace_existing", True)
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    texture = unreal.load_asset(path)
    if texture is None:
        raise RuntimeError("could not create %s" % path)
    texture.set_editor_property("srgb", False)
    texture.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_MASKS)
    unreal.EditorAssetLibrary.save_asset(path)
    log("created default mask texture %s" % path)
    return path


def build_master(folder, name, blend_mode_name, two_sided, orm_default):
    """One master material with the graph described in the module docstring."""
    mel = unreal.MaterialEditingLibrary
    path = "%s/%s" % (folder, name)
    material = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if material is None:
        raise RuntimeError("could not create %s" % path)
    material.set_editor_property("blend_mode", getattr(unreal.BlendMode, blend_mode_name))
    material.set_editor_property("two_sided", two_sided)
    if blend_mode_name == "BLEND_MASKED":
        material.set_editor_property("opacity_mask_clip_value", MASK_CLIP_VALUE)

    # base colour: constant or texture
    colour_tex = _texture(material, "BaseColorTex", WHITE_TEXTURE,
                          unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, -1300, -600)
    colour_const = _vector(material, "BaseColorConst", VECTOR_PARAMETERS["BaseColorConst"], -1300, -400)
    colour_use = _scalar(material, "UseBaseColorTex", 0.0, -1300, -250)
    colour = _lerp(material, colour_const, "", colour_tex, "", colour_use, -900, -500)
    mel.connect_material_property(colour, "", unreal.MaterialProperty.MP_BASE_COLOR)
    if blend_mode_name != "BLEND_OPAQUE":
        alpha = _lerp(material, colour_const, "A", colour_tex, "A", colour_use, -900, -300)
        target = (unreal.MaterialProperty.MP_OPACITY_MASK if blend_mode_name == "BLEND_MASKED"
                  else unreal.MaterialProperty.MP_OPACITY)
        mel.connect_material_property(alpha, "", target)

    # normal: a texture sampled as a normal map gives -1..1, the constant is a colour 0..1
    normal_tex = _texture(material, "NormalTex", FLAT_NORMAL_TEXTURE,
                          unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, -1300, 100)
    normal_const = _vector(material, "NormalConst", VECTOR_PARAMETERS["NormalConst"], -1300, 350)
    normal_use = _scalar(material, "UseNormalTex", 0.0, -1300, 500)
    doubled = _node(material, unreal.MaterialExpressionMultiply, -1050, 350)
    doubled.set_editor_property("const_b", 2.0)
    mel.connect_material_expressions(normal_const, "", doubled, "A")
    unpacked = _node(material, unreal.MaterialExpressionSubtract, -900, 350)
    unpacked.set_editor_property("const_b", 1.0)
    mel.connect_material_expressions(doubled, "", unpacked, "A")
    normal = _lerp(material, unpacked, "", normal_tex, "", normal_use, -650, 250)
    mel.connect_material_property(normal, "", unreal.MaterialProperty.MP_NORMAL)

    # ORM: red ambient occlusion, green roughness, blue metallic
    orm_tex = _texture(material, "ORMTex", orm_default,
                       unreal.MaterialSamplerType.SAMPLERTYPE_MASKS, -1300, 800)
    orm_const = _vector(material, "ORMConst", VECTOR_PARAMETERS["ORMConst"], -1300, 1050)
    orm_use = _scalar(material, "UseORMTex", 0.0, -1300, 1200)
    orm = _lerp(material, orm_const, "", orm_tex, "", orm_use, -900, 950)
    for channel, prop in (("r", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION),
                          ("g", unreal.MaterialProperty.MP_ROUGHNESS),
                          ("b", unreal.MaterialProperty.MP_METALLIC)):
        mel.connect_material_property(_mask(material, orm, channel, -650, 900), "", prop)

    mel.recompile_material(material)
    unreal.EditorAssetLibrary.save_asset(path)
    log("created master %s (%s, two sided %s)" % (path, blend_mode_name, two_sided))
    return material


def build_masters(root, replace):
    """Create the three masters. An existing one is an error unless `replace`."""
    folder = root
    for name, _, _ in MASTERS:
        path = "%s/%s" % (folder, name)
        if unreal.EditorAssetLibrary.does_asset_exist(path):
            if not replace:
                raise SystemExit("%s already exists; pass --replace to rebuild it" % path)
            unreal.EditorAssetLibrary.delete_asset(path)
    orm_default = ensure_default_orm(folder, replace)
    return [build_master(folder, name, mode, two_sided, orm_default) for name, mode, two_sided in MASTERS]


def check_master(root, name, blend_mode_name, two_sided):
    """Make an instance, set one parameter of every kind, read them back, delete it."""
    mel = unreal.MaterialEditingLibrary
    parent = unreal.load_asset("%s/%s" % (root, name))
    problems = []
    if parent is None:
        return ["%s cannot be loaded" % name]
    if parent.get_editor_property("blend_mode") != getattr(unreal.BlendMode, blend_mode_name):
        problems.append("%s: wrong blend mode" % name)
    if parent.get_editor_property("two_sided") != two_sided:
        problems.append("%s: wrong two sided default" % name)
    expected = ["MP_BASE_COLOR", "MP_NORMAL", "MP_AMBIENT_OCCLUSION", "MP_ROUGHNESS", "MP_METALLIC"]
    if blend_mode_name == "BLEND_MASKED":
        expected.append("MP_OPACITY_MASK")
    elif blend_mode_name == "BLEND_TRANSLUCENT":
        expected.append("MP_OPACITY")
    for prop in expected:
        if mel.get_material_property_input_node(parent, getattr(unreal.MaterialProperty, prop)) is None:
            problems.append("%s: %s is not connected" % (name, prop))
    for names, listed in (
        (set(TEXTURE_PARAMETERS), mel.get_texture_parameter_names(parent)),
        (set(VECTOR_PARAMETERS), mel.get_vector_parameter_names(parent)),
        (set(SCALAR_PARAMETERS), mel.get_scalar_parameter_names(parent)),
    ):
        missing = names - {str(n) for n in listed}
        if missing:
            problems.append("%s: missing parameters %s" % (name, sorted(missing)))

    scratch = "/Game/ZZ_B8_Check"
    instance = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "MI_check_" + name, scratch, unreal.MaterialInstanceConstant,
        unreal.MaterialInstanceConstantFactoryNew())
    try:
        instance.set_editor_property("parent", parent)
        mel.set_material_instance_scalar_parameter_value(instance, "UseNormalTex", 1.0)
        mel.set_material_instance_vector_parameter_value(instance, "ORMConst", unreal.LinearColor(0.25, 0.5, 0.75, 1.0))
        mel.set_material_instance_texture_parameter_value(instance, "BaseColorTex", unreal.load_asset(FLAT_NORMAL_TEXTURE))
        if mel.get_material_instance_scalar_parameter_value(instance, "UseNormalTex") != 1.0:
            problems.append("%s: scalar parameter did not read back" % name)
        got = mel.get_material_instance_vector_parameter_value(instance, "ORMConst")
        if abs(got.g - 0.5) > 1e-6 or abs(got.b - 0.75) > 1e-6:
            problems.append("%s: vector parameter did not read back" % name)
        tex = mel.get_material_instance_texture_parameter_value(instance, "BaseColorTex")
        if tex is None or tex.get_path_name() != unreal.load_asset(FLAT_NORMAL_TEXTURE).get_path_name():
            problems.append("%s: texture parameter did not read back" % name)
    finally:
        unreal.EditorAssetLibrary.delete_directory(scratch)
    return problems


def main(argv):
    options = parse_args(argv)
    passed = True
    if options["masters"]:
        build_masters(options["master_root"], options["replace"])
        for name, mode, two_sided in MASTERS:
            problems = check_master(options["master_root"], name, mode, two_sided)
            for problem in problems:
                log("PROBLEM " + problem)
            passed = passed and not problems
    log("RESULT PASS" if passed else "RESULT FAIL")
    if not passed:
        raise SystemExit("import_assets checks failed; see the log above")


if not globals().get("IMPORT_ASSETS_IMPORT_ONLY"):
    main(sys.argv[1:])
