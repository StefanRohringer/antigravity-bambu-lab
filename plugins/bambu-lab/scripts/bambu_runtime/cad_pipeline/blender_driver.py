"""Headless Blender 4.x/5.x driver (`blender -b --factory-startup`) with mm scaling & bmesh manifold cleanup."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from ..env_bootstrap import (
    _clean_path_value,
    _is_executable_file,
    build_headless_subprocess_env,
    discover_binaries,
    resolve_plugin_paths,
)
from .errors import CadPipelineError
from .mesh_io import LoadedMeshPart, validate_and_slugify_part_name, validate_stl_file_bytes, write_3mf_archive, write_binary_stl


def _resolve_blender_binary(data_dir: str | Path | None) -> str:
    """Resolve `blender` executable, failing fast if BLENDER_BIN/BLENDER_PATH/BAMBU_BLENDER_BIN is explicitly invalid."""
    for env_key in ("BLENDER_BIN", "BLENDER_PATH", "BAMBU_BLENDER_BIN"):
        explicit = _clean_path_value(os.environ.get(env_key))
        if explicit is not None:
            cand = Path(explicit).expanduser()
            if not _is_executable_file(cand):
                raise CadPipelineError(
                    "MISSING_BLENDER_BINARY",
                    f"{env_key}={explicit!r} does not point to an executable Blender binary. "
                    "Set BLENDER_PATH to a valid Blender 4.x/5.x executable or use bambu_generate_parametric_cad.",
                )
            return str(cand.resolve(strict=False))

    bins = discover_binaries(data_dir)
    found = bins.get("blender")
    if not found:
        raise CadPipelineError(
            "MISSING_BLENDER_BINARY",
            "Blender binary was not found on PATH or BLENDER_PATH. Install Blender 4.x/5.x, connect the "
            "Antigravity `blender` plugin, or use `bambu_generate_parametric_cad(engine='build123d')`.",
        )
    return found


def run_blender_headless_build(
    python_code: str,
    part_name: str,
    blend_file: str | Path | None = None,
    target_mm_extents: list[float] | tuple[float, float, float] | None = None,
    output_dir: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Execute headless `blender -b --factory-startup --python-exit-code 1` and normalize output to mm."""
    if not isinstance(python_code, str) or not python_code.strip():
        raise CadPipelineError("INVALID_BLENDER_SCRIPT", "`python_code` must be a non-empty Python script string.")

    slug = validate_and_slugify_part_name(part_name)
    validated_extents: tuple[float, float, float] | None = None
    if target_mm_extents is not None:
        if not isinstance(target_mm_extents, (list, tuple)) or len(target_mm_extents) != 3:
            raise CadPipelineError(
                "INVALID_TARGET_EXTENTS",
                "`target_mm_extents` must be a 3-element [x_mm, y_mm, z_mm] list of positive numbers.",
            )
        try:
            ext_f = tuple(float(v) for v in target_mm_extents)
        except (TypeError, ValueError) as exc:
            raise CadPipelineError("INVALID_TARGET_EXTENTS", f"Invalid `target_mm_extents`: {exc}") from exc
        if any(not np.isfinite(v) or v <= 0.0 for v in ext_f):
            raise CadPipelineError("INVALID_TARGET_EXTENTS", "`target_mm_extents` values must be finite and > 0 mm.")
        validated_extents = (ext_f[0], ext_f[1], ext_f[2])

    blend_path: Path | None = None
    if blend_file is not None and str(blend_file).strip():
        blend_path = Path(str(blend_file).strip()).expanduser().resolve(strict=False)
        if not blend_path.is_file():
            raise CadPipelineError("MODEL_FILE_NOT_FOUND", f"Blender file {blend_path} does not exist.")

    blender_bin = _resolve_blender_binary(data_dir)
    paths = resolve_plugin_paths(data_dir, initialize=True)
    if output_dir is not None and str(output_dir).strip():
        out_dir = Path(str(output_dir).strip()).expanduser().resolve(strict=False)
    else:
        out_dir = (paths.work_dir / f"blender_{slug}").resolve(strict=False)
    if out_dir == paths.plugin_root or paths.plugin_root in out_dir.parents:
        raise CadPipelineError("IMMUTABLE_PLUGIN_ROOT", "output_dir must not point inside immutable PLUGIN_ROOT.")
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_stl = out_dir / f".{slug}_blender_raw.stl"
    final_stl = out_dir / f"{slug}.stl"
    final_3mf = out_dir / f"{slug}.3mf"
    driver_py = out_dir / f".{slug}_blender_driver.py"

    driver_source = (
        "import os, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"OUTPUT_STL_PATH = {json.dumps(str(raw_stl))}\n"
        "try:\n"
        "    import bpy, bmesh\n"
        "    _HAS_BPY = True\n"
        "except ImportError:\n"
        "    _HAS_BPY = False\n"
        "if _HAS_BPY:\n"
        "    scene = bpy.context.scene\n"
        "    scene.unit_settings.system = 'METRIC'\n"
        "    scene.unit_settings.scale_length = 0.001\n"
        "    scene.unit_settings.length_unit = 'MILLIMETERS'\n"
        + ("    bpy.ops.object.select_all(action='SELECT')\n    bpy.ops.object.delete(use_global=False)\n" if blend_path is None else "")
        + "\n# --- User Script Start ---\n"
        + python_code
        + "\n# --- User Script End ---\n"
        "if _HAS_BPY and not os.path.isfile(OUTPUT_STL_PATH):\n"
        "    mesh_objs = [o for o in bpy.context.scene.objects if o.type == 'MESH' and o.visible_get()]\n"
        "    if not mesh_objs:\n"
        "        sys.stderr.write('No visible MESH objects produced in Blender scene.\\n')\n"
        "        sys.exit(2)\n"
        "    bpy.ops.object.select_all(action='DESELECT')\n"
        "    for obj in mesh_objs:\n"
        "        obj.select_set(True)\n"
        "        bpy.context.view_layer.objects.active = obj\n"
        "        bm = bmesh.new()\n"
        "        bm.from_mesh(obj.data)\n"
        "        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)\n"
        "        bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges)\n"
        "        bmesh.ops.holes_fill(bm, edges=[e for e in bm.edges if e.is_boundary], sides=0)\n"
        "        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)\n"
        "        bmesh.ops.triangulate(bm, faces=bm.faces)\n"
        "        bm.to_mesh(obj.data)\n"
        "        bm.free()\n"
        "    if hasattr(bpy.ops.wm, 'stl_export'):\n"
        "        bpy.ops.wm.stl_export(filepath=OUTPUT_STL_PATH, export_selected_objects=True)\n"
        "    else:\n"
        "        bpy.ops.export_mesh.stl(filepath=OUTPUT_STL_PATH, use_selection=True)\n"
    )
    driver_py.write_text(driver_source, encoding="utf-8")

    cmd: list[str] = [blender_bin]
    if blend_path is not None:
        cmd.append(str(blend_path))
    cmd.extend(["-b", "--factory-startup", "--python-exit-code", "1", "-P", str(driver_py), "--", str(raw_stl)])

    work_tmp_dir = paths.work_dir / ".tmp"
    work_mpl_dir = paths.work_dir / ".mplconfig"
    work_tmp_dir.mkdir(parents=True, exist_ok=True)
    work_mpl_dir.mkdir(parents=True, exist_ok=True)
    sub_env = build_headless_subprocess_env()
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["TMPDIR"] = str(work_tmp_dir)
    sub_env["MPLCONFIGDIR"] = str(work_mpl_dir)
    sub_env["BAMBU_BLENDER_OUT_STL"] = str(raw_stl)
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=str(out_dir),
            env=sub_env,
            timeout=180.0,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        driver_py.unlink(missing_ok=True)
        raise CadPipelineError("BLENDER_TIMEOUT", "Headless Blender build timed out after 180s.") from exc
    finally:
        driver_py.unlink(missing_ok=True)

    if proc.returncode != 0:
        err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1200:]
        raise CadPipelineError(
            "BLENDER_EXECUTION_FAILED",
            f"Headless Blender exited with code {proc.returncode}: {err_tail or 'script error'}",
        )

    if not raw_stl.is_file():
        raise CadPipelineError("EMPTY_BLENDER_GEOMETRY", "Headless Blender finished without producing an STL mesh.")
    validate_stl_file_bytes(raw_stl)

    mesh = trimesh.load(str(raw_stl), file_type="stl", force="mesh")
    raw_stl.unlink(missing_ok=True)
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) < 4:
        raise CadPipelineError("EMPTY_BLENDER_GEOMETRY", "Blender mesh output has fewer than 4 triangles.")

    mesh.remove_unreferenced_vertices()
    raw_bounds = np.asarray(mesh.bounds, dtype=np.float64)
    raw_extents = raw_bounds[1] - raw_bounds[0]
    if np.any(raw_extents <= 1e-9):
        raise CadPipelineError("EMPTY_BLENDER_GEOMETRY", "Blender mesh is degenerate (zero thickness along an axis).")

    if validated_extents is not None:
        scale_vec = np.asarray(validated_extents, dtype=np.float64) / raw_extents
        tf = np.eye(4, dtype=np.float64)
        tf[0, 0], tf[1, 1], tf[2, 2] = scale_vec[0], scale_vec[1], scale_vec[2]
        mesh.apply_transform(tf)
    elif float(np.max(raw_extents)) < 2.0:
        # Guard against default 1.0-meter Blender scene export when target_mm_extents wasn't specified
        mesh.apply_scale(1000.0)

    if not mesh.is_watertight:
        trimesh.repair.fix_winding(mesh)
        trimesh.repair.fix_normals(mesh)
        trimesh.repair.fill_holes(mesh)

    bounds = np.asarray(mesh.bounds, dtype=np.float64)
    mesh.apply_translation([0.0, 0.0, -float(bounds[0, 2])])
    final_bounds = np.asarray(mesh.bounds, dtype=np.float64)
    final_ext = (final_bounds[1] - final_bounds[0]).tolist()

    write_binary_stl(mesh, final_stl)
    write_3mf_archive([LoadedMeshPart(name=slug, mesh=mesh, object_id=1, extruder=1)], final_3mf)

    return {
        "engine": "blender",
        "part_name": slug,
        "stl_path": str(final_stl),
        "three_mf_path": str(final_3mf),
        "3mf_path": str(final_3mf),
        "bbox_mm": [round(float(x), 4) for x in final_ext],
        "z_min_mm": round(float(final_bounds[0, 2]), 6),
        "volume_mm3": round(abs(float(mesh.volume)) if mesh.is_volume else 0.0, 4),
        "face_count": int(len(mesh.faces)),
        "watertight": bool(mesh.is_watertight),
    }
