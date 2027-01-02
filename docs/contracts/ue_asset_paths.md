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
- Every folder and the file name may only hold letters, digits, `_` and `-`. A model
  with any other character has no valid asset path and gets the placeholder. The
  A3 converter reports such models; nothing renames them silently.
- `--mesh-root` changes the `/Game/Meshes` prefix.

The import step after A3 has to create assets at exactly these paths. The FBX
layout A3 writes, `fbx/<lower-case path>.fbx`, maps onto them one to one.

## What the script does

`assemble_world.py` makes one `AChernarusShardActor` per shard, named `Shard_RR_CC`,
at the shard centre, tagged `ChernarusShard`, in the outliner folder
`Chernarus/Shards`. The actor owns one hierarchical instanced static mesh component
per mesh, so a shard is a few dozen components and no per-object actors
(AGENTS.md, performance budget).

- A model with no asset at its path uses the placeholder (`--placeholder`, the engine
  cube by default). The object count stays complete and the log counts the models
  that are missing.
- A record whose rotation is not proper (unit length, perpendicular, determinant +1,
  finite) is rejected and counted. It is never placed mirrored.
- The rotation is built from the record's **rows** as the local X, Y and Z axes
  (`mesh_axes.md`).
- 25 instances per shard (fixed seed) are read back from the component and compared
  with their record: position within 0.5 cm, axes and scale within 1e-4. The run
  ends with `RESULT PASS` or `RESULT FAIL`.
- `--dry-run` reads, counts and validates, and changes nothing in the level.
- `--replace` destroys an existing shard actor first. Without it an existing actor
  is an error, so a second run cannot double every object.

## Measured on the Cherno tile (9 shards, headless editor run)

| Check | Result |
|---|---|
| Objects placed | 23,126 of 23,126, 0 rejected |
| Instances compared with their records | 214 of 214 match |
| Instance count per shard | equals the shard's `object_count`, all 9 |
| Models with a real mesh in that run | 2 (`shed_m1`, `city_firestation`; 33 objects) |
| Models on the placeholder | 701 (23,093 objects) |

## Ground height

Each object's lowest mesh point was compared with the Landscape height under it.
With meshes taken from the Object Builder add-on as they are, 67% of objects were
within 2 m of the ground, roads 99%, trees 13%. The cause is the model origin, not
the placement or this script: see "Model origin: the bounding centre" in
`mesh_axes.md`. A converter must subtract the bounding centre.

## Not covered

- Materials and textures (slice A4).
- Full-map assembly. It needs a World Partition level with streaming per shard.
  This slice proves the per-shard building block on the sandbox tile only.
- Collision and gameplay behaviour of the instances: nothing here sets or tests it.
