"""Deterministic 10-point geometric & Bambu bed-fit printability QA gate, auto-orienter, and 2D plate packer."""

from __future__ import annotations

import math
from typing import Any

import manifold3d
import numpy as np
import trimesh

from ..models import PRINTABILITY_CHECK_IDS, PrintabilityCheckItem, PrintabilityReport, PrinterModelSpec
from .mesh_io import LoadedMeshPart


def _clean_mesh_in_place(mesh: trimesh.Trimesh) -> tuple[int, bool]:
    """Remove non-finite vertices, degenerate zero-area faces, duplicate faces, and unreferenced vertices."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    had_non_finite = not bool(np.all(np.isfinite(verts)))
    if had_non_finite:
        valid_v = np.all(np.isfinite(verts), axis=1)
        keep_f = valid_v[faces].all(axis=1)
        verts = np.where(np.isfinite(verts), verts, 0.0)
        faces = faces[keep_f]
        mesh.vertices = verts
        mesh.faces = faces

    initial_faces = int(len(mesh.faces))
    if len(mesh.faces) > 0:
        # Filter zero-area / collinear triangles (`area > 1e-12`) and duplicate faces
        v0 = mesh.vertices[mesh.faces[:, 0]]
        v1 = mesh.vertices[mesh.faces[:, 1]]
        v2 = mesh.vertices[mesh.faces[:, 2]]
        cross_norm = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
        non_degen = cross_norm > 2e-12
        if not np.all(non_degen):
            mesh.update_faces(non_degen)
        sorted_f = np.sort(mesh.faces, axis=1)
        _, unique_idx = np.unique(sorted_f, axis=0, return_index=True)
        if len(unique_idx) < len(mesh.faces):
            mask = np.zeros(len(mesh.faces), dtype=bool)
            mask[np.sort(unique_idx)] = True
            mesh.update_faces(mask)
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        mesh.remove_unreferenced_vertices()

    removed = max(0, initial_faces - int(len(mesh.faces)))
    return removed, had_non_finite


def _close_open_boundary_loops(mesh: trimesh.Trimesh) -> bool:
    """Close arbitrary N-sided open boundary edge loops via fan/centroid triangulation when fill_holes is insufficient."""
    if mesh.is_watertight or len(mesh.faces) < 3:
        return False

    edges = mesh.edges_sorted
    _, inverse, counts = np.unique(edges, axis=0, return_inverse=True, return_counts=True)
    boundary_mask = counts[inverse] == 1
    if not np.any(boundary_mask):
        return False

    # Do not cap completely open flat sheets / half-shells where boundary edges rival total interior edges
    if int(np.sum(boundary_mask)) > max(24, int(0.65 * len(edges))):
        return False

    directed_edges = mesh.edges[boundary_mask]
    adj: dict[int, list[int]] = {}
    for u, v in directed_edges.tolist():
        # Reverse directed edge to seal open hole with consistent outward orientation
        adj.setdefault(int(v), []).append(int(u))

    visited_edges: set[tuple[int, int]] = set()
    new_verts = list(np.asarray(mesh.vertices, dtype=np.float64))
    new_faces = list(np.asarray(mesh.faces, dtype=np.int64))
    added_any = False

    for start_u in list(adj.keys()):
        for next_v in adj.get(start_u, []):
            if (start_u, next_v) in visited_edges:
                continue
            loop = [start_u]
            curr = next_v
            visited_edges.add((start_u, next_v))
            steps = 0
            while curr != start_u and steps <= len(directed_edges) + 2:
                loop.append(curr)
                candidates = [nb for nb in adj.get(curr, []) if (curr, nb) not in visited_edges]
                if not candidates:
                    break
                nxt = candidates[0]
                visited_edges.add((curr, nxt))
                curr = nxt
                steps += 1
            if curr == start_u and len(loop) >= 3:
                if len(loop) == 3:
                    new_faces.append(np.array([loop[0], loop[1], loop[2]], dtype=np.int64))
                else:
                    pts = np.asarray([new_verts[i] for i in loop], dtype=np.float64)
                    c_idx = len(new_verts)
                    new_verts.append(pts.mean(axis=0))
                    for i in range(len(loop)):
                        new_faces.append(np.array([loop[i], loop[(i + 1) % len(loop)], c_idx], dtype=np.int64))
                added_any = True

    if added_any:
        mesh.vertices = np.asarray(new_verts, dtype=np.float64)
        mesh.faces = np.asarray(new_faces, dtype=np.int64)
        trimesh.repair.fix_winding(mesh)
        trimesh.repair.fix_normals(mesh)
    return added_any


def _repair_mesh_manifold(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, bool]:
    """Attempt multi-tier topological healing (`trimesh.repair` -> boundary loop sealing -> `manifold3d`)."""
    repaired = False
    was_ok = bool(mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0)
    if was_ok:
        return mesh, False

    work = mesh.copy()
    trimesh.repair.fix_winding(work)
    trimesh.repair.fix_normals(work)
    if not work.is_watertight:
        trimesh.repair.fill_holes(work)
        trimesh.repair.fix_winding(work)
        trimesh.repair.fix_normals(work)

    if not work.is_watertight:
        _close_open_boundary_loops(work)

    if work.is_watertight and work.volume < 0:
        work.invert()

    if not work.is_watertight and len(work.faces) >= 4:
        try:
            mf_mesh = manifold3d.Mesh(
                vert_properties=np.asarray(work.vertices, dtype=np.float32),
                tri_verts=np.asarray(work.faces, dtype=np.uint32),
            )
            if mf_mesh.merge():
                mf = manifold3d.Manifold(mf_mesh)
                if mf.num_tri() >= 4 and mf.volume() > 0:
                    out_m = mf.to_mesh()
                    cand = trimesh.Trimesh(
                        vertices=np.asarray(out_m.vert_properties[:, :3], dtype=np.float64),
                        faces=np.asarray(out_m.tri_verts, dtype=np.int64),
                        process=True,
                    )
                    if cand.is_watertight:
                        work = cand
        except Exception:
            pass

    if work.is_watertight and work.volume < 0:
        work.invert()

    now_ok = bool(work.is_watertight and work.is_winding_consistent and work.volume > 0)
    if now_ok and not was_ok:
        repaired = True
    return work, repaired


def _trimesh_to_manifold(mesh: trimesh.Trimesh) -> manifold3d.Manifold | None:
    if not mesh.is_watertight or len(mesh.faces) < 4:
        return None
    try:
        m = manifold3d.Mesh(
            vert_properties=np.asarray(mesh.vertices, dtype=np.float32),
            tri_verts=np.asarray(mesh.faces, dtype=np.uint32),
        )
        m.merge()
        mf = manifold3d.Manifold(m)
        return mf if mf.num_tri() >= 4 else None
    except Exception:
        return None


def _compute_pose_metrics(mesh: trimesh.Trimesh) -> tuple[float, float, float, float]:
    """Return `(bed_contact_mm2, steep_overhang_mm2, max_overhang_vert_deg, slenderness)` for `mesh`."""
    if len(mesh.faces) == 0:
        return 0.0, 0.0, 0.0, 0.0
    bounds = np.asarray(mesh.bounds, dtype=np.float64)
    z_min = float(bounds[0, 2])
    ext = np.maximum(bounds[1] - bounds[0], 1e-4)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    centroids = np.asarray(mesh.triangles_center, dtype=np.float64)

    zc = centroids[:, 2] - z_min
    nz = np.clip(normals[:, 2], -1.0, 1.0)

    bed_mask = (zc <= 0.20) & (nz <= -0.92)
    bed_area = float(np.sum(areas[bed_mask]))

    above_down_mask = (zc > 0.35) & (nz < -0.05) & (areas >= 0.05)
    if np.any(above_down_mask):
        theta_vert = np.degrees(np.arcsin(np.clip(-nz[above_down_mask], 0.0, 1.0)))
        max_theta = float(np.max(theta_vert))
        steep_area = float(np.sum(areas[above_down_mask][theta_vert > 55.0]))
    else:
        max_theta = 0.0
        steep_area = 0.0

    slenderness = float(ext[2] / max(min(float(ext[0]), float(ext[1])), 1e-3))
    return bed_area, steep_overhang_area if False else steep_area, max_theta, slenderness


def _rotation_aligning_normal_to_minus_z(normal: np.ndarray) -> np.ndarray:
    """Construct 4x4 rotation matrix mapping unit vector `normal` to `(0, 0, -1)`."""
    n = np.asarray(normal, dtype=np.float64)
    norm_len = float(np.linalg.norm(n))
    if norm_len < 1e-9:
        return np.eye(4, dtype=np.float64)
    n = n / norm_len
    target = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    dot = float(np.clip(np.dot(n, target), -1.0, 1.0))
    if dot > 0.999999:
        return np.eye(4, dtype=np.float64)
    if dot < -0.999999:
        # 180-degree flip around X axis maps (0, 0, +1) -> (0, 0, -1)
        mat = np.eye(4, dtype=np.float64)
        mat[1, 1] = -1.0
        mat[2, 2] = -1.0
        return mat
    axis = np.cross(n, target)
    axis = axis / float(np.linalg.norm(axis))
    angle = math.acos(dot)
    return trimesh.transformations.rotation_matrix(angle, axis)


def _minimal_xy_bbox_yaw_matrix(mesh: trimesh.Trimesh) -> np.ndarray:
    """Return 4x4 Z-rotation matrix aligning a mesh's XY footprint to its minimum-area axis-aligned bounding box."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(verts) < 3:
        return np.eye(4, dtype=np.float64)
    xy = verts[:, :2]
    x0_span = float(np.max(xy[:, 0]) - np.min(xy[:, 0]))
    y0_span = float(np.max(xy[:, 1]) - np.min(xy[:, 1]))
    area_0 = x0_span * y0_span
    if area_0 <= 1e-6:
        return np.eye(4, dtype=np.float64)

    candidate_angles = [np.linspace(0.0, 0.5 * math.pi, 181, dtype=np.float64)]
    edges = np.asarray(mesh.edges_unique, dtype=np.int64)
    if len(edges) > 0:
        dxy = xy[edges[:, 1]] - xy[edges[:, 0]]
        len2 = dxy[:, 0] ** 2 + dxy[:, 1] ** 2
        valid = len2 > 1e-6
        if np.any(valid):
            dxy_v = dxy[valid]
            len2_v = len2[valid]
            if len(len2_v) > 512:
                top_idx = np.argsort(len2_v)[-512:]
                dxy_v = dxy_v[top_idx]
            edge_thetas = np.mod(-np.arctan2(dxy_v[:, 1], dxy_v[:, 0]), 0.5 * math.pi)
            candidate_angles.append(edge_thetas)

    thetas = np.unique(np.concatenate(candidate_angles))
    cos_t = np.cos(thetas)[:, None]
    sin_t = np.sin(thetas)[:, None]
    # Subsample up to 4096 boundary/extreme vertices if high-poly for <0.5ms vectorized XY projection
    xy_eval = xy if len(xy) <= 4096 else xy[:: max(1, len(xy) // 4096)]
    rx = cos_t * xy_eval[:, 0][None, :] - sin_t * xy_eval[:, 1][None, :]
    ry = sin_t * xy_eval[:, 0][None, :] + cos_t * xy_eval[:, 1][None, :]
    areas = (np.max(rx, axis=1) - np.min(rx, axis=1)) * (np.max(ry, axis=1) - np.min(ry, axis=1))
    best_idx = int(np.argmin(areas))
    best_area = float(areas[best_idx])
    best_theta = float(thetas[best_idx])
    if best_area >= area_0 * 0.995 or abs(best_theta) < 1e-5:
        return np.eye(4, dtype=np.float64)
    return trimesh.transformations.rotation_matrix(best_theta, [0.0, 0.0, 1.0])


def _auto_orient_parts(parts: list[LoadedMeshPart], build_volume_mm: tuple[float, float, float]) -> bool:
    """Orient assembly onto flattest stable low-overhang base if current base is unstable (`< 25 mm²` or much worse)."""
    combined = trimesh.util.concatenate([p.mesh for p in parts])
    if len(combined.faces) < 4:
        return False

    orig_bed, orig_steep, _, orig_slender = _compute_pose_metrics(combined)
    orig_score = 2.2 * orig_bed - 2.5 * orig_steep - 18.0 * max(0.0, orig_slender - 2.5) + 5.0

    # If the part already has a solid flat base (>= 25 mm^2), reasonable slenderness, and far more base than overhang,
    # test candidates only if another orientation offers a dramatically better flat base.
    candidate_normals = [
        np.array([0.0, 0.0, 1.0]),   # 180 deg flip (top -> bottom)
        np.array([1.0, 0.0, 0.0]),
        np.array([-1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, -1.0, 0.0]),
    ]
    # Also include normals of the top 6 largest faces on the mesh
    order = np.argsort(combined.area_faces)[::-1][:6]
    for f_idx in order:
        candidate_normals.append(np.asarray(combined.face_normals[int(f_idx)], dtype=np.float64))

    best_tf = np.eye(4, dtype=np.float64)
    best_score = orig_score
    oriented = False
    bed_w, bed_d, bed_h = build_volume_mm

    for cand_n in candidate_normals:
        rot = _rotation_aligning_normal_to_minus_z(cand_n)
        if np.allclose(rot, np.eye(4), atol=1e-4):
            continue
        test_m = combined.copy()
        test_m.apply_transform(rot)
        b = np.asarray(test_m.bounds, dtype=np.float64)
        ext = b[1] - b[0]
        if ext[2] > bed_h + 1e-3:
            continue
        if max(ext[0], ext[1]) > max(bed_w, bed_d) * 1.42:
            continue
        c_bed, c_steep, _, c_slender = _compute_pose_metrics(test_m)
        if c_bed < 25.0 and c_bed <= orig_bed + 1.0:
            continue
        score = 2.2 * c_bed - 2.5 * c_steep - 18.0 * max(0.0, c_slender - 2.5)
        # Require meaningful improvement when original base was already >= 25 mm^2
        threshold = best_score + (40.0 if orig_bed >= 25.0 else 5.0)
        if score > threshold:
            best_score = score
            best_tf = rot
            oriented = True

    if oriented:
        posed = combined.copy()
        posed.apply_transform(best_tf)
        yaw_tf = _minimal_xy_bbox_yaw_matrix(posed)
        final_tf = yaw_tf @ best_tf
        for p in parts:
            p.mesh.apply_transform(final_tf)
    return oriented


def _estimate_min_wall_thickness_mm(mesh: trimesh.Trimesh) -> float:
    """Measure minimum wall/rib thickness via opposing-normal inward raycasts (excluding shared-vertex wedge edges)."""
    bounds = np.asarray(mesh.bounds, dtype=np.float64)
    ext = bounds[1] - bounds[0]
    min_bbox_dim = float(np.min(ext))
    if len(mesh.faces) < 4 or min_bbox_dim <= 1e-6:
        return max(0.0, min_bbox_dim)

    faces = np.asarray(mesh.faces, dtype=np.int64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    centroids = np.asarray(mesh.triangles_center, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)

    valid_idx = np.where(areas > 1e-6)[0]
    if len(valid_idx) == 0:
        return min_bbox_dim

    # Sample up to 240 faces across area ranks so thin vertical ribs on a wide plaque are always sampled
    if len(valid_idx) <= 240:
        sample_idx = valid_idx
    else:
        by_area = valid_idx[np.argsort(areas[valid_idx])]
        # Combine small/medium rib faces + largest structural faces + uniform stride
        small_mid = by_area[:120]
        large = by_area[-60:]
        uniform = valid_idx[:: max(1, len(valid_idx) // 60)][:60]
        sample_idx = np.unique(np.concatenate([small_mid, large, uniform]))

    ray_origins = centroids[sample_idx] - normals[sample_idx] * 1e-4
    ray_dirs = -normals[sample_idx]

    thickness_samples: list[float] = []
    try:
        locs, idx_ray, idx_tri = mesh.ray.intersects_location(
            ray_origins=ray_origins,
            ray_directions=ray_dirs,
            multiple_hits=True,
        )
        if len(locs) > 0:
            best_per_ray: dict[int, float] = {}
            for hit_pt, r_i, hit_f in zip(locs, idx_ray.tolist(), idx_tri.tolist()):
                src_f = int(sample_idx[r_i])
                if hit_f == src_f:
                    continue
                # Skip adjacent faces sharing a vertex (eliminates sharp chamfer/pyramid corner false positives)
                s_verts = faces[src_f]
                h_verts = faces[hit_f]
                if (
                    s_verts[0] == h_verts[0]
                    or s_verts[0] == h_verts[1]
                    or s_verts[0] == h_verts[2]
                    or s_verts[1] == h_verts[0]
                    or s_verts[1] == h_verts[1]
                    or s_verts[1] == h_verts[2]
                    or s_verts[2] == h_verts[0]
                    or s_verts[2] == h_verts[1]
                    or s_verts[2] == h_verts[2]
                ):
                    continue
                # Opposing wall normal check
                if float(np.dot(normals[src_f], normals[hit_f])) > -0.25:
                    continue
                dist = float(np.linalg.norm(hit_pt - centroids[src_f]))
                if dist > 1e-4:
                    prev = best_per_ray.get(r_i)
                    if prev is None or dist < prev:
                        best_per_ray[r_i] = dist
            thickness_samples.extend(best_per_ray.values())
    except Exception:
        return round(min_bbox_dim, 4)

    if not thickness_samples:
        return round(min_bbox_dim, 4)

    arr = np.sort(np.asarray(thickness_samples, dtype=np.float64))
    # Robust 5th-percentile minimum across opposing wall hits
    q_idx = max(0, min(len(arr) - 1, int(0.05 * len(arr))))
    return round(float(min(arr[q_idx], min_bbox_dim if min_bbox_dim < 0.30 else arr[q_idx])), 4)


def _rects_overlap(
    ax0: float,
    ay0: float,
    ax1: float,
    ay1: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> bool:
    return not (ax1 <= bx0 + 1e-6 or bx1 <= ax0 + 1e-6 or ay1 <= by0 + 1e-6 or by1 <= ay0 + 1e-6)


def pack_parts_on_plate(
    template_parts: list[LoadedMeshPart],
    *,
    quantity: int,
    printer_spec: PrinterModelSpec,
    spacing_mm: float = 5.0,
) -> tuple[list[LoadedMeshPart], bool, str]:
    """Arrange `quantity` copies of `template_parts` inside `printer_spec.build_volume_mm` avoiding exclude zones."""
    bed_w, bed_d, bed_h = printer_spec.build_volume_mm
    exclude_zones = printer_spec.bed_exclude_zones_mm

    combined = trimesh.util.concatenate([p.mesh for p in template_parts])
    b0 = np.asarray(combined.bounds, dtype=np.float64)
    ext = b0[1] - b0[0]

    # Align template group so min(X, Y, Z) = (0, 0, 0)
    shift_origin = -b0[0]
    norm_templates: list[LoadedMeshPart] = []
    for tp in template_parts:
        mc = tp.mesh.copy()
        mc.apply_translation(shift_origin)
        norm_templates.append(LoadedMeshPart(name=tp.name, mesh=mc, object_id=tp.object_id, extruder=tp.extruder, color_hex=tp.color_hex))

    if float(ext[2]) > bed_h + 1e-4:
        return (
            norm_templates,
            False,
            f"Part height {ext[2]:.2f} mm exceeds {printer_spec.canonical_name} max Z height {bed_h:.1f} mm.",
        )

    # Test XY rotations (0 deg, 90 deg, and 45 deg diagonal for single long bars if needed)
    candidate_angles = [0.0, 90.0] if quantity > 1 else [0.0, 90.0, 45.0]
    chosen_templates = norm_templates
    part_w, part_d = float(ext[0]), float(ext[1])
    fits_single = False

    for ang_deg in candidate_angles:
        if ang_deg == 0.0:
            rot_parts = norm_templates
        else:
            rot_mat = trimesh.transformations.rotation_matrix(math.radians(ang_deg), [0.0, 0.0, 1.0])
            tmp_parts = []
            for tp in norm_templates:
                rm = tp.mesh.copy()
                rm.apply_transform(rot_mat)
                tmp_parts.append(LoadedMeshPart(name=tp.name, mesh=rm, object_id=tp.object_id, extruder=tp.extruder, color_hex=tp.color_hex))
            comb_r = trimesh.util.concatenate([p.mesh for p in tmp_parts])
            br = np.asarray(comb_r.bounds, dtype=np.float64)
            for tp in tmp_parts:
                tp.mesh.apply_translation(-br[0])
            rot_parts = tmp_parts

        comb_chk = trimesh.util.concatenate([p.mesh for p in rot_parts])
        bc = np.asarray(comb_chk.bounds, dtype=np.float64)
        cw, cd = float(bc[1, 0] - bc[0, 0]), float(bc[1, 1] - bc[0, 1])
        if cw <= bed_w + 1e-4 and cd <= bed_d + 1e-4:
            chosen_templates = rot_parts
            part_w, part_d = cw, cd
            fits_single = True
            break

    if not fits_single:
        return (
            norm_templates,
            False,
            f"Single part XY footprint ({ext[0]:.2f} x {ext[1]:.2f} mm) exceeds {printer_spec.canonical_name} "
            f"bed ({bed_w:.0f} x {bed_d:.0f} mm).",
        )

    # Shelf-pack `quantity` copies on [margin .. bed_w - margin] x [margin .. bed_d - margin] avoiding exclude zones
    margin = 2.0 if (part_w + 4.0 <= bed_w and part_d + 4.0 <= bed_d) else 0.0
    placements_xy: list[tuple[float, float]] = []

    # First try centered grid layout around bed center (128, 128)
    cols = max(1, min(quantity, int(max(1, math.floor((bed_w - 2 * margin + spacing_mm) / max(part_w + spacing_mm, 1e-3))))))
    rows = int(math.ceil(quantity / cols))
    grid_w = cols * part_w + max(0, cols - 1) * spacing_mm
    grid_d = rows * part_d + max(0, rows - 1) * spacing_mm

    def _grid_valid(ox: float, oy: float) -> list[tuple[float, float]] | None:
        if ox < margin - 1e-5 or oy < margin - 1e-5:
            return None
        if ox + grid_w > bed_w - margin + 1e-5 or oy + grid_d > bed_d - margin + 1e-5:
            return None
        coords: list[tuple[float, float]] = []
        for idx in range(quantity):
            r, c = divmod(idx, cols)
            px = ox + c * (part_w + spacing_mm)
            py = oy + r * (part_d + spacing_mm)
            for ex0, ey0, ex1, ey1 in exclude_zones:
                if _rects_overlap(px, py, px + part_w, py + part_d, ex0, ey0, ex1, ey1):
                    return None
            coords.append((px, py))
        return coords

    center_ox = 0.5 * (bed_w - grid_w)
    center_oy = 0.5 * (bed_d - grid_d)
    centered_coords = _grid_valid(center_ox, center_oy)
    if centered_coords is not None:
        placements_xy = centered_coords
    else:
        # Shifted shelf search avoiding front-left cutter exclude zones
        y_cursor = margin
        while y_cursor + part_d <= bed_d - margin + 1e-5 and len(placements_xy) < quantity:
            x_cursor = margin
            while x_cursor + part_w <= bed_w - margin + 1e-5 and len(placements_xy) < quantity:
                blocked_x_end: float | None = None
                for ex0, ey0, ex1, ey1 in exclude_zones:
                    if _rects_overlap(x_cursor, y_cursor, x_cursor + part_w, y_cursor + part_d, ex0, ey0, ex1, ey1):
                        blocked_x_end = max(blocked_x_end or 0.0, ex1 + 1.0)
                if blocked_x_end is not None:
                    x_cursor = blocked_x_end
                    continue
                placements_xy.append((x_cursor, y_cursor))
                x_cursor += part_w + spacing_mm
            y_cursor += part_d + spacing_mm

    if len(placements_xy) < quantity:
        # Unplaced fallback: still return 1 template copy at plate center for diagnostic rendering, with passed=False
        cx = max(0.0, 0.5 * (bed_w - part_w))
        cy = max(0.0, 0.5 * (bed_d - part_d))
        fallback_parts: list[LoadedMeshPart] = []
        for tp in chosen_templates:
            mc = tp.mesh.copy()
            mc.apply_translation([cx, cy, 0.0])
            fallback_parts.append(LoadedMeshPart(name=tp.name, mesh=mc, object_id=tp.object_id, extruder=tp.extruder, color_hex=tp.color_hex))
        return (
            fallback_parts,
            False,
            f"Requested quantity={quantity} of ({part_w:.1f} x {part_d:.1f} mm) overflows single "
            f"{printer_spec.canonical_name} plate ({bed_w:.0f} x {bed_d:.0f} mm; max fit={len(placements_xy)}).",
        )

    packed_parts: list[LoadedMeshPart] = []
    obj_counter = 1
    for copy_idx, (px, py) in enumerate(placements_xy, start=1):
        for tp in chosen_templates:
            mc = tp.mesh.copy()
            mc.apply_translation([px, py, 0.0])
            suffix = f"_copy{copy_idx}" if quantity > 1 else ""
            packed_parts.append(
                LoadedMeshPart(
                    name=f"{tp.name}{suffix}",
                    mesh=mc,
                    object_id=obj_counter,
                    extruder=tp.extruder,
                    color_hex=tp.color_hex,
                )
            )
            obj_counter += 1

    return (
        packed_parts,
        True,
        f"Packed quantity={quantity} cleanly inside {printer_spec.canonical_name} ({bed_w:.0f}x{bed_d:.0f}x{bed_h:.0f} mm).",
    )


def run_10_point_printability_gate(
    raw_parts: list[LoadedMeshPart],
    *,
    source_format: str,
    three_mf_meta: dict[str, Any] | None,
    printer_spec: PrinterModelSpec,
    quantity: int = 1,
    auto_orient: bool = True,
    auto_repair: bool = True,
    gltf_scaled_from_meters: bool = False,
) -> tuple[list[LoadedMeshPart], PrintabilityReport, bool, bool]:
    """Execute the deterministic 10-point geometric & Bambu bed-fit QA gate (`PRINTABILITY_CHECK_IDS`)."""
    meta = three_mf_meta or {}
    total_removed_degen = 0
    had_non_finite_any = False
    for p in raw_parts:
        rem, had_nf = _clean_mesh_in_place(p.mesh)
        total_removed_degen += rem
        had_non_finite_any = had_non_finite_any or had_nf

    total_faces_initial = sum(int(len(p.mesh.faces)) for p in raw_parts)
    check1_passed = total_faces_initial >= 4 and not had_non_finite_any
    check1 = PrintabilityCheckItem(
        check_id="non_empty_clean",
        name="Non-Empty & Degenerate Face Cleanup",
        passed=check1_passed,
        value={"faces": total_faces_initial, "degenerate_removed": total_removed_degen},
        threshold=">= 4 valid triangles, 0 NaN/Inf vertices",
        remediation_applied=f"removed_{total_removed_degen}_degenerate_faces" if total_removed_degen > 0 else None,
        message=(
            f"Cleaned mesh ({total_faces_initial} faces, {total_removed_degen} degenerate faces removed)."
            if check1_passed
            else "Mesh has fewer than 4 valid triangles or contained non-finite coordinates."
        ),
    )

    # Check 2: 2-Manifold & Watertight Topology
    any_repaired = False
    if auto_repair:
        for idx, p in enumerate(raw_parts):
            healed, rep = _repair_mesh_manifold(p.mesh)
            if rep:
                raw_parts[idx].mesh = healed
                any_repaired = True

    all_watertight = all(bool(p.mesh.is_watertight) for p in raw_parts) and total_faces_initial >= 4
    all_winding = all(bool(p.mesh.is_winding_consistent) for p in raw_parts) and total_faces_initial >= 4
    check2_passed = all_watertight and all_winding
    check2 = PrintabilityCheckItem(
        check_id="manifold_watertight",
        name="2-Manifold & Watertight Topology",
        passed=check2_passed,
        value={"watertight": all_watertight, "winding_consistent": all_winding},
        threshold="watertight == True and is_winding_consistent == True",
        remediation_applied="auto_healed_manifold" if any_repaired else None,
        message=(
            "All mesh shells are closed 2-manifold solids."
            if check2_passed
            else "Open non-manifold edges detected (enable auto_repair=True or seal open surfaces in CAD)."
        ),
    )

    # Check 3: Positive Signed Enclosed Volume
    signed_volumes: list[float] = []
    inverted_fixed = False
    for p in raw_parts:
        if p.mesh.is_watertight:
            sv = float(p.mesh.volume)
            if sv < 0 and auto_repair:
                p.mesh.invert()
                sv = float(p.mesh.volume)
                inverted_fixed = True
                any_repaired = True
            signed_volumes.append(sv)
        else:
            b = np.asarray(p.mesh.bounds, dtype=np.float64)
            signed_volumes.append(0.0 if len(p.mesh.faces) == 0 else -1.0)

    single_volume_mm3 = sum(max(0.0, v) for v in signed_volumes)
    check3_passed = all_watertight and all(v > 1e-6 for v in signed_volumes) and single_volume_mm3 > 1e-5
    check3 = PrintabilityCheckItem(
        check_id="positive_volume",
        name="Positive Signed Enclosed Volume",
        passed=check3_passed,
        value=round(single_volume_mm3, 4),
        threshold="> 0.0 mm^3 enclosed positive volume",
        remediation_applied="inverted_negative_shell_winding" if inverted_fixed else None,
        message=(
            f"Positive enclosed solid volume: {single_volume_mm3:.2f} mm^3."
            if check3_passed
            else "Mesh does not enclose a positive solid volume."
        ),
    )

    # Auto-orient before bed-fit, adhesion, and overhang evaluation
    was_auto_oriented = False
    if auto_orient and total_faces_initial >= 4:
        was_auto_oriented = _auto_orient_parts(raw_parts, printer_spec.build_volume_mm)

    # Translate single-copy assembly to z_min = 0.0
    comb_single = trimesh.util.concatenate([p.mesh for p in raw_parts])
    b_single = np.asarray(comb_single.bounds, dtype=np.float64)
    for p in raw_parts:
        p.mesh.apply_translation([0.0, 0.0, -float(b_single[0, 2])])
    comb_single = trimesh.util.concatenate([p.mesh for p in raw_parts])
    b_single = np.asarray(comb_single.bounds, dtype=np.float64)
    single_ext = b_single[1] - b_single[0]

    # Check 4: Unit & Scale Sanity Audit
    max_single_dim = float(np.max(single_ext))
    unit_scale_suspect = max_single_dim < 2.0 and not gltf_scaled_from_meters
    check4_passed = not unit_scale_suspect
    check4 = PrintabilityCheckItem(
        check_id="unit_scale_sanity",
        name="Unit & Scale Sanity Audit (mm vs m/inch)",
        passed=check4_passed,
        value=round(max_single_dim, 4),
        threshold="max(bbox_mm) >= 2.0 mm",
        remediation_applied="auto_scaled_gltf_meters_to_mm_x1000" if gltf_scaled_from_meters else None,
        message=(
            "Dimensions are plausible millimeter coordinates."
            if check4_passed
            else f"Max extent is {max_single_dim:.4f} mm (< 2.0 mm): likely a 1000x meter-to-mm export trap!"
        ),
    )

    # Check 9 (evaluated on single-copy multi-part assembly before N-copy cloning): Assembly Clearance
    max_overlap_mm3 = 0.0
    colliding_pair = ""
    if len(raw_parts) >= 2:
        manifolds = [_trimesh_to_manifold(p.mesh) for p in raw_parts]
        bounds_list = [np.asarray(p.mesh.bounds, dtype=np.float64) for p in raw_parts]
        for i in range(len(raw_parts)):
            for j in range(i + 1, len(raw_parts)):
                bi, bj = bounds_list[i], bounds_list[j]
                if np.any(bi[1] <= bj[0] + 1e-4) or np.any(bj[1] <= bi[0] + 1e-4):
                    continue
                mfi, mfj = manifolds[i], manifolds[j]
                if mfi is not None and mfj is not None:
                    inter_vol = float((mfi ^ mfj).volume())
                    if inter_vol > max_overlap_mm3:
                        max_overlap_mm3 = inter_vol
                        colliding_pair = f"{raw_parts[i].name} <-> {raw_parts[j].name}"

    check9_passed = max_overlap_mm3 <= 0.05
    check9 = PrintabilityCheckItem(
        check_id="assembly_clearance",
        name="Multi-Body Assembly Interference & Clearance",
        passed=check9_passed,
        value=round(max_overlap_mm3, 4),
        threshold="boolean overlap <= 0.05 mm^3",
        remediation_applied=None,
        message=(
            "Zero unintended solid interference between assembly parts."
            if check9_passed
            else f"Solid collision detected ({max_overlap_mm3:.2f} mm^3) between {colliding_pair}."
        ),
    )

    # Check 10: Multi-Color 3MF Extruder Index Integrity
    raw_ext_tokens: dict[int, str] = meta.get("raw_extruder_tokens") or {}
    invalid_extruders: list[str] = []
    for oid, tok in raw_ext_tokens.items():
        if not tok.lstrip("-").isdigit():
            invalid_extruders.append(f"obj {oid}: {tok!r}")
        else:
            val = int(tok)
            if val < 1 or val > 8:
                invalid_extruders.append(f"obj {oid}: extruder={val}")
    for p in raw_parts:
        if p.extruder is not None and (p.extruder < 1 or p.extruder > 8):
            invalid_extruders.append(f"{p.name}: extruder={p.extruder}")

    check10_passed = len(invalid_extruders) == 0
    check10 = PrintabilityCheckItem(
        check_id="multicolor_3mf_extruders",
        name="Multi-Color 3MF AMS Extruder Slot Tags",
        passed=check10_passed,
        value=sorted({p.extruder or 1 for p in raw_parts}),
        threshold="1 <= extruder <= 8",
        remediation_applied=None,
        message=(
            "All 3MF object extruder slot assignments are within 1..8."
            if check10_passed
            else f"Out-of-range 3MF extruder slot tag(s): {', '.join(invalid_extruders)}."
        ),
    )

    # Check 5: Build Envelope Fit & Multi-Copy 2D Plate Packing
    packed_parts, fit_ok, fit_msg = pack_parts_on_plate(
        raw_parts,
        quantity=quantity,
        printer_spec=printer_spec,
        spacing_mm=5.0,
    )
    check5 = PrintabilityCheckItem(
        check_id="build_envelope_fit",
        name=f"{printer_spec.canonical_name} Build Envelope & Exclusion Zone Fit",
        passed=fit_ok,
        value={"quantity": quantity, "printer_build_volume_mm": list(printer_spec.build_volume_mm)},
        threshold=f"fits {printer_spec.build_volume_mm[0]:.0f}x{printer_spec.build_volume_mm[1]:.0f}x{printer_spec.build_volume_mm[2]:.0f} mm & exclude zones",
        remediation_applied="packed_2d_plate" if (fit_ok and quantity > 1) else None,
        message=fit_msg,
    )

    comb_packed = trimesh.util.concatenate([p.mesh for p in packed_parts])
    b_packed = np.asarray(comb_packed.bounds, dtype=np.float64)
    packed_ext = (b_packed[1] - b_packed[0]).tolist()

    # Check 6: Flat Bottom & Bed Adhesion Stability
    single_bed_area, single_steep_area, max_overhang_vert_deg, slenderness = _compute_pose_metrics(comb_single)
    total_bed_area = single_bed_area * (quantity if fit_ok else 1)
    recommended_brim = (slenderness > 3.0) or (single_bed_area < 150.0)
    check6_passed = single_bed_area >= 25.0
    check6 = PrintabilityCheckItem(
        check_id="bed_adhesion_stability",
        name="Flat Bed Contact & Slenderness Stability",
        passed=check6_passed,
        value={"bed_contact_area_mm2": round(total_bed_area, 2), "slenderness_ratio": round(slenderness, 3)},
        threshold="bed_contact_area >= 25.0 mm^2 per part",
        remediation_applied="auto_oriented_flat_base" if was_auto_oriented else ("recommend_outer_brim" if recommended_brim else None),
        message=(
            f"Bed contact {total_bed_area:.1f} mm^2 (slenderness {slenderness:.2f}; brim={'recommended' if recommended_brim else 'not required'})."
            if check6_passed
            else f"Insufficient flat bed contact ({single_bed_area:.2f} mm^2 < 25.0 mm^2)."
        ),
    )

    # Check 7: Overhang & Bridge Analysis (Dual Convention)
    total_area_single = max(float(comb_single.area), 1e-6)
    overhang_ratio = float(single_steep_area / total_area_single)
    # Count disconnected floating components above Z=0.5 mm
    floating_islands = 0
    try:
        for comp in comb_single.split(only_watertight=False):
            if float(comp.bounds[0, 2]) > float(b_single[0, 2]) + 0.5:
                floating_islands += 1
    except Exception:
        floating_islands = 0

    recommended_supports = (single_steep_area >= 12.0) or (overhang_ratio > 0.03) or (floating_islands > 0)
    bambu_horiz_thresh = round(max(0.0, 90.0 - max_overhang_vert_deg), 1)
    check7 = PrintabilityCheckItem(
        check_id="overhang_and_bridges",
        name="Overhang, Bridge & Floating Island Analysis",
        passed=True,
        value={
            "max_overhang_vert_deg": round(max_overhang_vert_deg, 2),
            "bambu_horiz_deg": bambu_horiz_thresh,
            "overhang_area_ratio": round(overhang_ratio, 4),
            "floating_islands": floating_islands,
        },
        threshold="supports auto-enabled when overhang > 55 deg from vertical or floating islands > 0",
        remediation_applied="recommend_auto_supports" if recommended_supports else None,
        message=(
            f"Max overhang {max_overhang_vert_deg:.1f} deg from vertical "
            f"(supports={'recommended' if recommended_supports else 'not needed'})."
        ),
    )

    # Check 8: Minimum Wall Thickness vs 0.4 mm Nozzle
    min_wall_mm = _estimate_min_wall_thickness_mm(comb_single)
    recommended_arachne = 0.30 <= min_wall_mm < 0.80
    check8_passed = min_wall_mm >= 0.30
    check8 = PrintabilityCheckItem(
        check_id="min_wall_thickness",
        name="Minimum Wall & Rib Thickness vs 0.4mm Nozzle",
        passed=check8_passed,
        value=round(min_wall_mm, 4),
        threshold=">= 0.30 mm (>= 0.80 mm standard; 0.30-0.80 mm enables Arachne)",
        remediation_applied="recommend_arachne_walls" if recommended_arachne else None,
        message=(
            f"Minimum wall thickness {min_wall_mm:.2f} mm (Arachne={'recommended' if recommended_arachne else 'optional'})."
            if check8_passed
            else f"Wafer-thin wall {min_wall_mm:.3f} mm (< 0.30 mm minimum 0.4 mm nozzle bead width)."
        ),
    )

    ordered_map = {
        c.check_id: c
        for c in (check1, check2, check3, check4, check5, check6, check7, check8, check9, check10)
    }
    ordered_checks = [ordered_map[cid] for cid in PRINTABILITY_CHECK_IDS]
    overall_passed = all(c.passed for c in ordered_checks)

    report = PrintabilityReport(
        passed=overall_passed,
        watertight=all_watertight,
        is_winding_consistent=all_winding,
        volume_mm3=round(single_volume_mm3 * (quantity if fit_ok else 1), 4),
        bbox_mm=(round(float(packed_ext[0]), 4), round(float(packed_ext[1]), 4), round(float(packed_ext[2]), 4)),
        bed_contact_area_mm2=round(total_bed_area, 3),
        slenderness_ratio=round(slenderness, 4),
        overhang_area_ratio=round(overhang_ratio, 4),
        max_overhang_vert_deg=round(max_overhang_vert_deg, 2),
        floating_islands_count=floating_islands,
        min_wall_thickness_mm=round(min_wall_mm, 4),
        unit_scale_suspect=unit_scale_suspect,
        recommended_brim=recommended_brim,
        recommended_supports=recommended_supports,
        recommended_arachne=recommended_arachne,
        checks=ordered_checks,
    )
    return packed_parts, report, was_auto_oriented, any_repaired
