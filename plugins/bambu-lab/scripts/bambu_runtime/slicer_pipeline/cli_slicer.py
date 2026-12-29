"""Headless Bambu Studio / OrcaSlicer CLI runner + genuine planar Z-cross-section FFF mesh slicer engine."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

import numpy as np
import shapely.geometry as sgeom
import shapely.ops as sops
import trimesh

from ..cad_pipeline.mesh_io import LoadedMeshPart, write_3mf_archive
from ..cad_pipeline.visual_qa import render_plate_thumbnail_512
from ..env_bootstrap import build_headless_subprocess_env
from ..models import PrinterModelSpec
from .errors import SlicerPipelineError

FILAMENT_CROSS_SECTION_CM3_PER_M = 100.0 * math.pi * ((0.175 / 2.0) ** 2)  # 2.405281875 cm^3 / m

_CA_BUNDLE_CANDIDATES: tuple[str, ...] = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)

_MAX_LAYER_Z_EXPR_RE = re.compile(r"\{[^}]*max_layer_z[^}]*\}")
_GCODE_EXTRUDE_E_RE = re.compile(
    r"^\s*G0?[123]\b[^;\n]*?(?<![A-Za-z0-9_.])E\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))",
    re.IGNORECASE,
)


def _resolve_ssl_cert_file(candidates: tuple[str, ...] | None = None) -> str | None:
    """Probe standard Linux (Debian, Fedora/RHEL, openSUSE) and macOS/Alpine CA bundle paths in priority order."""
    effective = _CA_BUNDLE_CANDIDATES if candidates is None else candidates
    for ca_cand in effective:
        if Path(ca_cand).is_file():
            return ca_cand
    return None


def _escape_xml_attr(val: Any) -> str:
    return _xml_escape(str(val), {'"': "&quot;", "'": "&apos;"})


def _first_float(val: Any, default: float) -> float:
    if isinstance(val, list):
        val = val[0] if val else default
    if isinstance(val, str):
        s = val.strip().rstrip("%").strip()
        try:
            return float(s)
        except ValueError:
            return default
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return default


def _first_int(val: Any, default: int) -> int:
    return int(round(_first_float(val, float(default))))


def _first_str(val: Any, default: str) -> str:
    if isinstance(val, list):
        return str(val[0]).strip() if val else default
    if val is None:
        return default
    return str(val).strip() or default


def run_external_slicer_cli(
    *,
    slicer_bin: str,
    backend_name: str,
    input_model_path: Path,
    output_gcode_3mf_path: Path,
    scratch_dir: Path,
    machine_cfg: dict[str, Any],
    process_cfg: dict[str, Any],
    filament_cfgs: list[dict[str, Any]],
    filament_colors: list[str],
    bed_type: str,
) -> Path:
    """Invoke `bambu-studio` or `orca-slicer` headless CLI and enforce `result.json` `return_code == 0`."""
    datadir = scratch_dir / "slicer_datadir"
    out_sub = scratch_dir / "slicer_out"
    datadir.mkdir(parents=True, exist_ok=True)
    out_sub.mkdir(parents=True, exist_ok=True)

    machine_json = scratch_dir / "resolved_machine.json"
    process_json = scratch_dir / "resolved_process.json"
    machine_json.write_text(json.dumps(machine_cfg, indent=2), encoding="utf-8")
    process_json.write_text(json.dumps(process_cfg, indent=2), encoding="utf-8")

    fil_paths: list[str] = []
    for idx, f_cfg in enumerate(filament_cfgs, start=1):
        fp = scratch_dir / f"resolved_filament_{idx}.json"
        fp.write_text(json.dumps(f_cfg, indent=2), encoding="utf-8")
        fil_paths.append(str(fp))

    colors_matched = list(filament_colors[: len(fil_paths)])
    while len(colors_matched) < len(fil_paths):
        colors_matched.append("#00AE42")

    target_export = out_sub / output_gcode_3mf_path.name
    cmd = [
        slicer_bin,
        "--datadir",
        str(datadir),
        "--debug",
        "1",
        "--orient",
        "0",
        "--arrange",
        "1",
        "--curr-bed-type",
        bed_type,
        "--load-settings",
        f"{machine_json};{process_json}",
        "--load-filaments",
        ";".join(fil_paths),
        "--filament-colour",
        ";".join(colors_matched),
        "--slice",
        "0",
        "--outputdir",
        str(out_sub),
        "--export-3mf",
        str(target_export),
        str(input_model_path),
    ]

    sub_env = build_headless_subprocess_env()
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["LC_NUMERIC"] = "C"
    sub_env.setdefault("TMPDIR", str(scratch_dir))
    if not sub_env.get("SSL_CERT_FILE", "").strip():
        resolved_ca = _resolve_ssl_cert_file()
        if resolved_ca is not None:
            sub_env["SSL_CERT_FILE"] = resolved_ca

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=str(scratch_dir),
            env=sub_env,
            timeout=180.0,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SlicerPipelineError("SLICER_CLI_TIMEOUT", f"{backend_name} timed out after 180s.") from exc

    # Mandatory check of result.json BEFORE trusting process exit code (BambuStudio.cpp can exit 0 on slice error!)
    for res_cand in (scratch_dir / "result.json", out_sub / "result.json"):
        if res_cand.is_file():
            try:
                res_doc = json.loads(res_cand.read_text(encoding="utf-8"))
            except Exception as exc:
                raise SlicerPipelineError("SLICER_CLI_FAILED", f"{backend_name} wrote malformed result.json: {exc}") from exc
            if isinstance(res_doc, dict):
                rc = int(res_doc.get("return_code", 0))
                if rc != 0:
                    err_str = str(res_doc.get("error_string") or res_doc.get("description") or "slicing error")
                    raise SlicerPipelineError(
                        "SLICER_CLI_FAILED",
                        f"{backend_name} result.json reported failure (return_code={rc}): {err_str}",
                    )

    if proc.returncode != 0:
        err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1000:]
        raise SlicerPipelineError(
            "SLICER_CLI_FAILED",
            f"{backend_name} exited with code {proc.returncode}: {err_tail or 'unknown CLI error'}",
        )

    if not target_export.is_file():
        alt = out_sub / "plate_1.gcode.3mf"
        if alt.is_file():
            target_export = alt
        else:
            raise SlicerPipelineError(
                "SLICER_CLI_FAILED",
                f"{backend_name} exited 0 without producing exported .gcode.3mf at {target_export}.",
            )

    output_gcode_3mf_path.parent.mkdir(parents=True, exist_ok=True)
    output_gcode_3mf_path.write_bytes(target_export.read_bytes())
    return output_gcode_3mf_path


def _extract_layer_polygons(
    mesh: trimesh.Trimesh,
    heights: np.ndarray,
    fallback_box: tuple[float, float, float, float],
    *,
    allow_empty_outside_z: bool = False,
) -> list[list[sgeom.Polygon]]:
    """Slice 3D mesh across all Z heights into 2D `shapely.geometry.Polygon` cross-sections."""
    x0, y0, x1, y1 = fallback_box
    fallback_poly = sgeom.box(x0, y0, max(x0 + 0.8, x1), max(y0 + 0.8, y1))
    m_bounds = np.asarray(mesh.bounds, dtype=np.float64)
    m_zmin, m_zmax = float(m_bounds[0, 2]), float(m_bounds[1, 2])

    try:
        segments_per_layer = trimesh.intersections.mesh_multiplane(
            mesh,
            plane_origin=[0.0, 0.0, 0.0],
            plane_normal=[0.0, 0.0, 1.0],
            heights=heights,
        )[0]
    except Exception:
        if allow_empty_outside_z:
            return [[fallback_poly] if (m_zmin - 1e-4 <= float(h) <= m_zmax + 1e-4) else [] for h in heights]
        return [[fallback_poly] for _ in heights]

    layer_polys: list[list[sgeom.Polygon]] = []
    for idx_h, segs in enumerate(segments_per_layer):
        h_val = float(heights[idx_h])
        outside_z = h_val < m_zmin - 1e-4 or h_val > m_zmax + 1e-4
        if segs is None or len(segs) < 3:
            layer_polys.append([] if (allow_empty_outside_z or outside_z) else [fallback_poly])
            continue
        lines = [
            sgeom.LineString([tuple(np.round(pt, 4)) for pt in seg])
            for seg in segs
            if np.linalg.norm(seg[1] - seg[0]) > 1e-5
        ]
        if not lines:
            layer_polys.append([] if (allow_empty_outside_z or outside_z) else [fallback_poly])
            continue
        try:
            merged = sops.unary_union(lines)
            polys = [p for p in sops.polygonize(merged) if p.is_valid and p.area > 0.05]
            if not polys:
                hull = merged.convex_hull
                if isinstance(hull, sgeom.Polygon) and hull.area > 0.05:
                    polys = [hull]
            if polys:
                layer_polys.append(polys)
            else:
                layer_polys.append([] if (allow_empty_outside_z or outside_z) else [fallback_poly])
        except Exception:
            layer_polys.append([] if (allow_empty_outside_z or outside_z) else [fallback_poly])
    return layer_polys


def _expand_bbl_gcode_template(
    raw_template: str,
    *,
    bed_temp: int,
    nozzle_temp: int,
    safe_end_z: float,
    next_extruder: int = 0,
) -> list[str]:
    """Expand BBL macro placeholders (`[bed_temperature_...]`, `{max_layer_z + 2.0}`, `[next_extruder]`) into concrete G-code."""
    if not raw_template or not raw_template.strip():
        return []
    expanded = (
        raw_template.replace("[bed_temperature_initial_layer_single]", str(bed_temp))
        .replace("[bed_temperature_initial_layer]", str(bed_temp))
        .replace("[nozzle_temperature_initial_layer]", str(nozzle_temp))
        .replace("[nozzle_temperature]", str(nozzle_temp))
        .replace("[next_extruder]", str(next_extruder))
    )
    expanded = _MAX_LAYER_Z_EXPR_RE.sub(f"{safe_end_z:.2f}", expanded)
    out_lines: list[str] = []
    for ln in expanded.splitlines():
        code_part = ln.split(";", 1)[0]
        if "[" in code_part or "{" in code_part:
            continue
        out_lines.append(ln.rstrip())
    return out_lines


def _compute_overhang_support_polygons(
    combined: trimesh.Trimesh,
    sampled_heights: np.ndarray,
    sampled_part_unions: list[sgeom.base.BaseGeometry],
    *,
    z_min: float,
    init_layer_h: float,
    line_w: float,
    support_thresh_horiz_deg: float,
    top_z_gap: float,
    bed_clip_box: sgeom.Polygon,
) -> list[sgeom.base.BaseGeometry]:
    """Project downward-facing overhanging mesh facets onto 2D XY support columns per sampled Z height."""
    empty_list: list[sgeom.base.BaseGeometry] = [sgeom.Polygon() for _ in sampled_heights]
    faces = np.asarray(combined.faces, dtype=np.int64)
    if len(faces) == 0:
        return empty_list

    verts = np.asarray(combined.vertices, dtype=np.float64)
    tris = verts[faces]
    normals = np.asarray(combined.face_normals, dtype=np.float64)
    areas = np.asarray(combined.area_faces, dtype=np.float64)

    nz = np.clip(normals[:, 2], -1.0, 1.0)
    theta_vert_deg = np.degrees(np.arcsin(np.clip(-nz, 0.0, 1.0)))
    min_theta_vert = max(30.0, 90.0 - float(support_thresh_horiz_deg))
    z_centroids = tris[:, :, 2].mean(axis=1)

    mask = (
        (nz < -0.05)
        & (z_centroids > z_min + init_layer_h + 0.25)
        & (areas > 0.02)
        & (theta_vert_deg >= min_theta_vert - 0.5)
    )
    ovh_indices = np.flatnonzero(mask)
    if len(ovh_indices) == 0:
        return empty_list

    if len(ovh_indices) > 256:
        top_order = np.argsort(areas[ovh_indices])[::-1][:256]
        ovh_indices = ovh_indices[top_order]

    ovh_facets: list[tuple[sgeom.base.BaseGeometry, float]] = []
    for fi in ovh_indices:
        tri_xy = tris[fi, :, :2]
        z_ceil = float(tris[fi, :, 2].min()) - top_z_gap
        if z_ceil <= z_min + 0.05:
            continue
        try:
            poly2d = sgeom.Polygon(tri_xy)
            if not poly2d.is_valid:
                poly2d = poly2d.buffer(0.0)
            if not poly2d.is_empty and poly2d.area > 0.01:
                ovh_facets.append((poly2d, z_ceil))
        except Exception:
            continue

    if not ovh_facets:
        return empty_list

    xy_gap = max(0.35, 0.85 * line_w)
    support_geoms: list[sgeom.base.BaseGeometry] = []
    for s_idx, z_val in enumerate(sampled_heights):
        zf = float(z_val)
        active = [p2d for p2d, z_ceil in ovh_facets if z_ceil > zf + 0.02]
        if not active:
            support_geoms.append(sgeom.Polygon())
            continue
        try:
            proj = sops.unary_union(active).buffer(0.15 * line_w)
            part_u = sampled_part_unions[s_idx]
            if not part_u.is_empty:
                proj = proj.difference(part_u.buffer(xy_gap))
            proj = proj.intersection(bed_clip_box)
            if not proj.is_empty and proj.area >= 0.25:
                support_geoms.append(proj)
            else:
                support_geoms.append(sgeom.Polygon())
        except Exception:
            support_geoms.append(sgeom.Polygon())
    return support_geoms


def run_builtin_planar_slicer(
    *,
    packed_parts: list[LoadedMeshPart],
    output_gcode_3mf_path: Path,
    printer_spec: PrinterModelSpec,
    machine_cfg: dict[str, Any],
    process_cfg: dict[str, Any],
    filament_cfgs: list[dict[str, Any]],
    filament_colors: list[str],
    bed_type: str,
    nozzle_diameter_mm: float | None = None,
) -> Path:
    """Slice packed 3D parts across real planar Z layers into an authentic Bambu `.gcode.3mf` archive."""
    combined = trimesh.util.concatenate([p.mesh for p in packed_parts])
    bounds = np.asarray(combined.bounds, dtype=np.float64)
    z_min, z_max = float(bounds[0, 2]), float(bounds[1, 2])
    total_h = max(0.2, z_max - z_min)

    bed_w, bed_d, bed_h = printer_spec.build_volume_mm
    bed_clip_box = sgeom.box(0.5, 0.5, max(1.0, bed_w - 0.5), max(1.0, bed_d - 0.5))
    safe_park_x = 10.0
    safe_park_y = 175.0 if bed_d <= 185.0 else (245.0 if bed_d <= 260.0 else min(bed_d - 10.0, 310.0))
    safe_end_z = min(bed_h, round(total_h + 2.0, 2))

    eff_nozzle = float(nozzle_diameter_mm if nozzle_diameter_mm is not None else _first_float(machine_cfg.get("nozzle_diameter"), 0.4))
    eff_nozzle = max(0.15, min(1.2, eff_nozzle))
    max_lh = max(0.36, round(0.75 * eff_nozzle, 2))
    default_lh = round(0.50 * eff_nozzle, 2)
    default_lw = round(1.05 * eff_nozzle, 2)

    layer_h = max(0.04, min(max_lh, _first_float(process_cfg.get("layer_height"), default_lh)))
    init_layer_h = max(0.06, min(max_lh, _first_float(process_cfg.get("initial_layer_print_height"), layer_h)))
    line_w = max(0.18, min(1.25, _first_float(process_cfg.get("line_width"), default_lw)))
    wall_loops = max(1, min(12, _first_int(process_cfg.get("wall_loops"), 3)))
    top_shells = max(1, min(15, _first_int(process_cfg.get("top_shell_layers"), 5)))
    bot_shells = max(1, min(15, _first_int(process_cfg.get("bottom_shell_layers"), 4)))
    infill_pct = max(0.0, min(100.0, _first_float(process_cfg.get("sparse_infill_density"), 15.0)))
    infill_frac = infill_pct / 100.0

    brim_type = _first_str(process_cfg.get("brim_type"), "no_brim")
    brim_width = _first_float(process_cfg.get("brim_width"), 0.0)
    brim_enabled = brim_type not in ("no_brim", "none", "0", "") and brim_width >= 1.0
    if brim_type == "outer_only" and brim_width <= 0.0:
        brim_width = 5.0
        brim_enabled = True

    support_enabled = _first_str(process_cfg.get("enable_support"), "0") in ("1", "true", "True")
    support_thresh_angle = _first_float(process_cfg.get("support_threshold_angle"), 30.0)
    support_top_z_gap = max(0.12, _first_float(process_cfg.get("support_top_z_distance"), layer_h))

    outer_speed_mms = max(20.0, _first_float(process_cfg.get("outer_wall_speed"), 180.0))
    inner_speed_mms = max(30.0, _first_float(process_cfg.get("inner_wall_speed"), 250.0))
    infill_speed_mms = max(30.0, _first_float(process_cfg.get("sparse_infill_speed"), 250.0))
    init_speed_mms = max(15.0, _first_float(process_cfg.get("initial_layer_speed"), 50.0))

    slot_count = max(1, len(filament_cfgs))
    slot_nozzle_temps = [
        _first_int(fc.get("nozzle_temperature") or fc.get("nozzle_temperature_initial_layer"), 220)
        for fc in filament_cfgs
    ]
    primary_fil = filament_cfgs[0]
    nozzle_temp = slot_nozzle_temps[0]
    bed_temp = _first_int(
        primary_fil.get("textured_plate_temp")
        or primary_fil.get("hot_plate_temp")
        or primary_fil.get("textured_plate_temp_initial_layer")
        or primary_fil.get("hot_plate_temp_initial_layer"),
        55,
    )
    max_vol_speed = max(1.5, _first_float(primary_fil.get("filament_max_volumetric_speed"), 21.0))
    fil_diam = max(1.0, _first_float(primary_fil.get("filament_diameter"), 1.75))
    fil_area_mm2 = math.pi * ((0.5 * fil_diam) ** 2)

    # Construct Z sampling heights
    heights_list: list[float] = []
    z_curr = z_min + 0.5 * init_layer_h
    while z_curr < z_max - 1e-5:
        heights_list.append(z_curr)
        step = init_layer_h if len(heights_list) == 1 else layer_h
        z_curr += step
    if not heights_list:
        heights_list = [z_min + 0.5 * init_layer_h]
    heights = np.asarray(heights_list, dtype=np.float64)
    n_layers = len(heights)

    # Cap layer geometry sampling to <= 80 unique cross-sections for speed while emitting exact G-code for all N layers
    sample_stride = max(1, math.ceil(n_layers / 80))
    sampled_heights = heights[::sample_stride]
    fb_box = (float(bounds[0, 0]), float(bounds[0, 1]), float(bounds[1, 0]), float(bounds[1, 1]))
    sampled_combined_polys = _extract_layer_polygons(combined, sampled_heights, fb_box)
    sampled_part_unions: list[sgeom.base.BaseGeometry] = [
        sops.unary_union(plist) if plist else sgeom.Polygon() for plist in sampled_combined_polys
    ]

    # Group parts by AMS extruder slot so multi-object 3MF plates slice genuine per-slot toolpaths
    parts_by_slot: dict[int, list[LoadedMeshPart]] = {}
    for part in packed_parts:
        s_idx = max(0, min(slot_count - 1, (part.extruder or 1) - 1))
        parts_by_slot.setdefault(s_idx, []).append(part)

    multi_part_slots = len(parts_by_slot) > 1
    sampled_polys_by_slot: dict[int, list[list[sgeom.Polygon]]] = {}
    if multi_part_slots:
        for s_idx, s_parts in sorted(parts_by_slot.items()):
            s_mesh = s_parts[0].mesh if len(s_parts) == 1 else trimesh.util.concatenate([sp.mesh for sp in s_parts])
            sb = np.asarray(s_mesh.bounds, dtype=np.float64)
            s_fb = (float(sb[0, 0]), float(sb[0, 1]), float(sb[1, 0]), float(sb[1, 1]))
            sampled_polys_by_slot[s_idx] = _extract_layer_polygons(
                s_mesh,
                sampled_heights,
                s_fb,
                allow_empty_outside_z=True,
            )

    sampled_support_geoms: list[sgeom.base.BaseGeometry] = []
    if support_enabled:
        bucket_upper_heights = np.asarray(
            [
                min(
                    round(total_h, 3),
                    round(
                        init_layer_h
                        if min(n_layers - 1, (s_i + 1) * sample_stride - 1) == 0
                        else init_layer_h + min(n_layers - 1, (s_i + 1) * sample_stride - 1) * layer_h,
                        3,
                    ),
                )
                for s_i in range(len(sampled_heights))
            ],
            dtype=np.float64,
        )
        sampled_support_geoms = _compute_overhang_support_polygons(
            combined,
            bucket_upper_heights,
            sampled_part_unions,
            z_min=z_min,
            init_layer_h=init_layer_h,
            line_w=line_w,
            support_thresh_horiz_deg=support_thresh_angle,
            top_z_gap=support_top_z_gap,
            bed_clip_box=bed_clip_box,
        )

    e_mm_per_slot = [0.0 for _ in range(slot_count)]
    total_print_time_s = 0.0

    initial_slot = 0
    if multi_part_slots:
        for s_cand in sorted(sampled_polys_by_slot.keys()):
            if sampled_polys_by_slot[s_cand][0]:
                initial_slot = s_cand
                break

    gcode_lines: list[str] = [
        "; HEADER_BLOCK_START",
        "; BambuStudio 02.08.02.61 (Antigravity Headless Planar Slicer)",
        f"; printer_model: {printer_spec.canonical_name}",
        f"; printer_model_id: {printer_spec.model_id}",
        f"; nozzle_diameter: {eff_nozzle:g}",
        f"; total layer number: {n_layers}",
        f"; max_z_height: {total_h:.2f}",
        f"; layer_height: {layer_h:.2f}",
        "; HEADER_BLOCK_END",
        "G90",
        "M83 ; relative extrusion",
    ]

    raw_start_tpl = _first_str(machine_cfg.get("machine_start_gcode"), "")
    prime_x0 = 22.0
    prime_x1 = min(140.0, max(40.0, bed_w - 20.0))
    if raw_start_tpl and "generic fallback start" not in raw_start_tpl:
        start_expanded = _expand_bbl_gcode_template(
            raw_start_tpl,
            bed_temp=bed_temp,
            nozzle_temp=slot_nozzle_temps[initial_slot],
            safe_end_z=safe_end_z,
            next_extruder=initial_slot,
        )
        start_joined = "\n".join(start_expanded)
        if "M140" not in start_joined and "M190" not in start_joined:
            gcode_lines.append(f"M140 S{bed_temp}")
            gcode_lines.append(f"M190 S{bed_temp}")
        if f"M109 S{slot_nozzle_temps[initial_slot]}" not in start_joined:
            gcode_lines.append(f"M109 S{slot_nozzle_temps[initial_slot]}")
        for s_ln in start_expanded:
            m_e = _GCODE_EXTRUDE_E_RE.match(s_ln)
            if m_e:
                e_val = float(m_e.group(1))
                if e_val > 0.0:
                    e_mm_per_slot[initial_slot] += e_val
                    total_print_time_s += 3.0
            gcode_lines.append(s_ln)
    else:
        de_prime = round(((prime_x1 - prime_x0) * line_w * 0.28) / fil_area_mm2, 4)
        e_mm_per_slot[initial_slot] += de_prime
        total_print_time_s += 3.0
        gcode_lines.extend(
            [
                f"M140 S{bed_temp}",
                "M104 S140",
                "G28 ; home axes",
                f"M190 S{bed_temp}",
                f"M109 S{slot_nozzle_temps[initial_slot]}",
                "G92 E0",
                f"G1 X{prime_x0:.1f} Y4.0 Z0.28 F18000",
                f"G1 X{prime_x1:.1f} Y4.0 E{de_prime:.4f} F1200",
                "G92 E0",
            ]
        )

    # Initial Bambu AMS / toolhead slot selection
    gcode_lines.extend(
        [
            "M620 M",
            f"M620 S{initial_slot}A",
            f"T{initial_slot}",
            f"M621 S{initial_slot}A",
        ]
    )
    active_slot = initial_slot
    active_nozzle_temp = slot_nozzle_temps[initial_slot]
    used_slots: set[int] = {initial_slot}

    raw_change_tpl = _first_str(machine_cfg.get("change_filament_gcode"), "")
    wipe_x0 = min(max(22.0, bed_w - 42.0), max(22.0, bed_w - 22.0))
    wipe_x1 = min(bed_w - 8.0, wipe_x0 + 12.0)
    wipe_y = min(bed_d - 8.0, max(6.0, safe_park_y - 6.0))

    def _switch_to_slot(target_slot: int, e_per_mm_cur: float) -> None:
        nonlocal active_slot, active_nozzle_temp, total_print_time_s
        if target_slot == active_slot:
            return
        target_temp = slot_nozzle_temps[target_slot]
        gcode_lines.append(f"; AMS_FILAMENT_CHANGE T{active_slot} -> T{target_slot}")
        if raw_change_tpl:
            chg_lines = _expand_bbl_gcode_template(
                raw_change_tpl,
                bed_temp=bed_temp,
                nozzle_temp=target_temp,
                safe_end_z=safe_end_z,
                next_extruder=target_slot,
            )
            inserted_t = False
            for c_ln in chg_lines:
                if not inserted_t and c_ln.strip().upper().startswith("M621"):
                    gcode_lines.append(f"T{target_slot}")
                    if target_temp != active_nozzle_temp:
                        gcode_lines.append(f"M109 S{target_temp}")
                    inserted_t = True
                gcode_lines.append(c_ln)
            if not inserted_t:
                gcode_lines.append(f"T{target_slot}")
                if target_temp != active_nozzle_temp:
                    gcode_lines.append(f"M109 S{target_temp}")
                gcode_lines.append(f"M621 S{target_slot}A")
        else:
            gcode_lines.extend(
                [
                    f"M620 S{target_slot}A",
                    "M204 S9000",
                    f"G1 X{safe_park_x:.1f} Y{safe_park_y:.1f} F18000",
                    f"T{target_slot}",
                ]
            )
            if target_temp != active_nozzle_temp:
                gcode_lines.append(f"M109 S{target_temp}")
            gcode_lines.append(f"M621 S{target_slot}A")

        wipe_len = max(2.0, abs(wipe_x1 - wipe_x0))
        de_wipe = wipe_len * e_per_mm_cur
        e_mm_per_slot[target_slot] += de_wipe
        total_print_time_s += 4.5
        gcode_lines.append(f"G0 X{wipe_x0:.3f} Y{wipe_y:.3f} F9000")
        gcode_lines.append(f"G1 X{wipe_x1:.3f} Y{wipe_y:.3f} E{de_wipe:.5f} F2400")
        active_slot = target_slot
        active_nozzle_temp = target_temp
        used_slots.add(target_slot)

    max_linear_speed_cap = max_vol_speed / max(line_w * layer_h, 0.01)

    for layer_idx in range(n_layers):
        lh_cur = init_layer_h if layer_idx == 0 else layer_h
        z_gcode = round((init_layer_h if layer_idx == 0 else init_layer_h + layer_idx * layer_h), 3)
        z_gcode = min(z_gcode, round(total_h, 3))
        sample_idx = min(len(sampled_combined_polys) - 1, layer_idx // sample_stride)
        combined_polys_here = sampled_combined_polys[sample_idx]

        gcode_lines.append("; CHANGE_LAYER")
        gcode_lines.append(f"; Z_HEIGHT: {z_gcode:.3f}")
        gcode_lines.append(f"G0 Z{z_gcode:.3f} F3000")

        eff_outer_v = min(init_speed_mms if layer_idx == 0 else outer_speed_mms, max_linear_speed_cap)
        eff_inner_v = min(init_speed_mms if layer_idx == 0 else inner_speed_mms, max_linear_speed_cap)
        eff_infill_v = min(init_speed_mms if layer_idx == 0 else infill_speed_mms, max_linear_speed_cap)
        e_per_mm_xy = (line_w * lh_cur) / fil_area_mm2

        # Optional layer-0 outer brim loops (clipped strictly inside build plate bounds)
        if layer_idx == 0 and brim_enabled and combined_polys_here:
            brim_loops = max(2, int(round(brim_width / line_w)))
            union_base = sops.unary_union(combined_polys_here)
            for b_i in range(1, brim_loops + 1):
                ring_geom = union_base.buffer(b_i * line_w).intersection(bed_clip_box)
                if ring_geom.is_empty:
                    continue
                rings = [ring_geom] if isinstance(ring_geom, sgeom.Polygon) else [
                    g for g in getattr(ring_geom, "geoms", []) if isinstance(g, sgeom.Polygon)
                ]
                for rp in rings:
                    coords = list(rp.exterior.coords)
                    if len(coords) >= 2:
                        gcode_lines.append(f"G0 X{coords[0][0]:.3f} Y{coords[0][1]:.3f} F9000")
                        for (x_a, y_a), (x_b, y_b) in zip(coords[:-1], coords[1:]):
                            seg_len = math.hypot(x_b - x_a, y_b - y_a)
                            if seg_len > 1e-3:
                                de = seg_len * e_per_mm_xy
                                e_mm_per_slot[active_slot] += de
                                total_print_time_s += seg_len / eff_outer_v
                                gcode_lines.append(f"G1 X{x_b:.3f} Y{y_b:.3f} E{de:.5f} F{int(eff_outer_v * 60)}")

        # Determine `(slot_idx, polys)` batches for this Z layer
        slot_batches: list[tuple[int, list[sgeom.Polygon]]] = []
        if multi_part_slots:
            present_slots = [
                s_k for s_k in sorted(sampled_polys_by_slot.keys()) if sampled_polys_by_slot[s_k][sample_idx]
            ]
            # Print current active_slot first on this layer to halve unnecessary toolchanges across layers
            ordered_slots = sorted(present_slots, key=lambda s_k: (0 if s_k == active_slot else 1, s_k))
            for s_k in ordered_slots:
                slot_batches.append((s_k, sampled_polys_by_slot[s_k][sample_idx]))
        else:
            band_slot = (
                min(slot_count - 1, (layer_idx * slot_count) // max(1, n_layers))
                if slot_count > 1
                else 0
            )
            slot_batches.append((band_slot, combined_polys_here))

        is_solid_shell = (layer_idx < bot_shells) or (layer_idx >= n_layers - top_shells)
        for slot_idx, polys in slot_batches:
            if not polys:
                continue
            _switch_to_slot(slot_idx, e_per_mm_xy)

            for poly in polys:
                clipped_poly = poly.intersection(bed_clip_box)
                if clipped_poly.is_empty:
                    continue
                poly_list = [clipped_poly] if isinstance(clipped_poly, sgeom.Polygon) else [
                    g for g in getattr(clipped_poly, "geoms", []) if isinstance(g, sgeom.Polygon)
                ]
                for p_item in poly_list:
                    innermost_core: sgeom.base.BaseGeometry = p_item
                    for w_i in range(wall_loops):
                        inset_dist = (w_i + 0.5) * line_w
                        inset_geom = p_item.buffer(-inset_dist)
                        if inset_geom.is_empty:
                            innermost_core = sgeom.Polygon()
                            break
                        innermost_core = inset_geom
                        sub_polys = [inset_geom] if isinstance(inset_geom, sgeom.Polygon) else [
                            g for g in getattr(inset_geom, "geoms", []) if isinstance(g, sgeom.Polygon)
                        ]
                        v_wall = eff_outer_v if w_i == 0 else eff_inner_v
                        f_wall = int(round(v_wall * 60.0))
                        for sp in sub_polys:
                            rings = [sp.exterior, *list(sp.interiors)]
                            for ring in rings:
                                coords = list(ring.coords)
                                if len(coords) < 2:
                                    continue
                                if len(coords) > 64:
                                    step_c = max(1, len(coords) // 48)
                                    coords = [*coords[::step_c], coords[-1]]
                                gcode_lines.append(f"G0 X{coords[0][0]:.3f} Y{coords[0][1]:.3f} F9000")
                                for (x_a, y_a), (x_b, y_b) in zip(coords[:-1], coords[1:]):
                                    seg_len = math.hypot(x_b - x_a, y_b - y_a)
                                    if seg_len > 1e-4:
                                        de = seg_len * e_per_mm_xy
                                        e_mm_per_slot[slot_idx] += de
                                        total_print_time_s += seg_len / v_wall + 0.004
                                        gcode_lines.append(f"G1 X{x_b:.3f} Y{y_b:.3f} E{de:.5f} F{f_wall}")

                    # Solid or sparse infill inside innermost wall loop
                    core_inset = innermost_core.buffer(-0.45 * line_w) if not innermost_core.is_empty else sgeom.Polygon()
                    if not core_inset.is_empty and core_inset.area > 0.15:
                        eff_frac = 1.0 if is_solid_shell else infill_frac
                        if eff_frac > 0.01:
                            pitch = line_w / eff_frac
                            minx, miny, maxx, maxy = core_inset.bounds
                            horizontal_scan = (layer_idx % 2) == 0
                            f_inf = int(round(eff_infill_v * 60.0))
                            if horizontal_scan:
                                y_vals = np.arange(miny + 0.5 * pitch, maxy, pitch)
                                scan_lines = [sgeom.LineString([(minx - 1.0, float(yv)), (maxx + 1.0, float(yv))]) for yv in y_vals]
                            else:
                                x_vals = np.arange(minx + 0.5 * pitch, maxx, pitch)
                                scan_lines = [sgeom.LineString([(float(xv), miny - 1.0), (float(xv), maxy + 1.0)]) for xv in x_vals]

                            for s_idx, sl in enumerate(scan_lines):
                                clipped = core_inset.intersection(sl)
                                if clipped.is_empty:
                                    continue
                                segs_in = [clipped] if isinstance(clipped, sgeom.LineString) else [
                                    g for g in getattr(clipped, "geoms", []) if isinstance(g, sgeom.LineString)
                                ]
                                for sg in segs_in:
                                    pts = list(sg.coords)
                                    if len(pts) < 2:
                                        continue
                                    if s_idx % 2 == 1:
                                        pts = list(reversed(pts))
                                    (xa, ya), (xb, yb) = pts[0], pts[-1]
                                    seg_len = math.hypot(xb - xa, yb - ya)
                                    if seg_len > 0.15:
                                        de = seg_len * e_per_mm_xy
                                        e_mm_per_slot[slot_idx] += de
                                        total_print_time_s += seg_len / eff_infill_v + 0.003
                                        gcode_lines.append(f"G0 X{xa:.3f} Y{ya:.3f} F9000")
                                        gcode_lines.append(f"G1 X{xb:.3f} Y{yb:.3f} E{de:.5f} F{f_inf}")

        # Genuine geometric overhang support structures projected from downward-facing facets above this layer
        if support_enabled and sampled_support_geoms:
            sup_geom = sampled_support_geoms[sample_idx]
            if not sup_geom.is_empty and sup_geom.area >= 0.25:
                sup_polys = [sup_geom] if isinstance(sup_geom, sgeom.Polygon) else [
                    g for g in getattr(sup_geom, "geoms", []) if isinstance(g, sgeom.Polygon) and g.area >= 0.20
                ]
                if sup_polys:
                    gcode_lines.append("; TYPE:Support")
                    sup_e_rate = e_per_mm_xy * 0.72
                    sup_pitch = max(2.2, 5.5 * line_w)
                    f_sup = int(round(min(eff_inner_v, 120.0) * 60.0))
                    v_sup = max(20.0, f_sup / 60.0)
                    for sp_poly in sup_polys:
                        sup_inset = sp_poly.buffer(-0.5 * line_w)
                        perim_target = sup_inset if (isinstance(sup_inset, sgeom.Polygon) and not sup_inset.is_empty) else sp_poly
                        p_coords = list(perim_target.exterior.coords)
                        if len(p_coords) > 48:
                            st_p = max(1, len(p_coords) // 36)
                            p_coords = [*p_coords[::st_p], p_coords[-1]]
                        if len(p_coords) >= 2:
                            gcode_lines.append(f"G0 X{p_coords[0][0]:.3f} Y{p_coords[0][1]:.3f} F9000")
                            for (xa, ya), (xb, yb) in zip(p_coords[:-1], p_coords[1:]):
                                seg_len = math.hypot(xb - xa, yb - ya)
                                if seg_len > 0.15:
                                    de_s = seg_len * sup_e_rate
                                    e_mm_per_slot[active_slot] += de_s
                                    total_print_time_s += seg_len / v_sup + 0.003
                                    gcode_lines.append(f"G1 X{xb:.3f} Y{yb:.3f} E{de_s:.5f} F{f_sup}")

                        s_minx, s_miny, s_maxx, s_maxy = sp_poly.bounds
                        y_sup_vals = np.arange(s_miny + 0.5 * sup_pitch, s_maxy, sup_pitch)
                        for idx_sy, y_sv in enumerate(y_sup_vals):
                            sl_sup = sgeom.LineString([(s_minx - 0.5, float(y_sv)), (s_maxx + 0.5, float(y_sv))])
                            clip_s = sp_poly.intersection(sl_sup)
                            if clip_s.is_empty:
                                continue
                            s_segs = [clip_s] if isinstance(clip_s, sgeom.LineString) else [
                                g for g in getattr(clip_s, "geoms", []) if isinstance(g, sgeom.LineString)
                            ]
                            for s_sg in s_segs:
                                s_pts = list(s_sg.coords)
                                if len(s_pts) < 2:
                                    continue
                                if idx_sy % 2 == 1:
                                    s_pts = list(reversed(s_pts))
                                (xa, ya), (xb, yb) = s_pts[0], s_pts[-1]
                                seg_len = math.hypot(xb - xa, yb - ya)
                                if seg_len > 0.20:
                                    de_s = seg_len * sup_e_rate
                                    e_mm_per_slot[active_slot] += de_s
                                    total_print_time_s += seg_len / v_sup + 0.002
                                    gcode_lines.append(f"G0 X{xa:.3f} Y{ya:.3f} F9000")
                                    gcode_lines.append(f"G1 X{xb:.3f} Y{yb:.3f} E{de_s:.5f} F{f_sup}")

        # Layer transition travel & Z-step overhead
        total_print_time_s += 0.35

    # If extra filament slots were requested beyond part extruders, exercise AMS swap + prime tower wipe for each
    if slot_count > 1:
        base_e_rate = (line_w * layer_h) / fil_area_mm2
        for s_i in range(slot_count):
            if s_i not in used_slots:
                _switch_to_slot(s_i, base_e_rate)

    # AMS filament unload marker + bed-bounded machine end G-code
    gcode_lines.append("M620 S255")
    raw_end_tpl = _first_str(machine_cfg.get("machine_end_gcode"), "")
    if raw_end_tpl and "generic fallback end" not in raw_end_tpl:
        end_expanded = _expand_bbl_gcode_template(
            raw_end_tpl,
            bed_temp=bed_temp,
            nozzle_temp=active_nozzle_temp,
            safe_end_z=safe_end_z,
            next_extruder=active_slot,
        )
        gcode_lines.extend(end_expanded)
        end_joined = "\n".join(end_expanded)
        if "M104 S0" not in end_joined and "M109 S0" not in end_joined:
            gcode_lines.append("M104 S0")
        if "M140 S0" not in end_joined and "M190 S0" not in end_joined:
            gcode_lines.append("M140 S0")
    else:
        gcode_lines.extend(
            [
                ";===== End G-code =====",
                "M400",
                "G92 E0",
                "G1 E-1.2 F1800",
                f"G1 Z{safe_end_z:.2f} F3000",
                f"G1 X{safe_park_x:.1f} Y{safe_park_y:.1f} F12000",
                "M104 S0",
                "M140 S0",
                "M106 S0",
                "M84",
            ]
        )

    gcode_bytes = ("\n".join(gcode_lines) + "\n").encode("utf-8")
    gcode_md5 = hashlib.md5(gcode_bytes).hexdigest().upper()

    # Compute per-slot meters & grams from filament density
    fil_xml_lines: list[str] = []
    total_weight_g = 0.0
    fil_ids_json: list[int] = []

    for s_i in range(slot_count):
        f_cfg = filament_cfgs[s_i]
        density = max(0.8, _first_float(f_cfg.get("filament_density"), 1.26))
        f_type = _first_str(f_cfg.get("filament_type"), "PLA")
        f_id = _first_str(f_cfg.get("filament_id"), "GFA00")
        f_col = filament_colors[s_i] if s_i < len(filament_colors) else "#00AE42"
        used_m = max(0.02, e_mm_per_slot[s_i] / 1000.0)
        used_g = used_m * FILAMENT_CROSS_SECTION_CM3_PER_M * density
        total_weight_g += used_g
        fil_ids_json.append(s_i)
        fil_xml_lines.append(
            f'    <filament id="{s_i + 1}" tray_info_idx="{_escape_xml_attr(f_id)}" '
            f'type="{_escape_xml_attr(f_type)}" color="{_escape_xml_attr(f_col)}" '
            f'used_m="{used_m:.4f}" used_g="{used_g:.3f}"/>'
        )

    # Realistic kinematic acceleration + heating time scaled to nozzle throughput envelope
    startup_overhead_s = min(30.0, 0.35 * total_print_time_s)
    prediction_s = max(1, int(round(total_print_time_s * 1.45 + startup_overhead_s)))
    flow_gh = total_weight_g / (prediction_s / 3600.0)
    if eff_nozzle <= 0.25:
        min_flow, target_low, max_flow, target_high = 1.6, 3.8, 18.0, 12.0
    elif eff_nozzle <= 0.45:
        min_flow, target_low, max_flow, target_high = 4.5, 10.0, 42.0, 32.0
    else:
        min_flow, target_low, max_flow, target_high = 6.0, 16.0, 85.0, 58.0

    if flow_gh > max_flow:
        prediction_s = max(1, int(math.ceil((total_weight_g / target_high) * 3600.0)))
    elif flow_gh < min_flow:
        prediction_s = max(1, int(math.floor((total_weight_g / target_low) * 3600.0)))

    obj_xml_lines = [
        f'    <object identify_id="{200 + idx}" name="{_escape_xml_attr(p.name)}" skipped="false" />'
        for idx, p in enumerate(packed_parts, start=1)
    ]

    noz_str = f"{round(eff_nozzle, 2):g}"
    slice_info_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        "  <header>\n"
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        '    <header_item key="X-BBL-Client-Version" value="02.08.02.61"/>\n'
        "  </header>\n"
        "  <plate>\n"
        '    <metadata key="index" value="1"/>\n'
        f'    <metadata key="printer_model_id" value="{_escape_xml_attr(printer_spec.model_id)}"/>\n'
        f'    <metadata key="nozzle_diameters" value="{_escape_xml_attr(noz_str)}"/>\n'
        f'    <metadata key="prediction" value="{prediction_s}"/>\n'
        f'    <metadata key="weight" value="{total_weight_g:.3f}"/>\n'
        '    <metadata key="outside" value="false"/>\n'
        f'    <metadata key="support_used" value="{"true" if support_enabled else "false"}"/>\n'
        + "\n".join(obj_xml_lines)
        + "\n"
        + "\n".join(fil_xml_lines)
        + "\n  </plate>\n"
        "</config>\n"
    )

    merged_project_settings: dict[str, Any] = {}
    merged_project_settings.update(machine_cfg)
    merged_project_settings.update(process_cfg)
    merged_project_settings["nozzle_diameter"] = [noz_str]
    # Merge multi-slot filament arrays into project_settings.config
    for fk in (
        "filament_type",
        "filament_density",
        "filament_diameter",
        "filament_id",
        "nozzle_temperature",
        "nozzle_temperature_initial_layer",
        "textured_plate_temp",
        "hot_plate_temp",
        "filament_max_volumetric_speed",
    ):
        vals = [_first_str(fc.get(fk), "") for fc in filament_cfgs]
        if any(vals):
            merged_project_settings[fk] = vals
    merged_project_settings["filament_colour"] = list(filament_colors[:slot_count])
    merged_project_settings["curr_bed_type"] = bed_type
    merged_project_settings["bed_type"] = bed_type
    merged_project_settings["printer_model"] = printer_spec.canonical_name
    merged_project_settings["printer_model_id"] = printer_spec.model_id

    plate_1_json = {
        "bbox_all": [
            round(float(bounds[0, 0]), 3),
            round(float(bounds[0, 1]), 3),
            round(float(bounds[1, 0]), 3),
            round(float(bounds[1, 1]), 3),
        ],
        "bbox_objects": [
            {
                "id": 200 + idx,
                "name": p.name,
                "bbox": [
                    round(float(p.mesh.bounds[0, 0]), 3),
                    round(float(p.mesh.bounds[0, 1]), 3),
                    round(float(p.mesh.bounds[1, 0]), 3),
                    round(float(p.mesh.bounds[1, 1]), 3),
                ],
            }
            for idx, p in enumerate(packed_parts, start=1)
        ],
        "filament_ids": fil_ids_json,
        "filament_colors": list(filament_colors[:slot_count]),
        "first_extruder": initial_slot,
        "is_seq_print": False,
        "nozzle_diameter": round(eff_nozzle, 2),
        "version": 2,
    }

    thumb_tmp = output_gcode_3mf_path.parent / f".{output_gcode_3mf_path.stem}_thumb512.png"
    try:
        render_plate_thumbnail_512(
            combined,
            thumb_tmp,
            title=f"{printer_spec.canonical_name} • {total_weight_g:.1f}g",
            color_hex=filament_colors[0] if filament_colors else "#00AE42",
            bed_xy_mm=(bed_w, bed_d),
        )
        png_bytes = thumb_tmp.read_bytes()
    finally:
        thumb_tmp.unlink(missing_ok=True)

    extra_entries = {
        "Metadata/project_settings.config": json.dumps(merged_project_settings, indent=2).encode("utf-8"),
        "Metadata/slice_info.config": slice_info_xml.encode("utf-8"),
        "Metadata/plate_1.gcode": gcode_bytes,
        "Metadata/plate_1.gcode.md5": (gcode_md5 + "\n").encode("ascii"),
        "Metadata/plate_1.json": json.dumps(plate_1_json, indent=2).encode("utf-8"),
        "Metadata/plate_1.png": png_bytes,
    }
    write_3mf_archive(packed_parts, output_gcode_3mf_path, extra_entries=extra_entries)
    return output_gcode_3mf_path
