"""Import the converted models, textures and materials into Unreal (slice B8).

Run inside the editor, for example headless:

    UnrealEditor-Cmd.exe Project.uproject -unattended -nullrhi -ExecCmds=
        "py Content/Python/import_assets.py [options],QUIT_EDITOR"

(`-ExecCmds` splits on commas and spaces: keep paths free of both, or start the script
through a small launcher that calls runpy.)

This file grows in steps.

Step 1 builds the three master materials that every material instance of the island
will use (`--masters`, the default when no plan is given).

Step 2 executes the textures and materials of the `import_plan.json` that slice A5 writes
(`--plan FILE --png-root DIR`): imports every PNG the plan names with its sRGB and
compression settings, and creates one material instance per plan material (with `--replace` the
existing textures and instances are updated in place, never deleted, so what references them
keeps working), with the
texture or constant of each role. `--limit N` takes the first N materials and only the
textures they use (sandbox first). `--dry-run` checks the plan, the PNG files and the masters and
reports what would be imported, created or replaced, and writes nothing. A read-back of 25 textures and 25 instances ends the
run with `RESULT PASS` or `RESULT FAIL`.

Step 3 imports the FBX meshes of the plan (`--fbx-root DIR`, next to `--plan`): each mesh at its
planned asset path, without the materials and textures of the FBX, and then assigns the
material instance of every slot **by index** (the slot names of the FBX lose their texture part,
only the order of the manifest identifies a slot). A `null` or unmatched slot keeps the default
material. With `--fbx-root`, `--limit N` takes the first N meshes and only the materials and
textures they use. Blender leaves a "no material" slot out of the FBX when no face uses it, so a
mesh can have fewer slots than the manifest: the slots are lined up in order, a missing "no
material" slot is skipped (`align_slots`, with the raw slots that `load_raw_slots` reads from
`models_manifest.json` in `--fbx-root`),
and a mesh that still does not line up is reported and left unassigned. `--replace` re-imports a
mesh in place. The read-back checks 25 meshes: slot count,
the material of every slot, and a non-empty bounding box.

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

import json
import random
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

# plan role -> (texture parameter, constant parameter, use-texture switch)
ROLE_PARAMETERS = {
    "base_color": ("BaseColorTex", "BaseColorConst", "UseBaseColorTex"),
    "normal": ("NormalTex", "NormalConst", "UseNormalTex"),
    "orm": ("ORMTex", "ORMConst", "UseORMTex"),
}
COMPRESSION = {"default": "TC_DEFAULT", "normalmap": "TC_NORMALMAP", "masks": "TC_MASKS"}
PLAN_SCHEMA_VERSION = 1
IMPORT_BATCH = 100
MESH_BATCH = 25
CHECK_SAMPLES = 25


def log(message):
    unreal.log("B8: " + message)


def parse_args(argv):
    options = {"master_root": DEFAULT_MASTER_ROOT, "masters": None, "replace": False,
               "plan": None, "png_root": None, "limit": None, "dry_run": False, "fbx_root": None}
    args = list(argv)

    def value(name):
        if not args:
            raise SystemExit("%s needs a value" % name)
        return args.pop(0)

    while args:
        arg = args.pop(0)
        if arg == "--replace":
            options["replace"] = True
        elif arg == "--dry-run":
            options["dry_run"] = True
        elif arg == "--masters":
            options["masters"] = True
        elif arg == "--no-masters":
            options["masters"] = False
        elif arg == "--master-root":
            options["master_root"] = value(arg)
        elif arg == "--plan":
            options["plan"] = value(arg)
        elif arg == "--png-root":
            options["png_root"] = value(arg)
        elif arg == "--fbx-root":
            options["fbx_root"] = value(arg)
        elif arg == "--limit":
            text = value(arg)
            try:
                options["limit"] = int(text)
            except ValueError:
                raise SystemExit("--limit needs a whole number, got %r" % text)
            if options["limit"] < 1:
                raise SystemExit("--limit must be at least 1")
        else:
            raise SystemExit("unknown argument %s\nusage: import_assets.py [--masters|--no-masters] "
                             "[--master-root PATH] [--plan FILE --png-root DIR [--fbx-root DIR] [--limit N] [--dry-run]] [--replace]" % arg)
    root = options["master_root"]
    if not root.startswith("/Game/") or root.endswith("/") or " " in root:
        raise SystemExit("--master-root must be a /Game/... folder without spaces or a trailing slash")
    if (options["plan"] is None) != (options["png_root"] is None):
        raise SystemExit("--plan and --png-root go together")
    if options["limit"] is not None and options["plan"] is None:
        raise SystemExit("--limit only applies with --plan")
    if options["fbx_root"] is not None and options["plan"] is None:
        raise SystemExit("--fbx-root only applies with --plan")
    if options["dry_run"] and options["plan"] is None:
        raise SystemExit("--dry-run only applies with --plan")
    if options["dry_run"] and options["masters"]:
        raise SystemExit("--dry-run cannot build the masters; leave out --masters")
    if options["masters"] is None:  # the masters are step 1: the default only when no plan is given
        options["masters"] = options["plan"] is None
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
    # The placed objects are hierarchical instanced meshes; without this flag the engine shows its default
    # checker material on every one of them.
    material.set_editor_property("used_with_instanced_static_meshes", True)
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
    if not parent.get_editor_property("used_with_instanced_static_meshes"):
        problems.append("%s: not usable with instanced static meshes (the engine would draw the default material)" % name)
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


# ---- step 2: textures and material instances ------------------------------------

def load_plan(path):
    """Read import_plan.json and refuse one that cannot be executed safely."""
    plan = json.loads(Path(path).read_text(encoding="utf-8"))
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise SystemExit("import plan schema_version %r is not %d" % (plan.get("schema_version"), PLAN_SCHEMA_VERSION))
    for key in ("textures", "materials", "meshes", "summary"):
        if key not in plan:
            raise SystemExit("import plan has no %r" % key)
    collisions = [p for p in plan["summary"].get("problems", []) if "collision" in p.lower()]
    if collisions:
        raise SystemExit("import plan has asset path collisions, refusing: %s" % collisions[0])
    return plan


def select_plan(plan, limit, with_meshes=False):
    """What to run: (textures, materials, meshes).

    Without a limit everything in the plan. With a limit and no meshes, the first `limit`
    materials and the textures they use (step 2). With meshes, the first `limit` meshes and
    only the materials and textures they use, so a slice is coherent (step 3)."""
    # A model whose name cannot become an asset name has no asset path (the plan lists it as a
    # problem); it cannot be imported, so it is left out here instead of stopping the run.
    meshes = [m for m in plan["meshes"] if m.get("asset_path")] if with_meshes else []
    materials = plan["materials"]
    textures = plan["textures"]
    if limit is not None:
        if with_meshes:
            meshes = meshes[:limit]
            keys = {key for mesh in meshes for key in mesh["slots"] if key is not None}
            materials = [m for m in materials if m["key"] in keys]
        else:
            materials = materials[:limit]
        used = {m[role]["texture"] for m in materials for role in ROLE_PARAMETERS if "texture" in (m.get(role) or {})}
        textures = [t for t in textures if t["asset_path"] in used]
    return textures, materials, meshes


def split_asset_path(asset_path):
    folder, _, name = asset_path.rpartition("/")
    return folder, name


def import_textures(textures, png_root, replace):
    """Import every PNG at its planned asset path. Returns (imported, skipped, problems)."""
    library = unreal.EditorAssetLibrary
    todo, skipped, problems = [], 0, []
    for entry in textures:
        path = entry["asset_path"]
        source = Path(png_root) / entry["png"]
        if not source.is_file():
            problems.append("missing PNG %s" % entry["png"])
            continue
        if library.does_asset_exist(path) and not replace:
            skipped += 1
            continue
        # with --replace the task overwrites the existing texture in place (replace_existing);
        # deleting it first would fail, or break, while material instances still use it
        todo.append((entry, source))

    imported = 0
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    for start in range(0, len(todo), IMPORT_BATCH):
        batch = todo[start:start + IMPORT_BATCH]
        tasks = []
        for entry, source in batch:
            folder, name = split_asset_path(entry["asset_path"])
            task = unreal.AssetImportTask()
            task.set_editor_property("filename", str(source))
            task.set_editor_property("destination_path", folder)
            task.set_editor_property("destination_name", name)
            task.set_editor_property("automated", True)
            task.set_editor_property("save", False)
            task.set_editor_property("replace_existing", True)
            tasks.append(task)
        tools.import_asset_tasks(tasks)
        for entry, _ in batch:
            texture = unreal.load_asset(entry["asset_path"])
            if texture is None:
                problems.append("import failed for %s" % entry["asset_path"])
                continue
            apply_texture_settings(texture, entry)
            library.save_asset(entry["asset_path"])
            imported += 1
        log("textures %d of %d" % (min(start + IMPORT_BATCH, len(todo)), len(todo)))
    return imported, skipped, problems


def apply_texture_settings(texture, entry):
    texture.set_editor_property("srgb", bool(entry["srgb"]))
    texture.set_editor_property("compression_settings",
                                getattr(unreal.TextureCompressionSettings, COMPRESSION[entry["compression"]]))


def set_role(instance, role, value, problems, key):
    """Write one role of a plan material into an instance: texture, constant or default."""
    mel = unreal.MaterialEditingLibrary
    texture_name, const_name, use_name = ROLE_PARAMETERS[role]
    if not value or value.get("default"):
        return
    if "texture" in value:
        texture = unreal.load_asset(value["texture"])
        if texture is None:
            problems.append("%s: texture %s is not imported" % (key, value["texture"]))
            return
        mel.set_material_instance_texture_parameter_value(instance, texture_name, texture)
        mel.set_material_instance_scalar_parameter_value(instance, use_name, 1.0)
    else:
        mel.set_material_instance_vector_parameter_value(instance, const_name, unreal.LinearColor(*value["constant"]))
        mel.set_material_instance_scalar_parameter_value(instance, use_name, 0.0)


def reset_instance(instance):
    """Drop every parameter override and the two-sided override of an existing instance."""
    unreal.MaterialEditingLibrary.clear_all_material_instance_parameters(instance)
    overrides = instance.get_editor_property("base_property_overrides")
    overrides.set_editor_property("override_two_sided", False)
    instance.set_editor_property("base_property_overrides", overrides)


def create_instances(materials, master_root, replace):
    """One MaterialInstanceConstant per plan material. Returns (created, skipped, problems)."""
    library = unreal.EditorAssetLibrary
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    masters = {name: unreal.load_asset("%s/%s" % (master_root, name)) for name, _, _ in MASTERS}
    defaults = {name: two_sided for name, _, two_sided in MASTERS}
    problems = []
    for name, asset in masters.items():
        if asset is None:
            raise SystemExit("master %s/%s does not exist; run with --masters first" % (master_root, name))
    created = skipped = 0
    for index, plan_material in enumerate(materials):
        path = plan_material["asset_path"]
        exists = library.does_asset_exist(path)
        if exists and not replace:
            skipped += 1
            continue
        if exists:  # update in place: meshes reference the instance, so it must not be deleted
            instance = unreal.load_asset(path)
            if instance is not None:
                reset_instance(instance)
        else:
            folder, name = split_asset_path(path)
            instance = tools.create_asset(name, folder, unreal.MaterialInstanceConstant,
                                          unreal.MaterialInstanceConstantFactoryNew())
        if instance is None:
            problems.append("could not create %s" % path)
            continue
        master_name = plan_material["master"]
        instance.set_editor_property("parent", masters[master_name])
        for role in ROLE_PARAMETERS:
            set_role(instance, role, plan_material.get(role), problems, plan_material["key"])
        if bool(plan_material["two_sided"]) != defaults[master_name]:
            overrides = instance.get_editor_property("base_property_overrides")
            overrides.set_editor_property("override_two_sided", True)
            overrides.set_editor_property("two_sided", bool(plan_material["two_sided"]))
            instance.set_editor_property("base_property_overrides", overrides)
        unreal.MaterialEditingLibrary.update_material_instance(instance)
        library.save_asset(path)
        created += 1
        if (index + 1) % 200 == 0:
            log("material instances %d of %d" % (index + 1, len(materials)))
    return created, skipped, problems


def mesh_import_options():
    """FBX import settings: a static mesh only, no materials or textures from the file."""
    ui = unreal.FbxImportUI()
    ui.set_editor_property("import_mesh", True)
    ui.set_editor_property("import_as_skeletal", False)
    ui.set_editor_property("import_materials", False)
    ui.set_editor_property("import_textures", False)
    data = ui.get_editor_property("static_mesh_import_data")
    data.set_editor_property("combine_meshes", True)
    data.set_editor_property("generate_lightmap_u_vs", False)
    return ui


def material_paths_of(plan):
    """Plan material key -> material instance asset path (of the whole plan, not the slice)."""
    return {m["key"]: m["asset_path"] for m in plan["materials"]}


def is_no_material(raw):
    """True for a manifest slot such as "P3D: no material.036" (faces without a material)."""
    return raw.split("P3D:", 1)[-1].strip().lower().startswith("no material")


def align_slots(raw_slots, ue_names):
    """Line the manifest slots up with the slots of the imported mesh.

    Returns, for each manifest slot, the index of its slot in the mesh, or None when Blender
    left it out of the FBX (only a "no material" slot with no faces can be missing). Returns
    None when the two lists cannot be lined up."""
    result, j = [], 0
    for raw in raw_slots:
        ue_is_no_material = j < len(ue_names) and ue_names[j].strip().lower().startswith("no material")
        if is_no_material(raw):
            if ue_is_no_material:
                result.append(j)
                j += 1
            else:
                result.append(None)
        else:
            if j >= len(ue_names) or ue_is_no_material:
                return None
            result.append(j)
            j += 1
    return result if j == len(ue_names) else None


def slot_names_of(mesh):
    return [str(slot.material_slot_name) for slot in mesh.get_editor_property("static_materials")]


def slot_mapping(mesh, slots, raw_slots):
    """Mesh slot index of every plan slot (None: no such slot), or an error text.

    Without the manifest's raw slots the mapping is the identity and the counts must match."""
    names = slot_names_of(mesh)
    if raw_slots is None:
        if len(names) != len(slots):
            return "the mesh has %d material slots, the plan %d" % (len(names), len(slots))
        return list(range(len(slots)))
    if len(raw_slots) != len(slots):
        return "the manifest has %d slots, the plan %d" % (len(raw_slots), len(slots))
    mapping = align_slots(raw_slots, names)
    if mapping is None:
        return "the mesh has %d material slots that do not line up with the %d of the manifest" % (
            len(names), len(raw_slots))
    return mapping


def load_raw_slots(fbx_root):
    """model (lower case, "/") -> its material_slots in the A3 manifest next to the FBX files."""
    path = Path(fbx_root) / "models_manifest.json"
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get("models", [])
    return {row["model"].replace("\\", "/").lower(): row["material_slots"] for row in rows}


def assign_slots(mesh, slots, material_paths, problems, asset_path, raw_slots=None):
    """Put the material instance of every slot on the mesh, by index. Returns how many."""
    mapping = slot_mapping(mesh, slots, raw_slots)
    if isinstance(mapping, str):
        problems.append("%s: %s; nothing assigned" % (asset_path, mapping))
        return 0
    assigned = 0
    for index, key in enumerate(slots):
        if key is None or mapping[index] is None:
            continue  # no material in the game data: the default material stays
        path = material_paths.get(key)
        material = unreal.load_asset(path) if path else None
        if material is None:
            problems.append("%s slot %d: material %s is not imported" % (asset_path, index, path or key))
            continue
        mesh.set_material(mapping[index], material)
        assigned += 1
    return assigned


def import_meshes(meshes, fbx_root, material_paths, replace, raw_slots_by_model=None):
    """Import every FBX at its planned asset path and assign its slots. Returns
    (imported, skipped, assigned slots, problems)."""
    library = unreal.EditorAssetLibrary
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    todo, skipped, problems = [], 0, []
    for entry in meshes:
        source = Path(fbx_root) / entry["fbx"]
        if not source.is_file():
            problems.append("missing FBX %s" % entry["fbx"])
            continue
        if library.does_asset_exist(entry["asset_path"]) and not replace:
            skipped += 1
            continue
        todo.append((entry, source))
    imported = assigned = 0
    for start in range(0, len(todo), MESH_BATCH):
        batch = todo[start:start + MESH_BATCH]
        tasks = []
        for entry, source in batch:
            folder, name = split_asset_path(entry["asset_path"])
            task = unreal.AssetImportTask()
            task.set_editor_property("filename", str(source))
            task.set_editor_property("destination_path", folder)
            task.set_editor_property("destination_name", name)
            task.set_editor_property("automated", True)
            task.set_editor_property("save", False)
            task.set_editor_property("replace_existing", True)
            task.set_editor_property("options", mesh_import_options())
            tasks.append(task)
        tools.import_asset_tasks(tasks)
        for entry, _ in batch:
            mesh = unreal.load_asset(entry["asset_path"])
            if mesh is None:
                problems.append("import failed for %s" % entry["asset_path"])
                continue
            raw_slots = (raw_slots_by_model or {}).get(entry["model"].replace("\\", "/").lower())
            assigned += assign_slots(mesh, entry["slots"], material_paths, problems, entry["asset_path"], raw_slots)
            library.save_asset(entry["asset_path"])
            imported += 1
        log("meshes %d of %d" % (min(start + MESH_BATCH, len(todo)), len(todo)))
    return imported, skipped, assigned, problems


def check_meshes(meshes, material_paths, raw_slots_by_model=None):
    """Read a fixed-seed sample of meshes back: slot count, every slot's material, bounds."""
    rng = random.Random(20270102)
    problems = []
    for entry in rng.sample(meshes, min(CHECK_SAMPLES, len(meshes))):
        path = entry["asset_path"]
        mesh = unreal.load_asset(path)
        if mesh is None:
            problems.append("mesh %s is missing" % path)
            continue
        raw_slots = (raw_slots_by_model or {}).get(entry["model"].replace("\\", "/").lower())
        mapping = slot_mapping(mesh, entry["slots"], raw_slots)
        if isinstance(mapping, str):
            problems.append("%s: %s" % (path, mapping))
            continue
        for index, key in enumerate(entry["slots"]):
            if key is None or mapping[index] is None:
                continue
            want = material_paths.get(key)
            got = mesh.get_material(mapping[index])
            if got is None or got.get_path_name().split(".")[0] != want:
                problems.append("%s slot %d: material does not read back" % (path, index))
        extent = mesh.get_bounds().box_extent
        if not (extent.x > 0 or extent.y > 0 or extent.z > 0):
            problems.append("%s: empty bounding box" % path)
    return problems


def check_imports(textures, materials, master_root):
    """Read a fixed-seed sample back and compare it with the plan."""
    rng = random.Random(20270102)
    problems = []
    mel = unreal.MaterialEditingLibrary
    for entry in rng.sample(textures, min(CHECK_SAMPLES, len(textures))):
        texture = unreal.load_asset(entry["asset_path"])
        if texture is None:
            problems.append("texture %s is missing" % entry["asset_path"])
            continue
        if bool(texture.get_editor_property("srgb")) != bool(entry["srgb"]):
            problems.append("%s: wrong sRGB flag" % entry["asset_path"])
        want = getattr(unreal.TextureCompressionSettings, COMPRESSION[entry["compression"]])
        if texture.get_editor_property("compression_settings") != want:
            problems.append("%s: wrong compression" % entry["asset_path"])
    for plan_material in rng.sample(materials, min(CHECK_SAMPLES, len(materials))):
        path = plan_material["asset_path"]
        instance = unreal.load_asset(path)
        if instance is None:
            problems.append("instance %s is missing" % path)
            continue
        parent = instance.get_editor_property("parent")
        want_parent = "%s/%s" % (master_root, plan_material["master"])
        if parent is None or parent.get_path_name().split(".")[0] != want_parent:
            problems.append("%s: wrong parent (want %s)" % (path, want_parent))
        for role, (texture_name, const_name, use_name) in ROLE_PARAMETERS.items():
            value = plan_material.get(role) or {}
            if "texture" in value:
                got = mel.get_material_instance_texture_parameter_value(instance, texture_name)
                if got is None or got.get_path_name().split(".")[0] != value["texture"]:
                    problems.append("%s: %s does not read back" % (path, texture_name))
                if mel.get_material_instance_scalar_parameter_value(instance, use_name) != 1.0:
                    problems.append("%s: %s is not 1" % (path, use_name))
            elif "constant" in value:
                got = mel.get_material_instance_vector_parameter_value(instance, const_name)
                if any(abs(a - b) > 1e-5 for a, b in zip((got.r, got.g, got.b, got.a), value["constant"])):
                    problems.append("%s: %s does not read back" % (path, const_name))
                if mel.get_material_instance_scalar_parameter_value(instance, use_name) != 0.0:
                    problems.append("%s: %s is not 0" % (path, use_name))
        overrides = instance.get_editor_property("base_property_overrides")
        if overrides.get_editor_property("override_two_sided"):
            effective = bool(overrides.get_editor_property("two_sided"))
        else:
            effective = bool(parent.get_editor_property("two_sided")) if parent is not None else None
        if effective != bool(plan_material["two_sided"]):
            problems.append("%s: two sided is %s, the plan says %s" % (path, effective, bool(plan_material["two_sided"])))
    return problems


def dry_run_report(textures, materials, png_root, master_root, replace, meshes=(), fbx_root=None, material_paths=None):
    """Check the plan against the project and say what a real run would do. Writes nothing."""
    library = unreal.EditorAssetLibrary
    problems = []
    counts = {"new_textures": 0, "old_textures": 0, "new_instances": 0, "old_instances": 0}
    for entry in textures:
        if not (Path(png_root) / entry["png"]).is_file():
            problems.append("missing PNG %s" % entry["png"])
        elif library.does_asset_exist(entry["asset_path"]):
            counts["old_textures"] += 1
        else:
            counts["new_textures"] += 1
    for name, _, _ in MASTERS:
        if unreal.load_asset("%s/%s" % (master_root, name)) is None:
            problems.append("master %s/%s does not exist; run with --masters first" % (master_root, name))
    for plan_material in materials:
        counts["old_instances" if library.does_asset_exist(plan_material["asset_path"]) else "new_instances"] += 1
    new_meshes = old_meshes = 0
    for entry in meshes:
        if not (Path(fbx_root) / entry["fbx"]).is_file():
            problems.append("missing FBX %s" % entry["fbx"])
        elif library.does_asset_exist(entry["asset_path"]):
            old_meshes += 1
        else:
            new_meshes += 1
        for key in entry["slots"]:
            if key is not None and key not in (material_paths or {}):
                problems.append("%s: slot material %s is not in the plan" % (entry["asset_path"], key))
    what = "would be replaced in place" if replace else "would be skipped"
    if meshes:
        log("dry run: %d meshes to import, %d already there (%s)" % (new_meshes, old_meshes, what))
    log("dry run: %d textures to import, %d already there (%s)"
        % (counts["new_textures"], counts["old_textures"], what))
    log("dry run: %d material instances to create, %d already there (%s)"
        % (counts["new_instances"], counts["old_instances"], what))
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
    if options["plan"]:
        plan = load_plan(options["plan"])
        with_meshes = options["fbx_root"] is not None
        textures, materials, meshes = select_plan(plan, options["limit"], with_meshes)
        paths = material_paths_of(plan)
        log("plan: %d textures, %d materials, %d meshes (of %d, %d and %d)"
            % (len(textures), len(materials), len(meshes), len(plan["textures"]), len(plan["materials"]),
               len(plan["meshes"]) if with_meshes else 0))
        unnamed = [m["model"] for m in plan["meshes"] if not m.get("asset_path")] if with_meshes else []
        for model in unnamed:
            log("skipped %s: no asset path (invalid asset name)" % model)
        if options["dry_run"]:
            problems = dry_run_report(textures, materials, options["png_root"], options["master_root"],
                                      options["replace"], meshes, options["fbx_root"], paths)
            for problem in problems:
                log("PROBLEM " + problem)
            log("RESULT PASS" if not problems and passed else "RESULT FAIL")
            if problems or not passed:
                raise SystemExit("import_assets dry run found problems; see the log above")
            return
        imported, skipped, problems = import_textures(textures, options["png_root"], options["replace"])
        log("textures: %d imported, %d already there" % (imported, skipped))
        created, skipped_m, more = create_instances(materials, options["master_root"], options["replace"])
        log("material instances: %d created or updated, %d already there" % (created, skipped_m))
        problems += more + check_imports(textures, materials, options["master_root"])
        if with_meshes:
            raw_slots = load_raw_slots(options["fbx_root"])
            if not raw_slots:
                log("warning: no usable models_manifest.json in --fbx-root; slots are matched by count only")
            done, skipped_s, assigned, mesh_problems = import_meshes(meshes, options["fbx_root"], paths,
                                                                     options["replace"], raw_slots or None)
            log("meshes: %d imported, %d already there, %d slots assigned" % (done, skipped_s, assigned))
            problems += mesh_problems + check_meshes(meshes, paths, raw_slots or None)
        for problem in problems:
            log("PROBLEM " + problem)
        passed = passed and not problems
    log("RESULT PASS" if passed else "RESULT FAIL")
    if not passed:
        raise SystemExit("import_assets checks failed; see the log above")


if not globals().get("IMPORT_ASSETS_IMPORT_ONLY"):
    main(sys.argv[1:])
