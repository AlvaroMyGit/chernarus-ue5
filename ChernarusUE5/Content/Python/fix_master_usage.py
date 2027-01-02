"""Set the instanced-mesh usage flag on the master materials that already exist (slice B8 fix).

The placed objects are hierarchical instanced static meshes. A material without
``used_with_instanced_static_meshes`` is replaced by the engine's default checker material on them
("missing bUsedWithInstancedStaticMeshes=True! Default Material will be used in game"). The material
instances inherit the flag from their master, so setting it on the masters is enough. New imports get
it from ``import_assets.build_master``.

Run headless in the project (never while it is open in the editor):

    py Content/Python/fix_master_usage.py [master_root]      default /Game/Materials/Masters

The last log line is ``RESULT PASS`` or ``RESULT FAIL``.
"""

import sys

import unreal

DEFAULT_ROOT = "/Game/Materials/Masters"
NAMES = ("M_Chernarus_Opaque", "M_Chernarus_Cutout", "M_Chernarus_Blend")


def main(argv):
    root = argv[0] if argv else DEFAULT_ROOT
    mel = unreal.MaterialEditingLibrary
    for name in NAMES:
        path = "%s/%s" % (root, name)
        material = unreal.load_asset(path)
        if material is None:
            raise RuntimeError("cannot load %s" % path)
        material.set_editor_property("used_with_instanced_static_meshes", True)
        material.modify()
        mel.recompile_material(material)
        if not unreal.EditorAssetLibrary.save_loaded_asset(material):
            raise RuntimeError("could not save %s" % path)
        if not material.get_editor_property("used_with_instanced_static_meshes"):
            raise RuntimeError("%s did not keep the flag" % path)
        unreal.log("B8fix: %s set" % path)
    return True


try:
    ok = main(sys.argv[1:])
except Exception as error:
    unreal.log_error("B8fix: %r" % (error,))
    ok = False
unreal.log("B8fix: RESULT %s" % ("PASS" if ok else "FAIL"))
if not ok:
    raise SystemExit(1)
