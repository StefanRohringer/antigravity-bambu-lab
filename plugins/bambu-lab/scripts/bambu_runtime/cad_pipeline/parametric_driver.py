"""Headless parametric CAD driver supporting build123d, CadQuery, OpenSCAD, and FreeCAD."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from ..env_bootstrap import (
    _clean_path_value,
    _is_executable_file,
    build_headless_subprocess_env,
    discover_binaries,
    get_preferred_python,
    resolve_plugin_paths,
)
from .errors import CadPipelineError
from .mesh_io import LoadedMeshPart, validate_and_slugify_part_name, validate_stl_file_bytes, write_3mf_archive, write_binary_stl

SUPPORTED_CAD_ENGINES: frozenset[str] = frozenset({"build123d", "cadquery", "openscad", "freecad"})


_PYTHON_CAD_RUNNER = r'''
import builtins
import json
import math
import sys
import traceback
from pathlib import Path

sys.dont_write_bytecode = True

payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
engine = payload["engine"]
code = payload["code"]
params = payload.get("parameters") or {}
out_stl = Path(payload["out_stl"])
out_step = Path(payload["out_step"])

ns = {
    "__name__": "__bambu_cad__",
    "parameters": dict(params),
    "PARAMS": dict(params),
    "math": math,
    "OUTPUT_STL": str(out_stl),
    "OUTPUT_STEP": str(out_step),
}
for k, v in params.items():
    if isinstance(k, str) and k.isidentifier() and not hasattr(builtins, k):
        ns[k] = v

if engine == "build123d":
    import build123d as bd
    for attr in dir(bd):
        if not attr.startswith("_"):
            ns.setdefault(attr, getattr(bd, attr))
    ns["bd"] = bd
    ns["build123d"] = bd
elif engine == "cadquery":
    import cadquery as cq
    ns["cq"] = cq
    ns["cadquery"] = cq

exec(compile(code, "<bambu_parametric_cad>", "exec"), ns, ns)

# Extract resulting solid / compound / builder / workplane
candidate = None
preferred_names = ("result", "part", "model", "solid", "shape", "assembly", "p", "wp", "obj")

def _extract_b123d_shape(val):
    import build123d as bd
    if isinstance(val, bd.BuildPart):
        return val.part
    if isinstance(val, (bd.Part, bd.Solid, bd.Compound)):
        return val
    if isinstance(val, bd.Shape) and hasattr(val, "volume"):
        return val
    return None

def _extract_cq_shape(val):
    import cadquery as cq
    if isinstance(val, cq.Workplane):
        return val.val()
    if isinstance(val, cq.Assembly):
        return val.toCompound()
    if isinstance(val, cq.Shape):
        return val
    return None

extractor = _extract_b123d_shape if engine == "build123d" else _extract_cq_shape

for name in preferred_names:
    if name in ns:
        got = extractor(ns[name])
        if got is not None:
            candidate = got
            break

if candidate is None:
    for k in reversed(list(ns.keys())):
        if k.startswith("_") or k in ("bd", "build123d", "cq", "cadquery", "math", "parameters", "PARAMS"):
            continue
        got = extractor(ns[k])
        if got is not None:
            candidate = got
            break

if candidate is None:
    if out_stl.is_file() and out_stl.stat().st_size > 84:
        print(json.dumps({"ok": True, "pre_exported": True}))
        sys.exit(0)
    print(json.dumps({"ok": False, "error_code": "EMPTY_CAD_GEOMETRY", "message": "CAD script produced zero 3D solid geometry."}))
    sys.exit(2)

if engine == "build123d":
    import build123d as bd
    bb = candidate.bounding_box()
    dims = (bb.size.X, bb.size.Y, bb.size.Z)
    vol = float(getattr(candidate, "volume", 0.0) or 0.0)
    if max(dims) <= 1e-6 or vol <= 1e-6:
        print(json.dumps({"ok": False, "error_code": "EMPTY_CAD_GEOMETRY", "message": "Build123d shape has zero volume or extent."}))
        sys.exit(2)
    if abs(bb.min.Z) > 1e-7:
        candidate = bd.Pos(0, 0, -bb.min.Z) * candidate
    bd.export_step(candidate, str(out_step))
    bd.export_stl(candidate, str(out_stl), tolerance=0.02, angular_tolerance=0.1)
else:
    import cadquery as cq
    bb = candidate.BoundingBox()
    dims = (bb.xlen, bb.ylen, bb.zlen)
    vol = float(candidate.Volume()) if hasattr(candidate, "Volume") else 0.0
    if max(dims) <= 1e-6 or abs(vol) <= 1e-6:
        print(json.dumps({"ok": False, "error_code": "EMPTY_CAD_GEOMETRY", "message": "CadQuery shape has zero volume or extent."}))
        sys.exit(2)
    if abs(bb.zmin) > 1e-7:
        candidate = candidate.translate((0.0, 0.0, -bb.zmin))
    cq.exporters.export(candidate, str(out_step), exportType="STEP")
    cq.exporters.export(candidate, str(out_stl), exportType="STL", tolerance=0.02, angularTolerance=0.1)

print(json.dumps({"ok": True, "pre_exported": False}))
'''


def _resolve_output_dir(output_dir: str | Path | None, slug: str, data_dir: str | Path | None) -> Path:
    paths = resolve_plugin_paths(data_dir, initialize=True)
    if output_dir is not None and str(output_dir).strip():
        target = Path(str(output_dir).strip()).expanduser().resolve(strict=False)
    else:
        target = (paths.work_dir / f"cad_{slug}").resolve(strict=False)
    if target == paths.plugin_root or paths.plugin_root in target.parents:
        raise CadPipelineError(
            "IMMUTABLE_PLUGIN_ROOT",
            f"output_dir ({target}) must not be inside immutable PLUGIN_ROOT ({paths.plugin_root}).",
        )
    target.mkdir(parents=True, exist_ok=True)
    return target


def _finalize_cad_exports(
    raw_stl_path: Path,
    final_stl_path: Path,
    final_3mf_path: Path,
    step_path: Path | None,
    *,
    engine: str,
    part_name: str,
) -> dict[str, Any]:
    if not raw_stl_path.is_file():
        raise CadPipelineError("EMPTY_CAD_GEOMETRY", f"{engine} did not produce an STL mesh output.")
    validate_stl_file_bytes(raw_stl_path)

    loaded = trimesh.load(str(raw_stl_path), file_type="stl", force="mesh")
    if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) < 4:
        raise CadPipelineError("EMPTY_CAD_GEOMETRY", f"{engine} output mesh has fewer than 4 triangles.")

    loaded.remove_unreferenced_vertices()
    bounds = np.asarray(loaded.bounds, dtype=np.float64)
    if not np.all(np.isfinite(bounds)):
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"{engine} output mesh contains non-finite coordinates.")

    z_min = float(bounds[0, 2])
    if abs(z_min) > 1e-6:
        loaded.apply_translation([0.0, 0.0, -z_min])

    new_bounds = np.asarray(loaded.bounds, dtype=np.float64)
    extents = (new_bounds[1] - new_bounds[0]).tolist()
    if max(extents) <= 1e-5:
        raise CadPipelineError("EMPTY_CAD_GEOMETRY", f"{engine} output mesh has zero physical dimensions.")

    write_binary_stl(loaded, final_stl_path)
    write_3mf_archive([LoadedMeshPart(name=part_name, mesh=loaded, object_id=1, extruder=1)], final_3mf_path)
    if raw_stl_path != final_stl_path and raw_stl_path.exists():
        raw_stl_path.unlink(missing_ok=True)

    vol = abs(float(loaded.volume)) if loaded.is_volume else float(np.prod(extents) * 0.5)
    step_str = str(step_path) if (step_path is not None and step_path.is_file() and step_path.stat().st_size > 0) else None
    return {
        "engine": engine,
        "part_name": part_name,
        "stl_path": str(final_stl_path),
        "three_mf_path": str(final_3mf_path),
        "3mf_path": str(final_3mf_path),
        "step_path": step_str,
        "bbox_mm": [round(float(x), 4) for x in extents],
        "z_min_mm": round(float(new_bounds[0, 2]), 6),
        "volume_mm3": round(vol, 4),
        "face_count": int(len(loaded.faces)),
        "watertight": bool(loaded.is_watertight),
    }


def _resolve_explicit_binary_override(env_keys: tuple[str, ...], binary_label: str) -> str | None:
    for ek in env_keys:
        raw = _clean_path_value(os.environ.get(ek))
        if raw is not None:
            cand = Path(raw).expanduser()
            if not _is_executable_file(cand):
                raise CadPipelineError(
                    "MISSING_CAD_BINARY",
                    f"Explicit {ek}={raw!r} does not point to an executable {binary_label} binary; "
                    "use engine='build123d' for built-in parametric CAD.",
                )
            return str(cand.resolve(strict=False))
    return None


def generate_parametric_cad(
    engine: str,
    code: str,
    part_name: str,
    parameters: dict[str, Any] | None = None,
    output_dir: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Generate parametric 3D geometry via `build123d`, `cadquery`, `openscad`, or `freecad`."""
    if not isinstance(engine, str) or engine.strip().lower() not in SUPPORTED_CAD_ENGINES:
        raise CadPipelineError(
            "UNSUPPORTED_CAD_ENGINE",
            f"Unsupported CAD engine {engine!r}. Supported engines: {sorted(SUPPORTED_CAD_ENGINES)}.",
        )
    norm_engine = engine.strip().lower()
    if not isinstance(code, str) or not code.strip():
        raise CadPipelineError("INVALID_CAD_CODE", "CAD `code` must be a non-empty string.")
    if parameters is not None and not isinstance(parameters, dict):
        raise CadPipelineError("INVALID_CAD_PARAMETERS", "`parameters` must be a JSON object/dict when provided.")

    slug = validate_and_slugify_part_name(part_name)
    paths = resolve_plugin_paths(data_dir, initialize=True)
    out_dir = _resolve_output_dir(output_dir, slug, data_dir)
    final_stl = out_dir / f"{slug}.stl"
    final_3mf = out_dir / f"{slug}.3mf"
    final_step = out_dir / f"{slug}.step"
    raw_stl = out_dir / f".{slug}_raw.stl"
    work_tmp_dir = paths.work_dir / ".tmp"
    work_mpl_dir = paths.work_dir / ".mplconfig"
    work_tmp_dir.mkdir(parents=True, exist_ok=True)
    work_mpl_dir.mkdir(parents=True, exist_ok=True)
    sub_env = build_headless_subprocess_env()
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["TMPDIR"] = str(work_tmp_dir)
    sub_env["MPLCONFIGDIR"] = str(work_mpl_dir)

    if norm_engine in {"build123d", "cadquery"}:
        py_bin = get_preferred_python(data_dir)
        with tempfile.TemporaryDirectory(dir=str(out_dir), prefix=".cad_exec_") as tmp_exec:
            tmp_p = Path(tmp_exec)
            runner_py = tmp_p / "runner.py"
            payload_json = tmp_p / "payload.json"
            runner_py.write_text(_PYTHON_CAD_RUNNER, encoding="utf-8")
            payload_json.write_text(
                json.dumps(
                    {
                        "engine": norm_engine,
                        "code": code,
                        "parameters": parameters or {},
                        "out_stl": str(raw_stl),
                        "out_step": str(final_step),
                    }
                ),
                encoding="utf-8",
            )
            try:
                proc = subprocess.run(
                    [py_bin, "-B", str(runner_py), str(payload_json)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    cwd=str(out_dir),
                    env=sub_env,
                    timeout=120.0,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise CadPipelineError("CAD_EXECUTION_TIMEOUT", f"{norm_engine} script timed out after 120s.") from exc

        stdout_lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if stdout_lines:
            try:
                last_json = json.loads(stdout_lines[-1])
                if isinstance(last_json, dict) and last_json.get("ok") is False:
                    raise CadPipelineError(
                        str(last_json.get("error_code") or "CAD_EXECUTION_FAILED"),
                        str(last_json.get("message") or f"{norm_engine} execution failed."),
                    )
            except json.JSONDecodeError:
                pass

        if proc.returncode != 0:
            err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1200:]
            raise CadPipelineError(
                "CAD_EXECUTION_FAILED",
                f"{norm_engine} script failed (exit {proc.returncode}): {err_tail or 'unknown error'}",
            )

        return _finalize_cad_exports(
            raw_stl,
            final_stl,
            final_3mf,
            final_step,
            engine=norm_engine,
            part_name=slug,
        )

    if norm_engine == "openscad":
        explicit_scad = _resolve_explicit_binary_override(("OPENSCAD_BIN", "BAMBU_OPENSCAD_BIN"), "openscad")
        openscad_bin = explicit_scad or discover_binaries(data_dir).get("openscad")
        if not openscad_bin:
            raise CadPipelineError(
                "MISSING_CAD_BINARY",
                "openscad binary was not found on PATH; install openscad or use engine='build123d'.",
            )

        scad_file = out_dir / f"{slug}.scad"
        scad_file.write_text(code, encoding="utf-8")

        has_manifold = False
        try:
            help_proc = subprocess.run(
                [openscad_bin, "--help"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=sub_env,
                timeout=10.0,
                check=False,
            )
            combined_help = ((help_proc.stdout or "") + "\n" + (help_proc.stderr or "")).lower()
            has_manifold = "--backend" in combined_help and "manifold" in combined_help
        except Exception:
            has_manifold = False

        d_flags: list[str] = []
        for k, v in (parameters or {}).items():
            if isinstance(k, str) and k.isidentifier():
                d_flags.extend(["-D", f"{k}={json.dumps(v)}"])

        cmd = [openscad_bin]
        if has_manifold:
            cmd.append("--backend=Manifold")
        cmd.extend(["--export-format", "binstl", *d_flags, "-o", str(raw_stl), str(scad_file)])

        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=str(out_dir),
            env=sub_env,
            timeout=120.0,
            check=False,
        )
        if proc.returncode != 0 and "--export-format" in (proc.stderr or ""):
            fallback_cmd = [openscad_bin, *d_flags, "-o", str(raw_stl), str(scad_file)]
            proc = subprocess.run(
                fallback_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                cwd=str(out_dir),
                env=sub_env,
                timeout=120.0,
                check=False,
            )
        if proc.returncode != 0:
            err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1000:]
            raise CadPipelineError("CAD_EXECUTION_FAILED", f"openscad failed (exit {proc.returncode}): {err_tail}")

        return _finalize_cad_exports(
            raw_stl,
            final_stl,
            final_3mf,
            None,
            engine="openscad",
            part_name=slug,
        )

    # norm_engine == "freecad"
    explicit_fc = _resolve_explicit_binary_override(("FREECADCMD_BIN", "FREECAD_CMD", "FREECAD_BIN"), "freecadcmd")
    bins = discover_binaries(data_dir) if explicit_fc is None else {}
    fc_bin = explicit_fc or bins.get("freecadcmd") or bins.get("freecad")
    if not fc_bin:
        raise CadPipelineError(
            "MISSING_CAD_BINARY",
            "freecadcmd binary was not found on PATH (FreeCAD is not preinstalled); use engine='build123d' fallback.",
        )

    fc_driver = out_dir / f".{slug}_freecad_driver.py"
    fc_script = (
        "import json, os, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"OUTPUT_STL = {json.dumps(str(raw_stl))}\n"
        f"OUTPUT_STEP = {json.dumps(str(final_step))}\n"
        f"parameters = {json.dumps(parameters or {})}\n"
        "PARAMS = dict(parameters)\n"
        + code
        + "\n"
        "if not os.path.isfile(OUTPUT_STL):\n"
        "    try:\n"
        "        import FreeCAD as App, Part, MeshPart\n"
        "        shape = locals().get('result') or locals().get('part') or locals().get('shape')\n"
        "        if shape is None and App.ActiveDocument:\n"
        "            objs = [o.Shape for o in App.ActiveDocument.Objects if hasattr(o, 'Shape') and not o.Shape.isNull()]\n"
        "            if objs:\n"
        "                shape = Part.makeCompound(objs) if len(objs) > 1 else objs[0]\n"
        "        if shape is not None:\n"
        "            shape.exportStep(OUTPUT_STEP)\n"
        "            mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.02, AngularDeflection=0.1)\n"
        "            mesh.write(OUTPUT_STL)\n"
        "    except Exception as _fc_exc:\n"
        "        sys.stderr.write(f'FreeCAD export error: {_fc_exc}\\n')\n"
        "        sys.exit(1)\n"
    )
    fc_driver.write_text(fc_script, encoding="utf-8")
    fc_env = {**sub_env, "BAMBU_FC_OUT_STL": str(raw_stl), "BAMBU_FC_OUT_STEP": str(final_step)}
    try:
        proc = subprocess.run(
            [fc_bin, str(fc_driver), str(raw_stl)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=str(out_dir),
            env=fc_env,
            timeout=120.0,
            check=False,
        )
    finally:
        fc_driver.unlink(missing_ok=True)

    if proc.returncode != 0:
        err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1000:]
        raise CadPipelineError("CAD_EXECUTION_FAILED", f"freecadcmd failed (exit {proc.returncode}): {err_tail}")

    return _finalize_cad_exports(
        raw_stl,
        final_stl,
        final_3mf,
        final_step,
        engine="freecad",
        part_name=slug,
    )
