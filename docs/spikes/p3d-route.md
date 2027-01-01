# B3: converting models, textures and materials

Done, merged in PR 11. **The route works from start to finish for one model.**
The batch version is slice A3.

Measured on 2026-12-31, on the Windows machine, with
`dz\structures\residential\sheds\shed_m1.p3d` from
`structures_residential.pbo`. Everything ran without a window. Outputs stay in
the ignored `staging/spike_p3d/`.

## The route

| Step | Tool | Result |
|---|---|---|
| Unpack the `.pbo` | `DayZ Tools\Bin\PboUtils\BankRev.exe -f <dest> <pbo>` | 861 MB gave 2,214 files (301 `.p3d`, 1,355 `.paa`, 555 `.rvmat`) in about a minute |
| `.p3d` to mesh | Blender 5.3.1 with the DayZ Object Builder add-on v5.1.2 | 509 vertices, 290 faces, 2 UV layers, 2 materials |
| Turn the mesh | bake -90 degrees about Blender Z, see [`mesh_axes.md`](../contracts/mesh_axes.md) | needed, the FBX axis options have no effect |
| FBX into UE 5.4 | `AssetImportTask` | 2 sections, 333 triangles, bounds match the axis rule exactly |
| `.paa` to PNG | `DayZ Tools\Bin\ImageToPAA\ImageToPAA.exe <src.paa> <dst.png>` | 1024x1024 RGBA |
| `.rvmat` to text | `DayZ Tools\Bin\CfgConvert\CfgConvert.exe -txt -dst <dst> <src>` | the source is rapified (`raP`, a binary form); the result is plain text with `Stage1..N` texture paths |

## About the files

- All 301 models in that archive are `ODOL` version 56, the compiled form. The
  first 4 bytes say `ODOL`, the next 4 hold the version (little-endian).
  Blender cannot read it by itself, and neither can Object Builder 2.3.0 from
  DayZ Tools, which shows only a bounding box. The Blender add-on can.
- Materials use the `Super` shader with texture stages: `_nohq` normal, `_mc`
  macro, `_as` ambient shadow, and a procedural `SMDI`. The base colour (`_co`)
  is bound to the model's faces, not to the `.rvmat`.
- Texture references are relative `dz\...` paths, so they can be looked up in
  the unpacked folder without a P: drive.

## The Blender add-on

[SXDIST/DayZObjectBuilder](https://github.com/SXDIST/DayZObjectBuilder) v5.1.2,
GPL-3.0, needs Blender 4.4 or newer and reads versions 53 to 56. File `DZObjectBuilder-v5.1.2.zip`, SHA-256
`97a902f62717713f21a2f25e157471f70ca0704377b243ee7805bfbb2b5eef1d`.

- The source was reviewed: no network modules, one `subprocess` call that runs
  `CfgConvert`, and it deletes only its own temporary files.
- It is never copied into this repository. It lives in `external/`, which Git
  ignores, at `external/dzob-v5.1.2/blender_scripts/addons/DZObjectBuilder`.
- Start Blender with `BLENDER_USER_SCRIPTS` pointing at that `blender_scripts`
  folder, which leaves your own Blender profile alone. Then run
  `bpy.ops.preferences.addon_enable(module="DZObjectBuilder")`. Calling
  `register()` directly does not work, because its preferences must exist.
- Import with `bpy.ops.dzob.import_p3d(filepath=..., first_lod_only=True)`.
- Its README asks people not to use it to take other people's work. Here it is
  used on game files the user owns, and nothing converted is shared
  (`AGENTS.md` section 1). Check each tool's terms before using it.

Fallback if it stops working:
[MoriNoAkuma/P3DForge](https://github.com/MoriNoAkuma/P3DForge) (MIT, claims to
read version 56, exports FBX; not tried). Two others were ruled out:
`smgks/objectbuilderqt` states no license and describes itself as reverse
engineered, and `jmhobbs/p3d-tools` reads only old versions.

## Traps

- Blender's startup scene contains a cube. Delete it, or it ends up in the FBX.
- `first_lod_only=True` imports "Resolution 1" only.
- Proxy objects are placeholders for other models. Skip them on export
  ([`mesh_axes.md`](../contracts/mesh_axes.md)).
- `ImageToPAA.exe` returned an empty exit code under `Start-Process`. Judge it
  by the output file.
- Unreal's `-ExecCmds` splits on commas. Run a script file and end with
  `QUIT_EDITOR`.
- `extract.py unpack` looks for Mikero's `pboExtract` by default. It accepts
  BankRev through `--extractor-cmd`, see
  [`tools/01_extract/README.md`](../../tools/01_extract/README.md). That
  combination has not been run yet.

## To decide in slice A3

- Which LODs, collision and shadow meshes to keep.
- How the `.rvmat` stages (`_co`, `_nohq`, `_smdi`, `_mc`, `_as`) map to UE
  materials.
- What to do with proxies.
- Whether the add-on's `tools/debinarize_mod.py`, which converts a whole mod to
  the editable MLOD form and rebuilds `model.cfg`, is better than importing model
  by model.
