# UE asset paths and world assembly

Status: decided, slice B4. Code: `ChernarusUE5/Content/Python/assemble_world.py` and
`Source/ChernarusUE5/World/ChernarusShardActor.{h,cpp}`. Tests:
`tools/tests/test_assemble_world.py`.

## Where a model's mesh lives

A placement record names its model as a DayZ path, for example
`dz\structures\residential\sheds\shed_m1.p3d`. Its Unreal static mesh must be at

    /Game/Meshes/<model path, lower case, "/" instead of "\", without ".p3d">
    /Game/Meshes/dz/structures/residential/sheds/shed_m1

Rules, all in `mesh_asset_path()`:

- Lower case everywhere. DayZ paths are case-insensitive.
- A space becomes `_` (Unreal asset names cannot hold one): `asf1_1 1000.p3d` is
  `asf1_1_1000`. 37 road pieces on the Cherno tile have a space. If two different
  models end on the same asset path, the run stops before placing anything.
- After that, every folder and the file name may only hold ASCII letters, digits,
  `_` and `-`. A model with any other character has no valid asset path and gets
  the placeholder (none on the Cherno tile).
- `--mesh-root` changes the `/Game/Meshes` prefix.

The import step after A3 has to create assets at exactly these paths. The FBX
layout A3 writes, `fbx/<lower-case path>.fbx`, maps onto them one to one.

## What the script does

`assemble_world.py` makes one `AChernarusShardActor` per shard, named `Shard_RR_CC`,
at the shard centre, tagged `ChernarusShard`, in the outliner folder
`Chernarus/Shards`. The actor owns one hierarchical instanced static mesh component
per distinct mesh used in the shard (plus one for the placeholder), so a shard is
tens to hundreds of components and never a per-object actor (AGENTS.md,
performance budget). A dense shard with every model converted holds the most.

- A model with no asset at its path uses the placeholder (`--placeholder`, the engine
  cube by default). The object count stays complete and the log counts the models
  that are missing.
- A record is rejected and counted, never placed, when its position, rotation or
  scale does not hold 3, 9 and 3 finite numbers, or when the rotation is not proper
  (unit length, perpendicular, determinant +1). Spellings of one model that lead to
  the same asset (`\` or `/`, with or without `.p3d`) are merged into one group.
- All placeholder objects of a shard are added in one call, because every call
  rebuilds the component's cluster tree.
- The rotation is built from the record's **rows** as the local X, Y and Z axes
  (`mesh_axes.md`).
- 25 instances per shard (fixed seed) are read back from the component and compared
  with their record: position within 0.5 cm, and the scaled local axes (axis times
  scale) within 1e-4. The scaled axes are compared because one instance matrix
  returns a mirror as a negative scale on another axis with a flipped axis. The run
  ends with `RESULT PASS` or `RESULT FAIL`, and `--save-level` saves only on PASS.
  25 of thousands of instances is a sample, not a proof of every record.
- `--dry-run` reads, counts and validates, and changes nothing in the level.
- `--replace` destroys every existing actor with that shard's label first. Without it an existing actor
  is an error, so a second run cannot double every object.

## Measured on the Cherno tile (9 shards, headless editor run)

All 700 meshes that slice A3 converted were imported at the paths above, then the
nine shards were assembled.

| Check | Result |
|---|---|
| Objects placed | 23,126 of 23,126, 0 rejected |
| Instances compared with their records | 214 of 214 match (25 per shard, sampled) |
| Instance count per shard | equals the shard's `object_count`, all 9 |
| Objects with a real mesh | 23,123, from 700 models |
| Objects on the placeholder | 3, the three tents whose first LOD has no geometry |
| Meshes per shard | 3 to 352 (the busiest shard has 6,208 objects) |

## Ground height

Each object's lowest mesh point was compared with the Landscape height under it,
using the converted meshes' bounds. With the bounding centre subtracted (see
"Model origin: the bounding centre" in `mesh_axes.md`), 88% of objects are within
2 m of the ground and 97% within 5 m. Without the subtraction it was 67%, and
trees only 13%. Trees now: 79% within 2 m, 99.9% within 5 m. The clear outliers
are legitimate: 329 power-line wires (`power_wire_50*`) hang at pole-top height,
about 6.7 m up. Objects at the edge of the Landscape crop were not excluded, so
the figures include some noise from there.

## Not covered

- Materials and textures (slice A4).
- Full-map assembly. It needs a World Partition level with streaming per shard.
  This slice proves the per-shard building block on the sandbox tile only.
- Collision and gameplay behaviour of the instances: nothing here sets or tests it.
