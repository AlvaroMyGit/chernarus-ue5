# Contract: mesh axes (p3d to FBX to UE5)

Status: measured on `shed_m1.p3d`, and confirmed with a placed instance of
`city_firestation.p3d` at the Cherno firehouse in the editor (slice B2, below).
Owner: Claude.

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

## Orientation matrix convention (consumers must follow this)

`orientation_dayz` and `orientation_ue5` are flat, row-major 3x3 matrices whose
**rows are the world images of the object's local X, Y and Z axes** (the WRP
stores three axis rows, see `wrp_dump.normalize_transform`). The remap
`R_ue = M R M^T` keeps that layout. The UE rotation is therefore

    X axis = row 0,  Y axis = row 1,  Z axis = row 2
    rotation = MakeRotationFromAxes(X=row0, Y=row1, Z=row2)

Treating the columns as the axes mirrors every yaw (a building turned +51
degrees would be turned -51). Positions alone cannot catch this.

Evidence from the 23,126 Cherno-tile placements: among 5,126 same-type object
pairs 1.5 to 7 m apart with parallel orientation (wall and fence segments),
the offset between the two runs along the object's own axis in 89.9 percent of
pairs when rows are the axes, 15.9 percent when columns are (chance is 4.4
percent). The firestation check below does not prove this convention, because it
uses rows on both sides; it confirms that the UE side follows it.

## Proxies

The add-on imports DayZ proxies (`proxy: box_c ...`) as child mesh objects with
their own transforms. `city_firestation.p3d` has 193 of them (579 vertices)
next to one real geometry object, `Resolution 0` (33,277 vertices, identity
transform). Proxies are placeholders for other models (hoses, interiors), not
geometry, and they move the bounds if exported (+185 cm on one axis here).
Conversion must skip objects whose name starts with `proxy` and record them
separately if they are wanted later (slice A3 policy).

## Verification result (shed_m1, LOD 1)

| Axis | Expected from rule (cm) | Measured in UE (cm) |
|---|---|---|
| X | -175 .. 135 | -175 .. 135 |
| Y | -211 .. 172 | -211 .. 172 |
| Z | -82 .. 355 | -82 .. 355 |

The ranges are asymmetric, so a mirror on any axis would have shown up.

## Verification result: placed firestation (slice B2)

`city_firestation` (`obj_83900846`, shard `05_13`) is 2.1 m from the manifest's
firehouse landmark. The shard record (position, `orientation_ue5`, scale) was
spawned in UE 5.4 and the tight world bounds of its 33,536 engine vertices were
compared with bounds computed independently from the raw DayZ record and raw
model vertices using only the axis rule (`Content/Python/verify_landmark.py`,
`docs/spikes/b2/convert_p3d_spike.py`). Yaw is -51.15 degrees.

| Axis | Placed in UE (cm) | Expected from raw DayZ (cm) | Delta |
|---|---|---|---|
| X (north) | 269959.4 .. 273847.6 | 269959.4 .. 273847.6 | 0.00 |
| Y (east) | 623712.9 .. 627703.1 | 623712.9 .. 627703.1 | 0.00 |
| Z (up) | 655.2 .. 2970.7 | 655.2 .. 2970.7 | 0.00 |

The mesh bottom is 207 cm below the object origin (z 862), a foundation. The
convention itself (rows are axes) rests on the wall statistic above; this check
confirms the UE-side implementation, the mesh rule and the position agree with it.

## Not yet verified

- Visual check in a rendered viewport (all checks so far are numeric and headless).
- Mirrored placements with negative scale. The tools support them, but none of
  the 2,971,218 objects on the full map is mirrored (slice A1).
- Non-first LODs, collision and geometry LODs, proxies, `model.cfg` bones.
- Materials and textures in UE (PNG and rvmat conversion verified separately).
