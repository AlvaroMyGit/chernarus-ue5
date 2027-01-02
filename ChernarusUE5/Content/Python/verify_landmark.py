"""Place one real building and prove the whole placement chain in the editor.

Slice B2 check. Two independent computations are compared:

* Placed: the FBX produced by the p3d route (docs/spikes/p3d-route.md) is
  imported, and an actor is spawned from the *shard* record the world assembly
  will use (position, ``orientation_ue5``, scale). The tight world-space bounds
  of its actual mesh vertices are measured in the engine.
* Expected: the same object's *raw DayZ* record (position, ``orientation_dayz``,
  scale) is applied to the model's raw DayZ-space vertices, then mapped to UE
  with the axis rule only (X_ue = Z_dayz, Y_ue = X_dayz, Z_ue = Y_dayz, x 100).

Orientation convention (measured, see docs/contracts/mesh_axes.md): the 3x3
matrix is row-major and its ROWS are the world images of the local X, Y, Z
axes. The UE rotation is therefore built from axes X=row0, Y=row1, Z=row2.

Run headless through a one-line wrapper that sets sys.argv (``-ExecCmds`` splits
on commas and cannot carry paths with spaces):

    args: fbx verts_json shard_json raw_json object_id landscape_dir
"""

import json
import sys
from pathlib import Path

import unreal

TOLERANCE_CM = 1.0
ASSET_DIR = "/Game/B2"


def log(message):
    unreal.log("B2V: " + message)


def load_object(path, object_id):
    for entry in json.loads(Path(path).read_text(encoding="utf-8"))["objects"]:
        if entry["id"] == object_id:
            return entry
    raise SystemExit("object %s not found in %s" % (object_id, path))


def expected_bounds(verts, raw):
    """Tight world AABB (UE cm) of raw DayZ model vertices under the raw DayZ record."""
    px, py, pz = raw["position"]
    rows = [raw["orientation_dayz"][0:3], raw["orientation_dayz"][3:6], raw["orientation_dayz"][6:9]]
    scale = raw["scale"]
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    for vx, vy, vz in verts:
        local = (vx * scale[0], vy * scale[1], vz * scale[2])
        wx = px + sum(local[i] * rows[i][0] for i in range(3))
        wy = py + sum(local[i] * rows[i][1] for i in range(3))
        wz = pz + sum(local[i] * rows[i][2] for i in range(3))
        ue = (wz * 100.0, wx * 100.0, wy * 100.0)  # the axis rule only
        for axis in range(3):
            low[axis] = min(low[axis], ue[axis])
            high[axis] = max(high[axis], ue[axis])
    return low, high


def open_blank_map():
    """Start from an empty level, but never throw away unsaved work."""
    utils = unreal.EditorLoadingAndSavingUtils
    unsaved = list(utils.get_dirty_map_packages()) + list(utils.get_dirty_content_packages())
    if unsaved:
        raise SystemExit("unsaved changes in the editor; save or discard them first: %s"
                         % ", ".join(package.get_name() for package in unsaved))
    utils.new_blank_map(False)


def import_mesh(fbx):
    task = unreal.AssetImportTask()
    task.filename = str(fbx)
    task.destination_path = ASSET_DIR
    task.automated = True
    task.save = False
    task.replace_existing = True
    options = unreal.FbxImportUI()
    options.import_mesh = True
    options.import_materials = False
    options.import_textures = False
    options.import_as_skeletal = False
    options.static_mesh_import_data.combine_meshes = True
    task.options = options
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    paths = list(task.imported_object_paths)
    return unreal.load_asset(paths[0]) if paths else None


def placed_bounds(mesh, actor):
    """Tight world AABB of the mesh's real vertices through the actor transform."""
    transform = actor.get_actor_transform()
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    count = 0
    section = 0
    while True:
        try:
            vertices = unreal.ProceduralMeshLibrary.get_section_from_static_mesh(mesh, 0, section)[0]
        except Exception:
            break
        if not len(vertices):
            break
        for vertex in vertices:
            world = transform.transform_location(vertex)
            for axis, value in enumerate((world.x, world.y, world.z)):
                low[axis] = min(low[axis], value)
                high[axis] = max(high[axis], value)
            count += 1
        section += 1
    return low, high, count, section


def main(argv):
    fbx, verts_json, shard_json, raw_json, object_id, landscape_dir = argv
    open_blank_map()

    landscape_dir = Path(landscape_dir)
    manifest = json.loads((landscape_dir / "landscape_manifest.json").read_text(encoding="utf-8"))
    landscape = unreal.ChernarusLandscapeLibrary.import_landscape_from_r16(
        str(landscape_dir / manifest["heightmap_r16"]), manifest["size"],
        unreal.Vector(*manifest["location_ue_cm"]), unreal.Vector(*manifest["scale_ue"]), "Chernarus_Landscape")
    if landscape is None:
        raise SystemExit("Landscape import failed; see the log above")

    shard = load_object(shard_json, object_id)
    raw = load_object(raw_json, object_id)
    verts = json.loads(Path(verts_json).read_text(encoding="utf-8"))
    log("object %s %s, %d model vertices" % (object_id, shard["type"].split("\\")[-1], len(verts)))

    mesh = import_mesh(fbx)
    if mesh is None:
        raise SystemExit("FBX import failed")

    m = shard["orientation_ue5"]
    forward = unreal.Vector(m[0], m[1], m[2])   # row 0: world image of local X
    right = unreal.Vector(m[3], m[4], m[5])     # row 1: world image of local Y
    up = unreal.Vector(m[6], m[7], m[8])        # row 2: world image of local Z
    rotation = unreal.MathLibrary.make_rotation_from_axes(forward, right, up)
    location = unreal.Vector(*shard["position"])
    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(unreal.StaticMeshActor, location, rotation)
    actor.static_mesh_component.set_static_mesh(mesh)
    # The shard scale is already in UE local axis order (config.scale_dayz_to_ue5), so apply it as is.
    sx, sy, sz = shard["scale"]
    actor.set_actor_scale3d(unreal.Vector(sx, sy, sz))
    log("rotation yaw %.2f pitch %.2f roll %.2f" % (rotation.yaw, rotation.pitch, rotation.roll))

    low_p, high_p, count, sections = placed_bounds(mesh, actor)
    low_e, high_e = expected_bounds(verts, raw)
    log("measured %d engine vertices in %d sections" % (count, sections))
    if not count:
        raise SystemExit("no vertices could be read from the imported mesh")

    names = ("X(north)", "Y(east)", "Z(up)")
    worst = 0.0
    for axis in range(3):
        d_low = low_p[axis] - low_e[axis]
        d_high = high_p[axis] - high_e[axis]
        worst = max(worst, abs(d_low), abs(d_high))
        log("%-8s placed [%9.1f .. %9.1f]  expected [%9.1f .. %9.1f]  delta [%+.2f, %+.2f] cm"
            % (names[axis], low_p[axis], high_p[axis], low_e[axis], high_e[axis], d_low, d_high))

    # Ground contact: lowest mesh point versus the Landscape under the footprint.
    heights = []
    for fx in (low_p[0], high_p[0]):
        for fy in (low_p[1], high_p[1]):
            h = unreal.ChernarusLandscapeLibrary.get_landscape_height_at_xy(landscape, unreal.Vector2D(fx, fy))
            heights.append(h)
    ground = [h for h in heights if h is not None]
    if ground:
        log("footprint corner ground heights %s cm; mesh bottom %.1f cm; origin z %.1f cm"
            % (["%.0f" % h for h in ground], low_p[2], location.z))
    else:
        log("no ground height under the footprint")

    passed = worst <= TOLERANCE_CM
    log("RESULT %s (worst bound delta %.3f cm, tolerance %.1f cm)" % ("PASS" if passed else "FAIL", worst, TOLERANCE_CM))
    if not passed:
        raise SystemExit("landmark verification failed; see the log above")


main(sys.argv[1:])
