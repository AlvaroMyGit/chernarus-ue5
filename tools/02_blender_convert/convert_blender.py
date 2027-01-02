"""Run one chunk of p3d imports inside headless Blender.

This module deliberately has no top-level ``bpy`` or ``mathutils`` import.  The
small path and axis helpers can therefore be tested with ordinary Python.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import Iterable, Optional, Sequence

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from convert_common import load_json, write_json_atomic
from paths import fbx_relative_path, lexical_absolute, relative_parts, symlink_ancestor


def addon_to_dayz(vertex: Sequence[float]) -> tuple[float, float, float]:
    """The add-on stores DayZ (x, y, z) as Blender (x, z, y)."""

    x, y, z = (float(value) for value in vertex)
    return (x, z, y)


def remove_bounding_centre(
    vertex: Sequence[float], centre_dayz: Sequence[float]
) -> tuple[float, float, float]:
    """Undo the add-on's shift of every vertex by the model's bounding centre.

    ``vertex`` is in the add-on's Blender frame, (x, z, y) of the DayZ frame, and
    ``centre_dayz`` is the file's bounding centre in the DayZ frame.  Placement
    positions refer to the centred frame (docs/contracts/mesh_axes.md).
    """

    x, y, z = (float(value) for value in vertex)
    cx, cy, cz = (float(value) for value in centre_dayz)
    return (x - cx, y - cz, z - cy)


def read_bounding_centre(source: Path) -> tuple[float, float, float]:
    """The bounding centre stored in a binarized p3d, in the DayZ frame."""

    from DZObjectBuilder.io.data_p3d_odol import ODOL_File

    with open(source, "rb") as handle:
        centre = tuple(float(value) for value in ODOL_File.read(handle).bounding_center)
    if len(centre) != 3 or not all(math.isfinite(value) for value in centre):
        raise ValueError("bounding centre is not three finite numbers")
    return centre  # type: ignore[return-value]


def bake_vertex(vertex: Sequence[float]) -> tuple[float, float, float]:
    """Apply the contract's -90 degree Blender-Z rotation to one vertex."""

    x, y, z = (float(value) for value in vertex)
    return (y, -x, z)


def fbx_to_ue_metres(vertex: Sequence[float]) -> tuple[float, float, float]:
    """Apply the measured default FBX-export/UE-import axis step."""

    x, y, z = (float(value) for value in vertex)
    return (x, -y, z)


def dayz_to_ue_cm(vertex: Sequence[float]) -> tuple[float, float, float]:
    """The contract's direct DayZ-metre to UE-centimetre mapping."""

    x, y, z = (float(value) for value in vertex)
    return (100.0 * z, 100.0 * x, 100.0 * y)


def bounds_ue_cm(baked_blender_vertices: Iterable[Sequence[float]]) -> Optional[dict]:
    """Bounds after the bake and default FBX/UE axis steps, in centimetres."""

    points: list[list[float]] = []
    for vertex in baked_blender_vertices:
        ue = fbx_to_ue_metres(vertex)
        if not all(math.isfinite(value) for value in ue):
            raise ValueError("mesh contains a non-finite vertex")
        points.append([100.0 * value for value in ue])
    if not points:
        return None
    return {
        "min": [min(point[axis] for point in points) for axis in range(3)],
        "max": [max(point[axis] for point in points) for axis in range(3)],
    }


def lod_from_names(names: Iterable[str]) -> Optional[str]:
    """Choose the add-on's object/level name for the imported visual group."""

    unique = sorted(set(names))
    if not unique:
        return None
    if len(unique) == 1:
        return unique[0]
    # Blender adds .001, .002, ... to duplicate object names.  They still
    # represent one imported resolution group.
    import re

    bases = {re.sub(r"\.\d{3}$", "", name) for name in unique}
    if len(bases) == 1:
        return next(iter(bases))
    return unique[0]


def empty_result(job: dict, status: str, message: Optional[str]) -> dict:
    """Create a complete manifest row, including explicit null/empty values."""

    return {
        "model": job["model"],
        "status": status,
        "fbx": None,
        "message": message,
        "lod": None,
        "objects_exported": 0,
        "proxies_skipped": 0,
        "proxy_names": [],
        "bounding_center_dayz": None,
        "vertex_count": 0,
        "triangle_count": 0,
        "bounds_ue_cm": None,
        "material_slots": [],
        "source_size": job.get("source_size"),
        "source_sha256": job.get("source_sha256"),
        "tool_version": job.get("tool_version"),
    }


def _reset_scene(bpy) -> None:
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for mesh in list(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _addon_version(bpy) -> Optional[str]:
    module = sys.modules.get("DZObjectBuilder")
    value = getattr(module, "__version__", None) if module is not None else None
    if value is None:
        addon = bpy.context.preferences.addons.get("DZObjectBuilder")
        value = getattr(addon, "version", None) if addon is not None else None
    if isinstance(value, (tuple, list)):
        value = ".".join(str(part) for part in value)
    return str(value) if value is not None else None


def _short_error(action: str, error: Exception) -> str:
    # Blender exceptions often contain absolute source paths.  Keep the
    # manifest free of machine-specific paths while retaining the failure kind.
    return f"{action} failed: {type(error).__name__}"


def _relative_parts(value: str, label: str) -> tuple[str, ...]:
    return relative_parts(value, label)


def _source_path(job: dict, unpacked_root: Path) -> Path:
    parts = _relative_parts(job["source"], "source path")
    source = unpacked_root.joinpath(*parts).resolve()
    try:
        source.relative_to(unpacked_root.resolve())
    except ValueError as error:
        raise ValueError("source path escapes the unpacked root") from error
    return source


def _output_path(job: dict, out_dir: Path) -> Path:
    expected = fbx_relative_path(job["model"])
    if job.get("fbx") != expected:
        raise ValueError("job FBX path does not match the naming contract")
    parts = _relative_parts(expected, "FBX path")
    output = out_dir.joinpath(*parts)
    if symlink_ancestor(out_dir) is not None:
        raise ValueError("FBX path has a symlinked parent")
    try:
        output.resolve().relative_to(lexical_absolute(out_dir).resolve())
    except ValueError as error:
        raise ValueError("FBX path escapes the output directory") from error
    return output


def _convert_one(bpy, mathutils, job: dict, unpacked_root: Path, out_dir: Path, index: int) -> dict:
    result = empty_result(job, "failed", "import failed")
    try:
        source = _source_path(job, unpacked_root)
        bpy.ops.dzob.import_p3d(filepath=str(source), first_lod_only=True)
    except Exception as error:
        result["message"] = _short_error("import", error)
        return result

    # A model is never converted without its bounding centre: without the
    # shift, trees hang several metres above the ground.
    try:
        centre = read_bounding_centre(source)
    except Exception as error:
        result["message"] = _short_error("bounding centre", error)
        return result
    result["bounding_center_dayz"] = list(centre)

    try:
        proxy_objects = [
            obj
            for obj in bpy.data.objects
            if obj.type == "MESH" and obj.name.startswith("proxy")
        ]
        meshes = [
            obj
            for obj in bpy.data.objects
            if obj.type == "MESH" and not obj.name.startswith("proxy")
        ]
        result["proxies_skipped"] = len(proxy_objects)
        result["proxy_names"] = sorted(obj.name for obj in proxy_objects)
        if not meshes:
            result["message"] = "no mesh"
            return result

        result["lod"] = lod_from_names(obj.name for obj in meshes)
        rotation = mathutils.Matrix.Rotation(-math.pi / 2, 4, "Z")
        shift = mathutils.Matrix.Translation((-centre[0], -centre[2], -centre[1]))
        for obj in meshes:
            obj.data.transform(rotation @ shift)
            obj.data.update()

        vertices = [vertex.co for obj in meshes for vertex in obj.data.vertices]
        if not vertices:
            # The first LOD of some models (for example tents) holds no geometry.
            result["message"] = "no vertices in the first LOD"
            return result
        result["objects_exported"] = len(meshes)
        result["vertex_count"] = len(vertices)
        result["bounds_ue_cm"] = bounds_ue_cm(vertices)
        triangle_count = 0
        material_slots: list[str] = []
        for obj in meshes:
            obj.data.calc_loop_triangles()
            triangle_count += len(obj.data.loop_triangles)
            for slot in obj.material_slots:
                if slot.material is not None and slot.material.name not in material_slots:
                    material_slots.append(slot.material.name)
        result["triangle_count"] = triangle_count
        result["material_slots"] = material_slots

        output = _output_path(job, out_dir)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.stem}.tmp-{index}.fbx")
        try:
            bpy.ops.object.select_all(action="DESELECT")
            for obj in meshes:
                obj.select_set(True)
            # Keep the FBX exporter's default axes; the mesh data was baked.
            bpy.ops.export_scene.fbx(
                filepath=str(temporary), use_selection=True, global_scale=1.0
            )
            temporary.replace(output)
        finally:
            if temporary.exists():
                temporary.unlink()
        result.update(
            {
                "status": "ok",
                "fbx": fbx_relative_path(job["model"]),
                "message": None,
            }
        )
        return result
    except Exception as error:
        result["message"] = _short_error("conversion", error)
        result["status"] = "failed"
        result["fbx"] = None
        return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="convert_blender")
    parser.add_argument("--chunk", required=True, type=Path)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--unpacked-root", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--tool-version", required=True)
    return parser


def blender_script_args(argv: Sequence[str]) -> list[str]:
    """The arguments after ``--``; Blender keeps its own options before it."""

    arguments = list(argv)
    return arguments[arguments.index("--") + 1 :] if "--" in arguments else arguments[1:]


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(blender_script_args(sys.argv) if argv is None else argv)
    # These imports must remain inside the Blender entry point.
    import bpy
    import mathutils

    payload = load_json(args.chunk)
    if payload.get("schema_version") != 1 or payload.get("tool_version") != args.tool_version:
        raise ValueError("invalid Blender chunk")
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("Blender chunk jobs must be a list")
    unpacked_root = args.unpacked_root.resolve()
    out_dir = lexical_absolute(args.out_dir)
    if symlink_ancestor(out_dir) is not None:
        raise ValueError("output directory has a symlinked parent")
    resolved_out_dir = out_dir.resolve()
    if resolved_out_dir == unpacked_root or unpacked_root in resolved_out_dir.parents:
        raise ValueError("output directory must not be inside the unpacked root")
    try:
        args.results.resolve().relative_to(resolved_out_dir)
    except ValueError as error:
        raise ValueError("results file must be inside the output directory") from error

    _reset_scene(bpy)
    bpy.ops.preferences.addon_enable(module="DZObjectBuilder")
    results = []
    for index, job in enumerate(jobs):
        try:
            result = _convert_one(
                bpy, mathutils, job, unpacked_root, out_dir, index
            )
        except Exception as error:
            result = empty_result(job, "failed", _short_error("conversion", error))
        results.append(result)
        _reset_scene(bpy)
    document = {
        "schema_version": 1,
        "blender_version": bpy.app.version_string,
        "addon_version": _addon_version(bpy),
        "results": results,
    }
    write_json_atomic(args.results, document)
    return 0


if __name__ == "__main__":
    sys.exit(main())
