"""Spike-only p3d to FBX conversion used by Content/Python/verify_landmark.py.

Not the production converter (that is slice A3). Run headless with the DayZ
Object Builder add-on enabled (BLENDER_USER_SCRIPTS pointing at its
blender_scripts folder):

    blender --background --factory-startup --python convert_p3d_spike.py -- \
        <model.p3d> <out.fbx> <out_verts.json>

Writes the FBX with the mesh-axis rotation baked in (docs/contracts/mesh_axes.md)
and a JSON list of the raw DayZ model-space vertices [x, y, z] (x east, y up,
z north) of the same objects, for the independent expected-bounds computation.
Proxy objects (names starting "proxy") are excluded: they are placeholders for
other models, not geometry.
"""
﻿import os, sys, json, math, bpy, mathutils
P3D, OUT_FBX, OUT_VERTS = sys.argv[sys.argv.index("--") + 1:]
bpy.ops.object.select_all(action="SELECT"); bpy.ops.object.delete()
bpy.ops.preferences.addon_enable(module="DZObjectBuilder")
bpy.ops.dzob.import_p3d(filepath=P3D, first_lod_only=True)
meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("proxy")]  # proxies are placeholders, not geometry
# Raw DayZ model-space vertices before any bake: the add-on stores b=(px,pz,py), so p=(b.x,b.z,b.y)
verts = []
for o in meshes:
    for v in o.data.vertices:
        verts.append([v.co.x, v.co.z, v.co.y])
json.dump(verts, open(OUT_VERTS, "w"))
rot = mathutils.Matrix.Rotation(-math.pi / 2, 4, "Z")
for o in meshes:
    o.data.transform(rot); o.data.update()
bpy.ops.object.select_all(action="DESELECT")
for o in meshes: o.select_set(True)
bpy.ops.export_scene.fbx(filepath=OUT_FBX, use_selection=True, global_scale=1.0)
print("PROBE meshes=%d verts=%d fbx=%d" % (len(meshes), len(verts), os.path.getsize(OUT_FBX)))
