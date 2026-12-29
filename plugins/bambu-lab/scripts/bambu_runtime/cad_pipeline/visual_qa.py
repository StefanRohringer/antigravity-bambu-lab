"""Zero-OpenGL headless 6-panel diagnostic contact sheet (`1600x1066`) and `512x512` plate thumbnail renderer."""

from __future__ import annotations

import io
import math
import os
import tempfile
from pathlib import Path


def _ensure_safe_mplconfigdir(fallback_parent: Path | None = None) -> str:
    """Ensure MPLCONFIGDIR points to a writable directory outside immutable PLUGIN_ROOT before Matplotlib use."""
    raw_pr = (os.environ.get("PLUGIN_ROOT") or "").strip()
    plugin_root = Path(raw_pr).expanduser().resolve(strict=False) if raw_pr else Path(__file__).resolve().parents[3]

    def _outside_plugin_root(p: Path) -> bool:
        rp = p.resolve(strict=False)
        return rp != plugin_root and plugin_root not in rp.parents

    candidates: list[Path] = []
    cur_mpl = (os.environ.get("MPLCONFIGDIR") or "").strip()
    if cur_mpl:
        candidates.append(Path(cur_mpl).expanduser().resolve(strict=False))

    pd = (os.environ.get("PLUGIN_DATA") or os.environ.get("ANTIGRAVITY_PLUGIN_DATA") or "").strip()
    if pd:
        candidates.append((Path(pd).expanduser().resolve(strict=False) / "work" / ".mplconfig").resolve(strict=False))

    if fallback_parent is not None:
        candidates.append((fallback_parent / ".mplconfig").resolve(strict=False))

    uid_tag = str(os.getuid()) if hasattr(os, "getuid") else "user"
    candidates.append((Path(tempfile.gettempdir()).resolve(strict=False) / f".bambu_mplconfig_{uid_tag}").resolve(strict=False))

    for cand in candidates:
        if not _outside_plugin_root(cand):
            continue
        try:
            cand.mkdir(parents=True, exist_ok=True)
            if os.access(cand, os.W_OK | os.X_OK):
                os.environ["MPLCONFIGDIR"] = str(cand)
                return str(cand)
        except OSError:
            continue
    return os.environ.get("MPLCONFIGDIR", "")


os.environ.setdefault("MPLBACKEND", "Agg")
_ensure_safe_mplconfigdir()

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
import trimesh
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from PIL import Image

from ..models import PrinterModelSpec


def _decimate_triangles_for_plot(
    mesh: trimesh.Trimesh,
    *,
    max_faces: int = 2400,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(triangles_Nx3x3, normals_Nx3, centroids_Nx3)` strided cleanly for fast CPU rendering."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    if len(faces) == 0:
        return np.zeros((0, 3, 3)), np.zeros((0, 3)), np.zeros((0, 3))
    if len(faces) > max_faces:
        stride = max(1, math.ceil(len(faces) / max_faces))
        faces = faces[::stride]
        normals = normals[::stride]
    tris = verts[faces]
    centroids = tris.mean(axis=1)
    return tris, normals, centroids


def _compute_shaded_colors(
    normals: np.ndarray,
    base_rgb: tuple[float, float, float] = (0.14, 0.68, 0.34),
    light_dir: tuple[float, float, float] = (0.45, -0.55, 0.70),
) -> np.ndarray:
    """Compute crisp directional Lambertian face colors `(N, 4)` without GPU/OpenGL."""
    if len(normals) == 0:
        return np.zeros((0, 4))
    ldir = np.asarray(light_dir, dtype=np.float64)
    ldir = ldir / max(float(np.linalg.norm(ldir)), 1e-9)
    intensity = np.clip(0.38 + 0.62 * np.abs(normals @ ldir), 0.22, 1.0)
    rgb = np.outer(intensity, np.asarray(base_rgb, dtype=np.float64))
    alpha = np.ones((len(normals), 1), dtype=np.float64) * 0.96
    return np.hstack([np.clip(rgb, 0.0, 1.0), alpha])


def _compute_heatmap_colors(normals: np.ndarray, centroids: np.ndarray, z_min: float) -> np.ndarray:
    """Classify faces into Green (bed contact), Blue-Gray (safe wall), Amber (45-60 deg), Red (>60 deg overhang)."""
    n = len(normals)
    if n == 0:
        return np.zeros((0, 4))
    colors = np.zeros((n, 4), dtype=np.float64)
    # Default safe self-supporting wall: steel blue-gray
    colors[:] = [0.34, 0.50, 0.68, 0.96]

    nz = np.clip(normals[:, 2], -1.0, 1.0)
    zc = centroids[:, 2] - z_min

    # Downward-facing overhang angle measured from vertical:
    # Vertical wall: nz = 0 -> theta_vert = 0 deg
    # Horizontal ceiling facing -Z: nz = -1 -> theta_vert = 90 deg
    down_mask = (nz < -0.05) & (zc > 0.22)
    theta_vert_deg = np.degrees(np.arcsin(np.clip(-nz, 0.0, 1.0)))

    moderate_mask = down_mask & (theta_vert_deg > 45.0) & (theta_vert_deg <= 60.0)
    steep_mask = down_mask & (theta_vert_deg > 60.0)
    bed_mask = (zc <= 0.25) & (nz < -0.90)

    colors[moderate_mask] = [0.96, 0.62, 0.05, 0.98]  # Amber
    colors[steep_mask] = [0.93, 0.18, 0.18, 0.99]  # Bright Red
    colors[bed_mask] = [0.06, 0.78, 0.30, 0.99]  # Diagnostic Green
    return colors


def _set_3d_equal_axes(ax: plt.Axes, bounds: np.ndarray, plate_xy: tuple[float, float]) -> None:
    lo, hi = bounds[0], bounds[1]
    center = 0.5 * (lo + hi)
    spans = np.maximum(hi - lo, 2.0)
    half = 0.62 * float(np.max(spans))
    half = max(half, 5.0)
    ax.set_xlim(center[0] - half, center[0] + half)
    ax.set_ylim(center[1] - half, center[1] + half)
    ax.set_zlim(max(-2.0, lo[2] - 0.15 * half), lo[2] + 1.85 * half)
    ax.set_xlabel("X (mm)", fontsize=8, labelpad=1)
    ax.set_ylabel("Y (mm)", fontsize=8, labelpad=1)
    ax.set_zlabel("Z (mm)", fontsize=8, labelpad=1)
    ax.tick_params(labelsize=7, pad=1)


def render_diagnostic_contact_sheet(
    mesh: trimesh.Trimesh,
    output_png_path: Path,
    *,
    part_name: str,
    printer_spec: PrinterModelSpec,
    quantity: int = 1,
    watertight: bool = True,
) -> Path:
    """Render a `1600 x 1066` 6-panel diagnostic contact sheet PNG without X11 or OpenGL."""
    output_png_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_safe_mplconfigdir(output_png_path.parent)
    tris, normals, centroids = _decimate_triangles_for_plot(mesh, max_faces=2200)
    bounds = np.asarray(mesh.bounds, dtype=np.float64) if len(mesh.faces) > 0 else np.array([[0, 0, 0], [10, 10, 10]], dtype=np.float64)
    ext = np.maximum(bounds[1] - bounds[0], 1e-3)
    z_min = float(bounds[0, 2])
    bed_w, bed_d, bed_h = printer_spec.build_volume_mm

    shaded_front = _compute_shaded_colors(normals, base_rgb=(0.12, 0.66, 0.36), light_dir=(0.45, -0.60, 0.66))
    shaded_back = _compute_shaded_colors(normals, base_rgb=(0.18, 0.56, 0.76), light_dir=(-0.50, 0.55, -0.45))
    heatmap_cols = _compute_heatmap_colors(normals, centroids, z_min)

    fig = plt.figure(figsize=(16.0, 10.66), dpi=100, facecolor="#F8FAFC")
    status_tag = "WATERTIGHT" if watertight else "NON-MANIFOLD"
    fig.suptitle(
        f"{part_name} (qty={quantity})  |  {printer_spec.canonical_name} ({bed_w:.0f}x{bed_d:.0f}x{bed_h:.0f} mm)  |  "
        f"BBox: {ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm  |  {status_tag}",
        fontsize=12,
        fontweight="bold",
        color="#0F172A",
        y=0.985,
    )

    # Panel 1: Isometric Front-Right-Top (+X, -Y, +Z)
    ax1 = fig.add_subplot(2, 3, 1, projection="3d", facecolor="#FFFFFF")
    if len(tris) > 0:
        poly1 = Poly3DCollection(tris, facecolors=shaded_front, edgecolors=(0.08, 0.14, 0.10, 0.28), linewidths=0.35)
        ax1.add_collection3d(poly1)
    # Draw build-plate reference rectangle at z=z_min
    px0, px1 = float(bounds[0, 0]) - 6.0, float(bounds[1, 0]) + 6.0
    py0, py1 = float(bounds[0, 1]) - 6.0, float(bounds[1, 1]) + 6.0
    ax1.plot([px0, px1, px1, px0, px0], [py0, py0, py1, py1, py0], [z_min] * 5, color="#64748B", linestyle="--", linewidth=0.9)
    _set_3d_equal_axes(ax1, bounds, (bed_w, bed_d))
    ax1.view_init(elev=28, azim=-48)
    ax1.set_title("1. Isometric Front-Right (+X,-Y,+Z)", fontsize=10, fontweight="bold", pad=4)

    # Panel 2: Isometric Rear-Underside (-X, +Y, -Z elevated)
    ax2 = fig.add_subplot(2, 3, 2, projection="3d", facecolor="#FFFFFF")
    if len(tris) > 0:
        poly2 = Poly3DCollection(tris, facecolors=shaded_back, edgecolors=(0.08, 0.12, 0.18, 0.28), linewidths=0.35)
        ax2.add_collection3d(poly2)
    _set_3d_equal_axes(ax2, bounds, (bed_w, bed_d))
    ax2.view_init(elev=-24, azim=132)
    ax2.set_title("2. Isometric Rear / Base (-X,+Y,-Z)", fontsize=10, fontweight="bold", pad=4)

    # Helper for 2D orthographic panels (Top XY, Front XZ, Right YZ)
    def _plot_ortho_2d(
        ax: plt.Axes,
        ax_i: int,
        ax_j: int,
        depth_k: int,
        title: str,
        xlabel: str,
        ylabel: str,
        show_bed_line: bool,
        show_plate_exclude: bool,
    ) -> None:
        ax.set_facecolor("#FFFFFF")
        ax.grid(True, linestyle=":", linewidth=0.6, color="#CBD5E1")
        if len(tris) > 0:
            order = np.argsort(centroids[:, depth_k])
            tris_2d = tris[order][:, :, [ax_i, ax_j]]
            cols_2d = shaded_front[order]
            for tri_xy, fc in zip(tris_2d, cols_2d):
                ax.fill(tri_xy[:, 0], tri_xy[:, 1], facecolor=fc[:3], edgecolor=(0.1, 0.15, 0.2, 0.22), linewidth=0.3)

        lo_i, hi_i = float(bounds[0, ax_i]), float(bounds[1, ax_i])
        lo_j, hi_j = float(bounds[0, ax_j]), float(bounds[1, ax_j])
        span_i = max(hi_i - lo_i, 2.0)
        span_j = max(hi_j - lo_j, 2.0)
        pad = 0.22 * max(span_i, span_j)

        if show_plate_exclude:
            for x0, y0, x1, y1 in printer_spec.bed_exclude_zones_mm:
                rect = mpatches.Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor="#FEE2E2", edgecolor="#DC2626", hatch="//", linewidth=0.8)
                ax.add_patch(rect)

        if show_bed_line:
            ax.axhline(z_min, color="#16A34A", linestyle="-", linewidth=1.4, label="Bed Z=0")

        # Dimension callouts
        ax.annotate(
            "",
            xy=(hi_i, lo_j - 0.10 * pad),
            xytext=(lo_i, lo_j - 0.10 * pad),
            arrowprops={"arrowstyle": "<->", "color": "#0F172A", "lw": 1.1},
        )
        ax.text(
            0.5 * (lo_i + hi_i),
            lo_j - 0.24 * pad,
            f"{hi_i - lo_i:.2f} mm",
            ha="center",
            va="top",
            fontsize=8.5,
            fontweight="bold",
            color="#0F172A",
        )
        ax.annotate(
            "",
            xy=(hi_i + 0.10 * pad, hi_j),
            xytext=(hi_i + 0.10 * pad, lo_j),
            arrowprops={"arrowstyle": "<->", "color": "#0F172A", "lw": 1.1},
        )
        ax.text(
            hi_i + 0.16 * pad,
            0.5 * (lo_j + hi_j),
            f"{hi_j - lo_j:.2f} mm",
            ha="left",
            va="center",
            fontsize=8.5,
            fontweight="bold",
            color="#0F172A",
            rotation=90,
        )

        ax.set_xlim(lo_i - 0.35 * pad, hi_i + 0.55 * pad)
        ax.set_ylim(lo_j - 0.50 * pad, hi_j + 0.35 * pad)
        ax.set_aspect("equal", adjustable="box")
        ax.set_title(title, fontsize=10, fontweight="bold")
        ax.set_xlabel(xlabel, fontsize=8.5)
        ax.set_ylabel(ylabel, fontsize=8.5)
        ax.tick_params(labelsize=7.5)

    # Panel 3: Orthographic Top (+Z)
    ax3 = fig.add_subplot(2, 3, 3)
    _plot_ortho_2d(ax3, 0, 1, 2, "3. Orthographic Top (+Z / XY)", "X (mm)", "Y (mm)", False, True)

    # Panel 4: Orthographic Front (-Y / XZ)
    ax4 = fig.add_subplot(2, 3, 4)
    _plot_ortho_2d(ax4, 0, 2, 1, "4. Orthographic Front (-Y / XZ)", "X (mm)", "Z (mm)", True, False)

    # Panel 5: Orthographic Right (+X / YZ)
    ax5 = fig.add_subplot(2, 3, 5)
    _plot_ortho_2d(ax5, 1, 2, 0, "5. Orthographic Right (+X / YZ)", "Y (mm)", "Z (mm)", True, False)

    # Panel 6: Overhang & Bed-Contact Diagnostic Heatmap (elevated underside/front-iso so overhangs & bed contact both show)
    ax6 = fig.add_subplot(2, 3, 6, projection="3d", facecolor="#FFFFFF")
    if len(tris) > 0:
        poly6 = Poly3DCollection(tris, facecolors=heatmap_cols, edgecolors=(0.12, 0.12, 0.12, 0.25), linewidths=0.35)
        ax6.add_collection3d(poly6)
    _set_3d_equal_axes(ax6, bounds, (bed_w, bed_d))
    ax6.view_init(elev=-22, azim=-42)
    ax6.set_title("6. Overhang & Bed-Contact Heatmap", fontsize=10, fontweight="bold", pad=4)
    legend_handles = [
        mpatches.Patch(color="#10C74D", label="Bed Contact (Z=0)"),
        mpatches.Patch(color="#5780AD", label="Safe Wall (<=45 deg)"),
        mpatches.Patch(color="#F59E0B", label="Mod. Overhang (45-60)"),
        mpatches.Patch(color="#ED2E2E", label="Steep Overhang (>60)"),
    ]
    ax6.legend(handles=legend_handles, loc="upper right", fontsize=6.8, framealpha=0.9)

    fig.subplots_adjust(left=0.04, right=0.98, bottom=0.05, top=0.92, wspace=0.18, hspace=0.22)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor=fig.get_facecolor())
    plt.close(fig)

    buf.seek(0)
    with Image.open(buf) as im:
        rgb = im.convert("RGB")
        if rgb.size != (1600, 1066):
            rgb = rgb.resize((1600, 1066), Image.Resampling.LANCZOS)
        rgb.save(output_png_path, format="PNG")

    return output_png_path


def render_plate_thumbnail_512(
    mesh: trimesh.Trimesh | None,
    output_png_path: Path,
    *,
    title: str = "Bambu Lab Build Plate",
    color_hex: str = "#00AE42",
    bed_xy_mm: tuple[float, float] = (256.0, 256.0),
) -> Path:
    """Render a clean `512 x 512` `Metadata/plate_1.png` thumbnail for headless `.gcode.3mf` archives & Safety Cards."""
    output_png_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_safe_mplconfigdir(output_png_path.parent)
    hex_clean = color_hex.strip().lstrip("#")
    if len(hex_clean) == 6 and all(c in "0123456789abcdefABCDEF" for c in hex_clean):
        base_rgb = (
            max(0.12, int(hex_clean[0:2], 16) / 255.0),
            max(0.12, int(hex_clean[2:4], 16) / 255.0),
            max(0.12, int(hex_clean[4:6], 16) / 255.0),
        )
    else:
        base_rgb = (0.0, 0.68, 0.26)

    fig = plt.figure(figsize=(5.12, 5.12), dpi=100, facecolor="#1E293B")
    ax = fig.add_subplot(1, 1, 1, projection="3d", facecolor="#1E293B")

    if mesh is not None and len(mesh.faces) > 0:
        tris, normals, _ = _decimate_triangles_for_plot(mesh, max_faces=1800)
        cols = _compute_shaded_colors(normals, base_rgb=base_rgb)
        poly = Poly3DCollection(tris, facecolors=cols, edgecolors=(0.05, 0.08, 0.12, 0.30), linewidths=0.35)
        ax.add_collection3d(poly)
        bounds = np.asarray(mesh.bounds, dtype=np.float64)
    else:
        bounds = np.array([[108.0, 108.0, 0.0], [148.0, 148.0, 20.0]], dtype=np.float64)

    z0 = float(bounds[0, 2])
    gx0, gx1 = float(bounds[0, 0]) - 15.0, float(bounds[1, 0]) + 15.0
    gy0, gy1 = float(bounds[0, 1]) - 15.0, float(bounds[1, 1]) + 15.0
    ax.plot([gx0, gx1, gx1, gx0, gx0], [gy0, gy0, gy1, gy1, gy0], [z0] * 5, color="#38BDF8", linewidth=1.2)
    _set_3d_equal_axes(ax, bounds, bed_xy_mm)
    ax.view_init(elev=30, azim=-45)
    ax.set_axis_off()
    ax.set_title(title[:46], color="#F8FAFC", fontsize=9.5, fontweight="bold", pad=6)
    fig.subplots_adjust(left=0.01, right=0.99, bottom=0.01, top=0.92)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor=fig.get_facecolor())
    plt.close(fig)

    buf.seek(0)
    with Image.open(buf) as im:
        rgb = im.convert("RGB")
        if rgb.size != (512, 512):
            rgb = rgb.resize((512, 512), Image.Resampling.LANCZOS)
        rgb.save(output_png_path, format="PNG")

    return output_png_path
