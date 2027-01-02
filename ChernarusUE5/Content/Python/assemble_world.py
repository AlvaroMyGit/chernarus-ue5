"""Assemble the placements shards into the open level (slice B4).

Run inside the editor, for example headless:

    UnrealEditor-Cmd.exe Project.uproject -unattended -nullrhi -ExecCmds=
        "py Content/Python/assemble_world.py <shard_dir> [options],QUIT_EDITOR"

(`-ExecCmds` splits on commas: pass options separated by spaces, repeat a flag
instead of giving it a list, and keep paths free of commas.)

Input is the shard folder written by slice A1 (`tools/01_extract`, command
`placements --shard-dir`): `shards_index.json` plus `shard_RR_CC.json` files,
schema_version 2. For every shard this creates one `AChernarusShardActor`
(`Source/ChernarusUE5/World/`) that holds one hierarchical instanced static mesh
component per distinct model. The actor is named `Shard_RR_CC`, tagged, and
placed at the centre of the shard, so World Partition can stream it with its grid
cell. Nothing is spawned at BeginPlay and no per-object actor exists.

Mesh rule (shared with the model importer, slice A3 and later): the model
`dz\\structures\\residential\\sheds\\shed_m1.p3d` maps to the asset
`<mesh-root>/dz/structures/residential/sheds/shed_m1` (lower case, `/`, no
extension). A model without an asset is drawn with the placeholder mesh, so the
whole tile can be checked before any model is converted (milestone M1).

Options:

    --only RR_CC        only this shard (repeat the flag for more)
    --mesh-root PATH    default /Game/Meshes
    --placeholder PATH  default /Engine/BasicShapes/Cube.Cube
    --new-map           start from a new blank map (refuses if the editor has
                        unsaved changes)
    --replace           delete existing shard actors of the chosen shards first;
                        without it an existing Shard_RR_CC is an error
    --save-level PATH   save the level as this asset, for example /Game/Maps/Sandbox_1km
    --dry-run           read and check everything, spawn nothing

Every record is checked before it is placed (three finite vectors of the right
length, a proper rotation); a bad one is rejected and counted. After placing, up
to SAMPLES_PER_SHARD instances per shard (fixed seed) are read back from the
engine and compared with their record (position, the scaled local axes). Any
difference or rejected record ends the run with an error, and the level is saved
only when the run passed. The last log line is `RESULT PASS` or `RESULT FAIL`;
a dry run appends " (dry run)".
"""

import json
import math
import random
import sys
from pathlib import Path

try:
    import unreal
except ImportError:  # the pure helpers are also tested without the engine
    unreal = None

SUPPORTED_SCHEMA = 2
ACTOR_TAG = "ChernarusShard"
FOLDER = "Chernarus/Shards"
DEFAULT_MESH_ROOT = "/Game/Meshes"
DEFAULT_PLACEHOLDER = "/Engine/BasicShapes/Cube.Cube"
SAMPLES_PER_SHARD = 25
POSITION_TOLERANCE_CM = 0.5
AXIS_TOLERANCE = 1e-4
SCALE_TOLERANCE = 1e-4


def log(message):
    if unreal is not None:
        unreal.log("B4: " + message)
    else:
        print("B4: " + message)


# ---------------------------------------------------------------- pure helpers


def shard_label(row, col):
    return "Shard_%02d_%02d" % (row, col)


def canonical_model(model):
    """The model path in one spelling: lower case, `/`, no `.p3d`, no outer slashes."""
    name = model.replace("\\", "/").strip("/").lower()
    return name[: -len(".p3d")] if name.endswith(".p3d") else name


def asset_collisions(models, mesh_root=DEFAULT_MESH_ROOT):
    """{asset path: [canonical models]} for paths that two different models share."""
    by_path = {}
    for model in models:
        path = mesh_asset_path(model, mesh_root)
        if path is not None:
            by_path.setdefault(path, set()).add(canonical_model(model))
    return {path: sorted(names) for path, names in by_path.items() if len(names) > 1}


def mesh_asset_path(model, mesh_root=DEFAULT_MESH_ROOT):
    """Package path of the asset for a model path, or None if it has no valid name."""
    name = canonical_model(model).replace(" ", "_")  # Unreal asset names cannot hold spaces
    parts = name.split("/")
    for part in parts:
        if not part or not all((ch.isascii() and ch.isalnum()) or ch in "_-" for ch in part):
            return None
    return mesh_root.rstrip("/") + "/" + "/".join(parts)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit("cannot read %s: %s" % (Path(path).name, error))


def load_index(shard_dir):
    index = read_json(Path(shard_dir) / "shards_index.json")
    if index.get("schema_version") != SUPPORTED_SCHEMA:
        raise SystemExit("unsupported shards_index schema_version %r (need %d)" % (index.get("schema_version"), SUPPORTED_SCHEMA))
    entries = index["shards"]
    if len(entries) != index["shard_count"]:
        raise SystemExit("index lists %d shards but says shard_count %d" % (len(entries), index["shard_count"]))
    cells = [(entry["row"], entry["col"]) for entry in entries]
    if len(cells) != len(set(cells)):
        raise SystemExit("index lists the same shard (row, col) twice")
    if sum(entry["object_count"] for entry in entries) != index["objects_out"]:
        raise SystemExit("shard object counts do not add up to objects_out")
    return index


def select_entries(index, only):
    entries = index["shards"]
    if not only:
        return entries
    wanted = set(only)
    chosen = [entry for entry in entries if "%02d_%02d" % (entry["row"], entry["col"]) in wanted]
    missing = wanted - {"%02d_%02d" % (entry["row"], entry["col"]) for entry in chosen}
    if missing:
        raise SystemExit("no such shard: %s" % ", ".join(sorted(missing)))
    return chosen


def load_shard(shard_dir, entry):
    shard = read_json(Path(shard_dir) / entry["file"])
    if shard.get("schema_version") != SUPPORTED_SCHEMA:
        raise SystemExit("%s: unsupported schema_version %r" % (entry["file"], shard.get("schema_version")))
    if (shard["shard"]["row"], shard["shard"]["col"]) != (entry["row"], entry["col"]):
        raise SystemExit("%s: row/col differ from the index" % entry["file"])
    if len(shard["objects"]) != entry["object_count"]:
        raise SystemExit("%s: %d objects, index says %d" % (entry["file"], len(shard["objects"]), entry["object_count"]))
    return shard


def group_by_model(objects):
    """Objects grouped by model path, in first-seen order (stable instance order)."""
    groups = {}
    for obj in objects:
        groups.setdefault(obj["type"].lower(), []).append(obj)
    return groups


def axes_of(obj):
    """The three local axes: the ROWS of orientation_ue5 (docs/contracts/mesh_axes.md)."""
    m = obj["orientation_ue5"]
    return (m[0:3], m[3:6], m[6:9])


def is_proper_rotation(axes, tolerance=1e-3):
    """Unit length, perpendicular, right-handed (determinant +1). False for NaN or inf."""
    x, y, z = axes
    if not all(math.isfinite(c) for v in axes for c in v):
        return False
    norm = lambda v: math.sqrt(sum(c * c for c in v))  # noqa: E731
    dot = lambda a, b: sum(p * q for p, q in zip(a, b))  # noqa: E731
    if any(abs(norm(v) - 1.0) > tolerance for v in axes):
        return False
    if abs(dot(x, y)) > tolerance or abs(dot(x, z)) > tolerance or abs(dot(y, z)) > tolerance:
        return False
    cross = (y[1] * z[2] - y[2] * z[1], y[2] * z[0] - y[0] * z[2], y[0] * z[1] - y[1] * z[0])
    return abs(dot(x, cross) - 1.0) <= tolerance


def record_problem(obj):
    """Why a placement record cannot be placed, or None when it can."""
    for name, length in (("position", 3), ("orientation_ue5", 9), ("scale", 3)):
        value = obj.get(name)
        if not isinstance(value, (list, tuple)) or len(value) != length:
            return "%s must hold %d numbers" % (name, length)
        if not all(isinstance(c, (int, float)) and math.isfinite(c) for c in value):
            return "%s holds a value that is not a finite number" % name
    if not is_proper_rotation(axes_of(obj)):
        return "not a proper rotation"
    return None


def asset_groups(objects, mesh_root):
    """[(asset path or None, [model spellings], objects)], first-seen order.

    Spellings of one model that lead to the same asset (`\\` against `/`, with
    or without `.p3d`) are merged so one mesh is never added twice.
    """
    groups = {}
    for model, members in group_by_model(objects).items():
        path = mesh_asset_path(model, mesh_root)
        key = path if path is not None else "\0" + model
        entry = groups.setdefault(key, (path, [], []))
        entry[1].append(model)
        entry[2].extend(members)
    return list(groups.values())


def basis_problems(axes, scale, obj):
    """Compare the scaled local axes (axis * scale) with the record.

    Instances are stored as one matrix, so a mirror can come back as a negative
    scale on another axis with a flipped axis: the scaled axes are the same.
    `axes` and `scale` are what the engine reports.
    """
    problems = []
    for name, got_axis, got_scale, want_axis, want_scale in zip(
        "XYZ", axes, scale, axes_of(obj), obj["scale"]
    ):
        got = [c * got_scale for c in got_axis]
        want = [c * want_scale for c in want_axis]
        if not all(close(a, b, AXIS_TOLERANCE * max(1.0, abs(want_scale))) for a, b in zip(got, want)):
            problems.append("scaled axis %s (%.5f %.5f %.5f) != (%.5f %.5f %.5f)" % ((name,) + tuple(got) + tuple(want)))
    return problems


def shard_center(entry):
    bounds = entry["bounds_ue_cm"]
    return (
        (bounds["x_min"] + bounds["x_max"]) / 2.0,
        (bounds["y_min"] + bounds["y_max"]) / 2.0,
    )


def parse_args(argv):
    options = {
        "shard_dir": None,
        "only": [],
        "mesh_root": DEFAULT_MESH_ROOT,
        "placeholder": DEFAULT_PLACEHOLDER,
        "new_map": False,
        "replace": False,
        "save_level": None,
        "dry_run": False,
    }
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("--new-map", "--replace", "--dry-run"):
            options[arg[2:].replace("-", "_")] = True
        elif arg in ("--only", "--mesh-root", "--placeholder", "--save-level"):
            if not args:
                raise SystemExit("%s needs a value" % arg)
            value = args.pop(0)
            if arg == "--only":
                options["only"].append(value)
            else:
                options[arg[2:].replace("-", "_")] = value
        elif arg.startswith("--"):
            raise SystemExit("unknown option %s" % arg)
        elif options["shard_dir"] is None:
            options["shard_dir"] = arg
        else:
            raise SystemExit("unexpected argument %s" % arg)
    if options["shard_dir"] is None:
        raise SystemExit("usage: assemble_world.py <shard_dir> [--only RR_CC] [--mesh-root P] [--placeholder P] "
                         "[--new-map] [--replace] [--save-level P] [--dry-run]")
    for value in options["only"]:
        parts = value.split("_")
        if len(parts) != 2 or not all(len(p) == 2 and p.isascii() and p.isdigit() for p in parts):
            raise SystemExit("--only needs RR_CC, for example 05_13; got %r" % value)
    return options


# ----------------------------------------------------------------- engine part


def open_blank_map():
    utils = unreal.EditorLoadingAndSavingUtils
    unsaved = list(utils.get_dirty_map_packages()) + list(utils.get_dirty_content_packages())
    if unsaved:
        raise SystemExit("unsaved changes in the editor; save or discard them first: %s"
                         % ", ".join(p.get_name() for p in unsaved))
    utils.new_blank_map(False)


def existing_shard_actors():
    """{label: [actors]}; a level can hold more than one actor with a label."""
    found = {}
    for actor in unreal.EditorLevelLibrary.get_all_level_actors():
        if isinstance(actor, unreal.ChernarusShardActor):
            found.setdefault(actor.get_actor_label(), []).append(actor)
    return found


def load_mesh(path, cache):
    """The static mesh at an asset path, or None if there is none."""
    if path in cache:
        return cache[path]
    mesh = None
    if path and unreal.EditorAssetLibrary.does_asset_exist(path):
        mesh = unreal.EditorAssetLibrary.load_asset(path)
        if not isinstance(mesh, unreal.StaticMesh):
            mesh = None
    cache[path] = mesh
    return mesh


def make_placement(obj):
    x, y, z = axes_of(obj)
    placement = unreal.ChernarusPlacement()
    placement.position_cm = unreal.Vector(*obj["position"])
    placement.axis_x = unreal.Vector(*x)
    placement.axis_y = unreal.Vector(*y)
    placement.axis_z = unreal.Vector(*z)
    placement.scale = unreal.Vector(*obj["scale"])
    return placement


def close(a, b, tolerance):
    return abs(a - b) <= tolerance


def check_instance(actor, mesh, index, obj):
    """Compare instance `index` of `mesh` with the record; returns a list of problems."""
    if not 0 <= index < actor.get_instance_count_for_mesh(mesh):
        return ["instance %d does not exist" % index]
    transform = actor.get_instance_world_transform(mesh, index)
    problems = []
    location = transform.translation
    for name, got, want in zip("xyz", (location.x, location.y, location.z), obj["position"]):
        if not close(got, want, POSITION_TOLERANCE_CM):
            problems.append("position %s %.3f != %.3f" % (name, got, want))
    axes = []
    for unit in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        direction = transform.transform_direction(unreal.Vector(*unit))
        axes.append((direction.x, direction.y, direction.z))
    scale = transform.scale3d
    problems.extend(basis_problems(axes, (scale.x, scale.y, scale.z), obj))
    return problems


def assemble_shard(entry, shard, options, placeholder, cache, stats, rng):
    label = shard_label(entry["row"], entry["col"])
    cx, cy = shard_center(entry)
    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(unreal.ChernarusShardActor, unreal.Vector(cx, cy, 0.0))
    if actor is None:
        raise SystemExit("could not spawn %s" % label)
    actor.set_actor_label(label)
    actor.set_folder_path(FOLDER)
    actor.tags = [ACTOR_TAG]
    actor.set_shard(entry["row"], entry["col"])

    failures = []
    placed = 0
    checked = []  # (mesh, instance index, record) candidates
    placeholder_items = []  # (model spelling, good records), added in one call below

    def add(mesh, label_for_log, good):
        nonlocal placed
        first = actor.get_instance_count_for_mesh(mesh)
        added = actor.add_placements(mesh, [make_placement(o) for o in good])
        placed += added
        if added != len(good):
            failures.append("%s: %s: %d of %d placements added" % (label, label_for_log, added, len(good)))
            return
        checked.extend((mesh, first + i, o) for i, o in enumerate(good))

    for path, models, objects in asset_groups(shard["objects"], options["mesh_root"]):
        problems = [(o, record_problem(o)) for o in objects]
        good = [o for o, why in problems if why is None]
        for o, why in problems:
            if why is not None:
                stats["rejected"] += 1
                failures.append("%s: %s: %s" % (label, o.get("id"), why))
        if not good:
            continue
        mesh = load_mesh(path, cache)
        if mesh is None:
            stats["placeholder_objects"] += len(good)
            stats["placeholder_models"].update(models)
            placeholder_items.append((models[0], good))
            continue
        stats["real_objects"] += len(good)
        stats["real_models"].update(models)
        add(mesh, models[0], good)
    if placeholder_items:
        # One call: every call would rebuild the component's cluster tree.
        add(placeholder, "%d models on the placeholder" % len(placeholder_items),
            [o for _, good in placeholder_items for o in good])

    if actor.instance_count != placed:
        failures.append("%s: actor reports %d instances, %d were added" % (label, actor.instance_count, placed))
    for mesh, index, obj in rng.sample(checked, min(SAMPLES_PER_SHARD, len(checked))):
        problems = check_instance(actor, mesh, index, obj)
        stats["samples"] += 1
        if problems:
            failures.append("%s %s: %s" % (label, obj["id"], "; ".join(problems)))
    log("%s: %d objects, %d meshes, %d instances" % (label, len(shard["objects"]), actor.get_mesh_count(), actor.instance_count))
    return failures, placed


def main(argv):
    options = parse_args(argv)
    shard_dir = Path(options["shard_dir"])
    index = load_index(shard_dir)
    entries = select_entries(index, options["only"])
    shards = [(entry, load_shard(shard_dir, entry)) for entry in entries]
    total = sum(len(s["objects"]) for _, s in shards)
    models = {o["type"].lower() for _, s in shards for o in s["objects"]}
    collisions = asset_collisions(models, options["mesh_root"])
    if collisions:
        raise SystemExit("models share an asset path: %s" % "; ".join(
            "%s <- %s" % (path, ", ".join(names)) for path, names in sorted(collisions.items())[:5]))
    log("%d shards, %d objects, %d distinct models%s"
        % (len(shards), total, len(models), " (dry run)" if options["dry_run"] else ""))

    if unreal is None:
        raise SystemExit("this script needs the Unreal editor")
    if options["new_map"] and not options["dry_run"]:
        open_blank_map()

    placeholder = unreal.EditorAssetLibrary.load_asset(options["placeholder"])
    if not isinstance(placeholder, unreal.StaticMesh):
        raise SystemExit("placeholder mesh %s not found" % options["placeholder"])

    cache = {}
    stats = {"rejected": 0, "samples": 0, "real_objects": 0, "placeholder_objects": 0,
             "real_models": set(), "placeholder_models": set()}
    if options["dry_run"]:
        real = sum(1 for m in models if load_mesh(mesh_asset_path(m, options["mesh_root"]), cache) is not None)
        bad = sum(1 for _, s in shards for o in s["objects"] if record_problem(o) is not None)
        log("dry run: %d models have an asset, %d use the placeholder, %d records cannot be placed"
            % (real, len(models) - real, bad))
        log("RESULT %s (dry run)" % ("PASS" if bad == 0 else "FAIL"))
        if bad:
            raise SystemExit("%d records cannot be placed" % bad)
        return

    existing = existing_shard_actors()
    for entry, _ in shards:
        label = shard_label(entry["row"], entry["col"])
        if label in existing:
            if not options["replace"]:
                raise SystemExit("%s already exists in the level; use --replace" % label)
            for old in existing[label]:
                old.destroy_actor()
            log("replaced %s (%d actors)" % (label, len(existing[label])))

    rng = random.Random(0)
    failures = []
    placed = 0
    for entry, shard in shards:
        shard_failures, count = assemble_shard(entry, shard, options, placeholder, cache, stats, rng)
        failures.extend(shard_failures)
        placed += count

    if placed + stats["rejected"] != total:
        failures.append("placed %d + rejected %d != %d objects" % (placed, stats["rejected"], total))
    log("placed %d of %d objects: %d with real meshes (%d models), %d with the placeholder (%d models), "
        "%d rejected, %d instances compared with their records"
        % (placed, total, stats["real_objects"], len(stats["real_models"]), stats["placeholder_objects"],
           len(stats["placeholder_models"]), stats["rejected"], stats["samples"]))

    if options["save_level"] and failures:
        log("not saving %s: the run has failures" % options["save_level"])
    elif options["save_level"]:
        world = unreal.EditorLevelLibrary.get_editor_world()
        if not unreal.EditorLoadingAndSavingUtils.save_map(world, options["save_level"]):
            failures.append("could not save the level as %s" % options["save_level"])
        else:
            log("saved level %s" % options["save_level"])

    for failure in failures[:20]:
        log("FAIL " + failure)
    log("RESULT %s" % ("PASS" if not failures else "FAIL"))
    if failures:
        raise SystemExit("world assembly failed: %d problems; see the log above" % len(failures))


if not globals().get("ASSEMBLE_WORLD_IMPORT_ONLY"):
    main(sys.argv[1:])
