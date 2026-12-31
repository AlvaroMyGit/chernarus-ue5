# Contract: mesh axes (p3d to FBX to UE5)

Status: measured on one asset (`shed_m1.p3d`), not yet confirmed with a placed
instance in the editor (that is slice B2). Owner: Claude.

## Rule

Imported static meshes must satisfy, for every vertex,

    v_ue (cm) = 100 * M * v_dayz (m),    M = [[0,0,1],[1,0,0],[0,1,0]]

that is `UE X = DayZ Z (north)`, `UE Y = DayZ X (east)`, `UE Z = DayZ Y (up)`.
This is the same `M` used for positions and for the orientation remap
`R_ue = M R M^T` in `tools/01_extract/transform.py`. Placements (position,
orientation, and per-axis scale via `config.scale_dayz_to_ue5`) are only
correct for meshes that satisfy this rule.

## How the chain actually behaves (measured)

| Stage | Mapping | Evidence |
|---|---|---|
| P3D to Blender (DayZ Object Builder add-on) | `b = (px, pz, py)`, a Y/Z swap | add-on source; shed Z range -0.82..3.55 m is a foundation and roof, X and Y are the footprint |
| Blender to UE with default FBX export and default UE import | `ue = (bx, -by, bz)` | shed bounds in UE X[-211..172] Y[-135..175] Z[-82..355] cm |
| FBX axis options (`axis_forward` Y, -Y, X, -X with up Z) | **no effect** in the UE 5.4 importer | all four variants imported with identical bounds |

Composed, the default chain gives `ue = (px, -pz, py)`, a 90 degree yaw away
from the rule. The FBX axis options cannot fix it.

## Fix: bake the rotation into the mesh in Blender

After import and before export, rotate the mesh data by -90 degrees about
Blender Z, `b' = (by, -bx, bz)`, then export FBX with default axis settings and
`global_scale = 1.0`. UE then receives `ue = (by, bx, bz)`, which is the rule.
The rotation is proper (determinant +1), so triangle winding and normals are
unchanged.

```python
rot = mathutils.Matrix.Rotation(-math.pi / 2, 4, "Z")
for obj in meshes:
    obj.data.transform(rot)   # bake into vertex data; object transform stays identity
```

Units: 1 Blender unit is 1 m; export with `global_scale = 1.0`. UE reports 100
cm per metre with no extra scale.

## Verification result (shed_m1, LOD 1)

| Axis | Expected from rule (cm) | Measured in UE (cm) |
|---|---|---|
| X | -175 .. 135 | -175 .. 135 |
| Y | -211 .. 172 | -211 .. 172 |
| Z | -82 .. 355 | -82 .. 355 |

The ranges are asymmetric, so a mirror on any axis would have shown up.

## Not yet verified

- A placed instance at a real Cherno landmark, with an asymmetric building,
  compared with the WRP orientation (slice B2).
- Mirrored (negative-determinant) placements with negative scale (slice A1
  produces them; none exist in the Cherno tile).
- Non-first LODs, collision and geometry LODs, proxies, `model.cfg` bones.
- Materials and textures in UE (PNG and rvmat conversion verified separately).
