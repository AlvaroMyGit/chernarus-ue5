# Review of PR 58 (B8 fix: master materials usable with instanced meshes) by Mistral Vibe

- **Reviewer:** Mistral Vibe, independent (not the author)
- **Reviewed commit:** `c7bb267`
- **Date:** 2027-01-02
- **Mode:** read-only; the patch was embedded in the prompt
- **Posted on GitHub:** not yet (this file is the record in the branch)

## Findings and the author's answers

| Finding | Author's answer |
|---|---|
| 1 check_master is not run against existing masters through the normal plan path | Acknowledged, not changed: masters are built and checked once with --masters, and fix_master_usage.py migrates existing ones. |
| 2 The documented invocation of fix_master_usage.py bypasses the RESULT contract | Open, minor: the docstring should show the UnrealEditor-Cmd pattern. |

## Full original text of the review

1. **`ChernarusUE5/Content/Python/import_assets.py` — the new check does not cover pre-existing masters through the normal entry point.**  
   Text: `check_master` is called only inside `if options["masters"]`. With a plan, `masters` defaults to false; with `--masters`, existing assets require `--replace`, which deletes and rebuilds them. Consequently, the added `used_with_instanced_static_meshes` assertion is not exercised against existing masters by `import_assets.py`. Plan-only imports can still use an unflagged parent without this check. `fix_master_usage.py` handles the immediate migration, but this remains a validation gap.

2. **`ChernarusUE5/Content/Python/fix_master_usage.py` — the documented invocation can bypass the `RESULT` contract.**  
   Text: the docstring shows `py Content/Python/fix_master_usage.py [master_root]`, while `import unreal` appears before the `try`. A normal system-Python `py` invocation has no Unreal Python module, so it fails before either `B8fix: RESULT PASS/FAIL` or the explicit exit. The documented command should use the project’s `UnrealEditor-Cmd ... -ExecCmds="py ...,QUIT_EDITOR"` pattern, as `import_assets.py` does, or the import/entry point should be guarded.

**Verified by static review:**
- `used_with_instanced_static_meshes` is the expected UE Python-style property name. `build_master` sets it before recompile/save; the fix script recompiles, checks the save return value, and reads the flag back.
- `check_master` itself reads the same property and reports a problem when it is false.
- HISM placement is confirmed. The FBX importer uses `import_as_skeletal=False`, so morph/skinning flags are not justified. The patch provides no basis for requiring Nanite or static-lighting flags.
- No local filesystem paths, personal names, or email addresses appear in the patch.

**Could not verify:**
- Actual UE 5.4 execution: save persistence after reload, recompile success, propagation to all 2,567 material instances, and removal of the checker material in editor/PIE. The fix script reads back only the three masters, not the instances or rendered output.
