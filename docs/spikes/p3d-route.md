# Spike B3: p3d, paa and rvmat route (in progress)

Date: 2026-12-31. Test asset: `dz\structures\residential\sheds\shed_m1.p3d`
(unpacked from `structures_residential.pbo`). Outputs live in the gitignored
`staging/spike_p3d/`.

## Results so far

| Step | Tool | Result |
|---|---|---|
| Unpack PBO | `DayZ Tools\Bin\PboUtils\BankRev.exe -f <dest> <pbo>` | Works. 861 MB PBO gave 2,214 files (301 `.p3d`, 1,355 `.paa`, 555 `.rvmat`) in about a minute. |
| `.paa` to PNG | `DayZ Tools\Bin\ImageToPAA\ImageToPAA.exe <src.paa> <dst.png>` | Works (`hutch_001_co.paa` to 1024x1024 RGBA PNG). No special arguments. |
| `.rvmat` to text | `DayZ Tools\Bin\CfgConvert\CfgConvert.exe -txt -dst <dst> <src>` | Works. Source files are rapified (`raP`); output is plain config text with `Stage1..N` texture paths. |
| `.p3d` format | header read (first 8 bytes: magic `ODOL` in bytes 0 to 3, little-endian version `38 00 00 00` = 56 in bytes 4 to 7; both fields read on all 301 files) | **All 301 models are `ODOL` v56 (binarized).** Blender cannot import ODOL. |
| `.p3d` to mesh | Blender 5.3.1 headless plus DayZ Object Builder add-on v5.1.2 | Works for ODOL v56. See Result below. |
| FBX into UE 5.4 | `AssetImportTask`, headless | Works; axis fix needed (`docs/contracts/mesh_axes.md`). |

Flags:
- `ImageToPAA.exe` returned an empty exit code under `Start-Process`; judge it by the output file, not the exit code.
- The unpack wrapper in `tools/01_extract/external.py` expects Mikero's `pboExtract`; for this route it should accept `BankRev.exe` (command template `BankRev.exe -f {output} {input}`).
- Materials use the `Super` shader with texture stages (`_nohq` normal, `_mc` macro, `_as` ambient shadow, procedural `SMDI`). Base colour (`_co`) is bound in the model's faces, not the rvmat, so it can only be read once geometry is readable.

## ODOL geometry

**DayZ Tools Object Builder 2.3.0: rejected.** Opening `shed_m1.p3d` gives
"Unable to load binarized version of the P3D. Mesh loaded into the editor is
only known bounding box". It refuses to save too. This route is closed.

### Candidate tools (vetted from their repositories, nothing downloaded)

| Tool | Reads v56 | License | Notes |
|---|---|---|---|
| [SXDIST/DayZObjectBuilder](https://github.com/SXDIST/DayZObjectBuilder) (Blender add-on, Python) | yes (53 to 56) | GPL-3.0 | Blender 4.4+. Direct ODOL import, `tools/debinarize_mod.py` for batch to MLOD plus rebuilt `model.cfg`, PAA import. 1 MB zip, readable source. Active (v5.1.2, 2026-11-02). **Preferred.** |
| [MoriNoAkuma/P3DForge](https://github.com/MoriNoAkuma/P3DForge) (C#) | claims 53 to 56 | MIT | 55-60 MB prebuilt exe from a one-star repo; OBJ and FBX export. Fallback. |
| [smgks/objectbuilderqt](https://github.com/smgks/objectbuilderqt) (C++) | claims v56 | none stated | README says it was reconstructed from the shipped `ObjectBuilder.exe` by reverse engineering; no license, no releases. Avoid. |
| [jmhobbs/p3d-tools](https://github.com/jmhobbs/p3d-tools) (Go) | v6 and v7 only | none stated | Not for DayZ v56. |

The SXDIST README asks users not to use ODOL import to take other people's
work. Our use is private reference and rebuild work on locally installed game
files; nothing extracted or converted is committed or redistributed
(`AGENTS.md` section 1).

Earlier unverified leads from a web search:
- `jmhobbs/odol` on GitHub: ODOL to MLOD, documented for older versions (6, 7); v56 unconfirmed.
- ODOL Explorer (Bohemia community wiki): views ODOL and saves MLOD; old.
- Mikero's tools (DeP3d): the wiki says it does not reverse ODOL to MLOD.
- Own reader: the ODOL layout is documented on the Bohemia community wiki; a v56 reader would be a Python parser slice.

Licensing: debinarizers are sometimes contested. Check each tool's terms before
use. This project is personal R&D on locally owned game files and nothing
extracted is committed.

## Result: the route works end to end for one model

Pipeline proven on `shed_m1.p3d` (all headless except the one-time review):

1. `BankRev.exe -f <dest> <pbo>` unpacks the PBO.
2. Blender 5.3.1 headless with the DayZ Object Builder add-on v5.1.2
   (`DZObjectBuilder-v5.1.2.zip`, SHA-256
   `97a902f62717713f21a2f25e157471f70ca0704377b243ee7805bfbb2b5eef1d`,
   GPL-3.0, source reviewed: no network modules, one `subprocess` call that runs
   `CfgConvert`, `os.remove` only on its own temp files) imports the ODOL v56
   file with `bpy.ops.dzob.import_p3d(filepath=..., first_lod_only=True)`.
   Result: 509 vertices, 290 faces, 2 UV layers, 2 materials named after the
   source textures and rvmat (`shed_m01_wall_co.paa`, `shed_m01_roof_co.paa`,
   `shed_m01_int_multi.rvmat`).
3. Bake the -90 degree Z rotation (see `docs/contracts/mesh_axes.md`) and
   export FBX.
4. UE imports the FBX: 2 sections, 333 triangles, bounds match the rule exactly.
5. Textures: `ImageToPAA.exe` converts each `.paa` to PNG; `CfgConvert -txt`
   converts each `.rvmat` to text with its texture stages.

How the add-on was run without touching the user Blender profile: the reviewed
source was copied to `external/dzob-v5.1.2/blender_scripts/addons/DZObjectBuilder`
and Blender was started with `BLENDER_USER_SCRIPTS` pointing there, then
`bpy.ops.preferences.addon_enable(module="DZObjectBuilder")`. The add-on cannot
be `register()`ed directly; it needs to be enabled so its preferences exist.

Gotchas:
- Blender's factory startup scene contains a default Cube; delete it before
  export or it ends up in the FBX.
- `first_lod_only=True` imports "Resolution 1" only. Other LODs, shadow and
  geometry LODs are separate decisions for slice A3.
- Task-level quoting: UE `-ExecCmds` splits on commas; run a script file and
  end with `QUIT_EDITOR`.

## Decision for slice A3

Use headless Blender plus the DayZ Object Builder add-on (kept under
`external/`, never vendored into the repo), `BankRev`, `ImageToPAA` and
`CfgConvert`. The add-on also ships `tools/debinarize_mod.py` for whole-mod
conversion; evaluate it against the Blender route when A3 is briefed.

Still to settle before A3: LOD policy, material mapping from rvmat stages to UE
materials (`_co`, `_nohq`, `_smdi`, `_mc`, `_as`), proxies, and the P: drive
path assumptions inside the rvmat texture references (they are relative
`dz\...` paths, so a lookup against the unpacked tree works without a P: drive).
