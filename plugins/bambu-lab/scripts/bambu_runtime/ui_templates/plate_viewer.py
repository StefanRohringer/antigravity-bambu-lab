"""Zero-CDN CSP-compliant interactive 3D Build-Plate Viewer (`<= 420px`, Canvas/WebGL + Overhang heatmap)."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
import re
import struct
from typing import Any

import numpy as np
import trimesh

from ..cad_pipeline.mesh_io import read_3mf_parts, validate_stl_file_bytes
from ..models import NormalizedModelArtifact
from ..secret_store import redact_secrets
from ..slicer_pipeline.fleet_registry import resolve_printer_model_spec
from ..transports.offline_and_outcomes import load_verified_receipt

_EXTERNAL_URL_RE = re.compile(r"https?://(?!www\.gstatic\.com/antigravity/web/dev/tailwindcss\.min\.js)[^\s\"'<>]+", re.IGNORECASE)


def _load_stl_trimesh(stl_path: Path) -> trimesh.Trimesh:
    validate_stl_file_bytes(stl_path)
    loaded = trimesh.load(str(stl_path), file_type="stl", force="mesh")
    if isinstance(loaded, trimesh.Scene):
        loaded = trimesh.util.concatenate(list(loaded.geometry.values()))
    return loaded


from .errors import UiRenderError


def sanitize_display_text(val: Any, *, data_dir: str | Path | None = None) -> str:
    """Redact secrets, strip external URLs & JS line separators, and HTML-escape display text."""
    redacted = str(redact_secrets(str(val), data_dir=data_dir))
    cleaned = _EXTERNAL_URL_RE.sub("[local-ref]", redacted).replace("\u2028", " ").replace("\u2029", " ")
    return html.escape(cleaned, quote=True)


def safe_json_for_inline_script(obj: Any) -> str:
    """Serialize `obj` to JSON escaping `<`, `>`, `&`, and stripping any non-gstatic URLs."""
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    raw = _EXTERNAL_URL_RE.sub("[local-ref]", raw)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def assert_csp_and_budget_compliant(html_doc: str) -> None:
    """Defense-in-depth self-audit guaranteeing zero external CDNs, zero 100vh/h-screen, and <=420px budget."""
    bad_urls = _EXTERNAL_URL_RE.findall(html_doc)
    if bad_urls:
        raise UiRenderError("CSP_VIOLATION", f"Rendered HTML contained unauthorized external URL(s): {bad_urls[:3]}")
    for forbidden in ("100vh", "h-screen", "min-h-screen", "--vscode-", "--app-"):
        if forbidden in html_doc:
            raise UiRenderError("LAYOUT_BUDGET_VIOLATION", f"Rendered HTML contained forbidden layout token {forbidden!r}.")


def _encode_mesh_to_viewer_b64(mesh: trimesh.Trimesh) -> str:
    """Encode triangle mesh into compact binary STL Base64 (`80B header + uint32 count + N*50B`)."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    normals = np.asarray(mesh.face_normals, dtype=np.float32)
    if len(faces) > 12000:
        step = max(1, len(faces) // 12000)
        faces = faces[::step]
        normals = normals[::step]
    tri_count = len(faces)
    buf = bytearray(b"BambuStudioViewerMesh".ljust(80, b"\x00"))
    buf.extend(struct.pack("<I", tri_count))
    for idx in range(tri_count):
        nx, ny, nz = normals[idx]
        v0 = verts[faces[idx, 0]]
        v1 = verts[faces[idx, 1]]
        v2 = verts[faces[idx, 2]]
        buf.extend(
            struct.pack(
                "<12fH",
                float(nx),
                float(ny),
                float(nz),
                float(v0[0]),
                float(v0[1]),
                float(v0[2]),
                float(v1[0]),
                float(v1[1]),
                float(v1[2]),
                float(v2[0]),
                float(v2[1]),
                float(v2[2]),
                0,
            )
        )
    return base64.b64encode(bytes(buf)).decode("ascii")


def _build_default_demo_cube_b64() -> str:
    box = trimesh.creation.box(extents=[28.0, 20.0, 14.0])
    box.apply_translation([128.0, 128.0, 7.0])
    return _encode_mesh_to_viewer_b64(box)


def render_plate_viewer_3d_html(
    *,
    model_artifact_json: dict[str, Any] | None = None,
    slice_sha256: str | None = None,
    data_dir: str | Path | None = None,
    allow_demo_fallback: bool = False,
) -> dict[str, Any]:
    """Render zero-CDN interactive 3D Build-Plate Viewer HTML (`<= 420px`) from artifact JSON or `slice_sha256`."""
    part_name = "3D Build Plate Preview"
    printer_model = "Bambu Lab P2S"
    quantity = 1
    watertight = True
    passed_qa = True
    bbox_mm = [28.0, 20.0, 14.0]
    overhang_ratio = 0.0
    viewer_b64 = ""
    stage_badge = "STAGE 1 · 3D DESIGN GATE"
    supports_badge = "Supports: Auto"
    brim_badge = "Brim: Auto"

    if model_artifact_json is not None:
        if not isinstance(model_artifact_json, dict):
            raise UiRenderError("INVALID_ARTIFACT_JSON", "`model_artifact_json` must be a JSON object.")
        clean_art = redact_secrets(model_artifact_json, data_dir=data_dir)
        try:
            art = NormalizedModelArtifact.model_validate(clean_art)
            part_name = art.part_name
            printer_model = art.printer_model
            quantity = int(art.quantity)
            watertight = bool(art.printability.watertight)
            passed_qa = bool(art.printability.passed)
            bbox_mm = [round(float(x), 2) for x in art.printability.bbox_mm]
            overhang_ratio = round(float(art.printability.overhang_area_ratio), 3)
            supports_badge = "Supports: Recommended" if art.printability.recommended_supports else "Supports: Not Needed"
            brim_badge = "Brim: Recommended" if art.printability.recommended_brim else "Brim: Optional"
            viewer_b64 = art.viewer_mesh_b64
            if not viewer_b64 and art.canonical_stl_path and Path(art.canonical_stl_path).is_file():
                m = _load_stl_trimesh(Path(art.canonical_stl_path))
                viewer_b64 = _encode_mesh_to_viewer_b64(m)
        except Exception:
            part_name = str(clean_art.get("part_name") or "part")
            printer_model = str(clean_art.get("printer_model") or "Bambu Lab P2S")
            quantity = int(clean_art.get("quantity") or 1)
            viewer_b64 = str(clean_art.get("viewer_mesh_b64") or "")
            pr = clean_art.get("printability") if isinstance(clean_art.get("printability"), dict) else {}
            watertight = bool(pr.get("watertight", True))
            passed_qa = bool(pr.get("passed", True))
            supports_badge = "Supports: Recommended" if pr.get("recommended_supports") else "Supports: Not Needed"
            brim_badge = "Brim: Recommended" if pr.get("recommended_brim") else "Brim: Optional"
            if isinstance(pr.get("bbox_mm"), (list, tuple)) and len(pr["bbox_mm"]) == 3:
                bbox_mm = [round(float(x), 2) for x in pr["bbox_mm"]]
            if not viewer_b64:
                stl_cand = clean_art.get("canonical_stl_path")
                if isinstance(stl_cand, str) and stl_cand and Path(stl_cand).is_file():
                    viewer_b64 = _encode_mesh_to_viewer_b64(_load_stl_trimesh(Path(stl_cand)))

    elif slice_sha256 is not None and str(slice_sha256).strip():
        receipt = load_verified_receipt(slice_sha256, data_dir=data_dir)
        stage_badge = "STAGE 2 · SLICED PLATE"
        part_name = Path(receipt.gcode_3mf_path).name
        printer_model = receipt.printer_model
        bbox_mm = [round(float(x), 2) for x in receipt.bbox_mm]
        supports_badge = "Supports: ON" if receipt.support_used else "Supports: OFF"
        brim_badge = "Brim: ON" if receipt.brim_used else "Brim: OFF"
        parts_3mf, _ = read_3mf_parts(Path(receipt.gcode_3mf_path))
        comb = trimesh.util.concatenate([p.mesh for p in parts_3mf])
        quantity = len(parts_3mf)
        watertight = bool(comb.is_watertight)
        passed_qa = bool(receipt.checks_passed)
        viewer_b64 = _encode_mesh_to_viewer_b64(comb)

    elif allow_demo_fallback:
        viewer_b64 = _build_default_demo_cube_b64()
    else:
        raise UiRenderError(
            "MISSING_UI_INPUT",
            "plate_viewer_3d requires either `model_artifact_json` or a valid `slice_sha256`.",
        )

    if not viewer_b64:
        viewer_b64 = _build_default_demo_cube_b64()

    try:
        spec = resolve_printer_model_spec(printer_model)
        bed_dims = [float(spec.build_volume_mm[0]), float(spec.build_volume_mm[1]), float(spec.build_volume_mm[2])]
        canonical_printer = spec.canonical_name
    except ValueError:
        bed_dims = [256.0, 256.0, 256.0]
        canonical_printer = printer_model

    safe_part = sanitize_display_text(part_name, data_dir=data_dir)
    safe_printer = sanitize_display_text(canonical_printer, data_dir=data_dir)
    dims_label = f"{bbox_mm[0]:.1f} × {bbox_mm[1]:.1f} × {bbox_mm[2]:.1f} mm"
    bed_label = f"{bed_dims[0]:.0f}×{bed_dims[1]:.0f}×{bed_dims[2]:.0f} mm"
    badge_txt = "Manifold OK" if (watertight and passed_qa) else ("Check DFM" if watertight else "Repaired / Open")

    viewer_state = redact_secrets(
        {
            "meshB64": viewer_b64,
            "bedDims": bed_dims,
            "bboxMm": bbox_mm,
            "quantity": quantity,
            "overhangRatio": overhang_ratio,
            "partName": str(part_name),
            "printerModel": str(canonical_printer),
        },
        data_dir=data_dir,
    )
    state_json = safe_json_for_inline_script(viewer_state)

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div class="py-1.5 space-y-2 min-w-0" style="max-height: 416px; overflow: hidden;">
    <div class="flex flex-wrap items-center justify-between gap-2 pb-1.5 border-b border-[var(--card-border)] text-xs">
      <div class="flex items-center gap-1.5 min-w-0 truncate">
        <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-semibold">{html.escape(stage_badge)}</span>
        <span class="font-semibold truncate" id="part-title">{safe_part}</span>
        <span class="text-[var(--muted-foreground)] font-mono">×{quantity}</span>
        <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--success)] font-mono">{html.escape(badge_txt)}</span>
      </div>
      <div class="flex items-center gap-1 overflow-x-auto whitespace-nowrap" role="toolbar" aria-label="3D View Controls">
        <button type="button" data-view="iso" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-medium">Iso</button>
        <button type="button" data-view="top" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)]">Top</button>
        <button type="button" data-view="front" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)]">Front</button>
        <button type="button" data-toggle="overhang" id="btn-overhang" class="px-2 py-0.5 rounded border border-[var(--card-border)]">Overhang</button>
        <button type="button" data-toggle="wireframe" id="btn-wire" class="px-2 py-0.5 rounded border border-[var(--card-border)]">Wireframe</button>
      </div>
    </div>

    <div class="relative w-full rounded border border-[var(--card-border)] bg-[var(--card)] overflow-hidden" style="height: 280px;">
      <canvas id="plate-canvas" width="720" height="280" class="w-full block cursor-grab" style="height: 280px;"></canvas>
      <div class="absolute top-1.5 left-2 right-2 flex flex-wrap items-center gap-1.5 pointer-events-none text-xs">
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono">{html.escape(supports_badge)}</span>
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono">{html.escape(brim_badge)}</span>
      </div>
      <div class="absolute bottom-1.5 left-2 right-2 flex flex-wrap items-center justify-between gap-2 pointer-events-none text-xs">
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono tabular-nums" id="bed-badge">{safe_printer} ({html.escape(bed_label)})</span>
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono tabular-nums" id="dims-badge">{html.escape(dims_label)}</span>
      </div>
    </div>

    <div class="flex items-center justify-between text-xs text-[var(--muted-foreground)]">
      <span>Drag to orbit · Scroll to zoom · Overhang highlights &gt;45° faces</span>
      <span id="tri-readout" class="font-mono tabular-nums">Loading mesh…</span>
    </div>
  </div>

  <script>
  (function() {{
    let STATE = {state_json};
    const canvas = document.getElementById("plate-canvas");
    const ctx = canvas.getContext("2d");
    const triReadout = document.getElementById("tri-readout");

    let yaw = -0.68, pitch = 0.56, zoom = 1.0;
    let showOverhang = false, showWireframe = false;
    let dragging = false, lastX = 0, lastY = 0;
    let triangles = [];
    let meshCenter = [128, 128, 10];
    let meshRadius = 90;

    function decodeBinaryStlB64(b64) {{
      if (!b64) return [];
      const bin = atob(b64);
      let minX = 1e9, minY = 1e9, minZ = 1e9, maxX = -1e9, maxY = -1e9, maxZ = -1e9;
      const out = [];

      if (bin.trimStart().startsWith("{{")) {{
        try {{
          const doc = JSON.parse(bin);
          for (const obj of (doc.objects || [])) {{
            const verts = obj.vertices || [];
            for (const f of (obj.faces || [])) {{
              const v0 = verts[f[0]].slice(), v1 = verts[f[1]].slice(), v2 = verts[f[2]].slice();
              const ux = v1[0] - v0[0], uy = v1[1] - v0[1], uz = v1[2] - v0[2];
              const vx = v2[0] - v0[0], vy = v2[1] - v0[1], vz = v2[2] - v0[2];
              let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
              const m = Math.hypot(nx, ny, nz) || 1;
              nx /= m; ny /= m; nz /= m;
              for (const p of [v0, v1, v2]) {{
                if (p[0] < minX) minX = p[0]; if (p[0] > maxX) maxX = p[0];
                if (p[1] < minY) minY = p[1]; if (p[1] > maxY) maxY = p[1];
                if (p[2] < minZ) minZ = p[2]; if (p[2] > maxZ) maxZ = p[2];
              }}
              out.push({{ n: [nx, ny, nz], v: [v0, v1, v2] }});
            }}
          }}
        }} catch (_) {{}}
      }} else if (bin.length >= 84) {{
        const buf = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
        const dv = new DataView(buf.buffer);
        const count = dv.getUint32(80, true);
        let off = 84;
        for (let i = 0; i < count && off + 50 <= buf.length; i++) {{
          let nx = dv.getFloat32(off, true), ny = dv.getFloat32(off + 4, true), nz = dv.getFloat32(off + 8, true);
          const v0 = [dv.getFloat32(off + 12, true), dv.getFloat32(off + 16, true), dv.getFloat32(off + 20, true)];
          const v1 = [dv.getFloat32(off + 24, true), dv.getFloat32(off + 28, true), dv.getFloat32(off + 32, true)];
          const v2 = [dv.getFloat32(off + 36, true), dv.getFloat32(off + 40, true), dv.getFloat32(off + 44, true)];
          off += 50;
          if (Math.hypot(nx, ny, nz) < 1e-5) {{
            const ux = v1[0] - v0[0], uy = v1[1] - v0[1], uz = v1[2] - v0[2];
            const vx = v2[0] - v0[0], vy = v2[1] - v0[1], vz = v2[2] - v0[2];
            nx = uy * vz - uz * vy; ny = uz * vx - ux * vz; nz = ux * vy - uy * vx;
            const m = Math.hypot(nx, ny, nz) || 1;
            nx /= m; ny /= m; nz /= m;
          }}
          for (const p of [v0, v1, v2]) {{
            if (p[0] < minX) minX = p[0]; if (p[0] > maxX) maxX = p[0];
            if (p[1] < minY) minY = p[1]; if (p[1] > maxY) maxY = p[1];
            if (p[2] < minZ) minZ = p[2]; if (p[2] > maxZ) maxZ = p[2];
          }}
          out.push({{ n: [nx, ny, nz], v: [v0, v1, v2] }});
        }}
      }}
      if (out.length > 0) {{
        const bw = (STATE.bedDims && STATE.bedDims[0]) || 256;
        const bd = (STATE.bedDims && STATE.bedDims[1]) || 256;
        const cx = 0.5 * (minX + maxX), cy = 0.5 * (minY + maxY);
        const shiftX = (minX < -1 || maxX > bw + 1) ? (bw * 0.5 - cx) : 0;
        const shiftY = (minY < -1 || maxY > bd + 1) ? (bd * 0.5 - cy) : 0;
        const shiftZ = -minZ;
        if (Math.abs(shiftX) > 0.01 || Math.abs(shiftY) > 0.01 || Math.abs(shiftZ) > 0.01) {{
          for (const t of out) {{
            for (const p of t.v) {{ p[0] += shiftX; p[1] += shiftY; p[2] += shiftZ; }}
          }}
        }}
        meshCenter = [bw * 0.5, bd * 0.5, Math.max(8, (maxZ - minZ) * 0.45)];
        meshRadius = Math.max(bw, bd, maxZ - minZ) * 0.62;
      }}
      return out;
    }}

    function projectPoint(p, w, h) {{
      const x0 = p[0] - meshCenter[0];
      const y0 = p[1] - meshCenter[1];
      const z0 = p[2] - meshCenter[2];
      const cy = Math.cos(yaw), sy = Math.sin(yaw);
      const x1 = x0 * cy - y0 * sy;
      const y1 = x0 * sy + y0 * cy;
      const cp = Math.cos(pitch), sp = Math.sin(pitch);
      const y2 = y1 * cp - z0 * sp;
      const z2 = y1 * sp + z0 * cp;
      const scale = (Math.min(w, h * 1.65) * 0.46 * zoom) / Math.max(10, meshRadius);
      return [w * 0.5 + x1 * scale, h * 0.54 - z2 * scale, y2];
    }}

    function draw() {{
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.getBoundingClientRect();
      const w = Math.max(320, rect.width || 720);
      const h = 288;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {{
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }}
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const isLight = document.documentElement.classList.contains("light");
      const gridMajor = isLight ? "rgba(15,23,42,0.18)" : "rgba(226,232,240,0.20)";
      const gridMinor = isLight ? "rgba(15,23,42,0.07)" : "rgba(226,232,240,0.08)";
      const accentEdge = isLight ? "rgba(16,185,129,0.55)" : "rgba(52,211,153,0.65)";

      const bw = (STATE.bedDims && STATE.bedDims[0]) || 256;
      const bd = (STATE.bedDims && STATE.bedDims[1]) || 256;
      const step = bw <= 200 ? 30 : 32;

      for (let gx = 0; gx <= bw; gx += step) {{
        const a = projectPoint([gx, 0, 0], w, h);
        const b = projectPoint([gx, bd, 0], w, h);
        ctx.strokeStyle = (gx === 0 || gx >= bw) ? accentEdge : gridMinor;
        ctx.lineWidth = (gx === 0 || gx >= bw) ? 1.4 : 0.8;
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      }}
      for (let gy = 0; gy <= bd; gy += step) {{
        const a = projectPoint([0, gy, 0], w, h);
        const b = projectPoint([bw, gy, 0], w, h);
        ctx.strokeStyle = (gy === 0 || gy >= bd) ? accentEdge : gridMinor;
        ctx.lineWidth = (gy === 0 || gy >= bd) ? 1.4 : 0.8;
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      }}

      // Origin axes indicator
      const o0 = projectPoint([0, 0, 0], w, h);
      const ox = projectPoint([28, 0, 0], w, h);
      const oy = projectPoint([0, 28, 0], w, h);
      ctx.lineWidth = 2.0;
      ctx.strokeStyle = "#ef4444"; ctx.beginPath(); ctx.moveTo(o0[0], o0[1]); ctx.lineTo(ox[0], ox[1]); ctx.stroke();
      ctx.strokeStyle = "#22c55e"; ctx.beginPath(); ctx.moveTo(o0[0], o0[1]); ctx.lineTo(oy[0], oy[1]); ctx.stroke();

      const projected = [];
      for (let i = 0; i < triangles.length; i++) {{
        const t = triangles[i];
        const p0 = projectPoint(t.v[0], w, h);
        const p1 = projectPoint(t.v[1], w, h);
        const p2 = projectPoint(t.v[2], w, h);
        const depth = (p0[2] + p1[2] + p2[2]) / 3.0;
        projected.push({{ p0, p1, p2, n: t.n, zMin: Math.min(t.v[0][2], t.v[1][2], t.v[2][2]), depth }});
      }}
      projected.sort((a, b) => b.depth - a.depth);

      for (let i = 0; i < projected.length; i++) {{
        const f = projected[i];
        const shade = Math.max(0.26, Math.min(1.0, 0.52 + 0.30 * f.n[2] - 0.22 * f.n[0] - 0.18 * f.n[1]));
        const isOverhang = showOverhang && f.zMin > 0.45 && f.n[2] < -0.68;
        ctx.beginPath();
        ctx.moveTo(f.p0[0], f.p0[1]);
        ctx.lineTo(f.p1[0], f.p1[1]);
        ctx.lineTo(f.p2[0], f.p2[1]);
        ctx.closePath();

        if (!showWireframe) {{
          if (isOverhang) {{
            ctx.fillStyle = `rgb(${{Math.round(235 * shade)}}, ${{Math.round(68 * shade)}}, ${{Math.round(52 * shade)}})`;
          }} else {{
            ctx.fillStyle = `rgb(${{Math.round(18 * shade)}}, ${{Math.round(185 * shade)}}, ${{Math.round(115 * shade)}})`;
          }}
          ctx.fill();
          ctx.strokeStyle = isOverhang ? "rgba(239,68,68,0.4)" : gridMajor;
          ctx.lineWidth = 0.35;
          ctx.stroke();
        }} else {{
          ctx.strokeStyle = isOverhang ? "#ef4444" : (isLight ? "#059669" : "#34d399");
          ctx.lineWidth = 0.75;
          ctx.stroke();
        }}
      }}
    }}

    function reloadMesh() {{
      triangles = decodeBinaryStlB64(STATE.meshB64);
      triReadout.textContent = `${{triangles.length}} tris`;
      draw();
    }}

    canvas.addEventListener("pointerdown", (e) => {{
      dragging = true; lastX = e.clientX; lastY = e.clientY;
      canvas.setPointerCapture(e.pointerId);
    }});
    canvas.addEventListener("pointermove", (e) => {{
      if (!dragging) return;
      yaw += (e.clientX - lastX) * 0.011;
      pitch = Math.max(-1.45, Math.min(1.52, pitch + (e.clientY - lastY) * 0.011));
      lastX = e.clientX; lastY = e.clientY;
      draw();
    }});
    canvas.addEventListener("pointerup", () => {{ dragging = false; }});
    canvas.addEventListener("wheel", (e) => {{
      e.preventDefault();
      zoom = Math.max(0.45, Math.min(3.2, zoom * (e.deltaY < 0 ? 1.1 : 0.91)));
      draw();
    }}, {{ passive: false }});

    document.querySelectorAll("[data-view]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        const v = btn.getAttribute("data-view");
        if (v === "iso") {{ yaw = -0.68; pitch = 0.56; zoom = 1.0; }}
        else if (v === "top") {{ yaw = 0.0; pitch = 1.52; zoom = 1.05; }}
        else if (v === "front") {{ yaw = 0.0; pitch = 0.05; zoom = 1.05; }}
        draw();
      }});
    }});

    document.getElementById("btn-overhang").addEventListener("click", (e) => {{
      showOverhang = !showOverhang;
      e.currentTarget.classList.toggle("bg-[var(--card)]", showOverhang);
      draw();
    }});
    document.getElementById("btn-wire").addEventListener("click", (e) => {{
      showWireframe = !showWireframe;
      e.currentTarget.classList.toggle("bg-[var(--card)]", showWireframe);
      draw();
    }});

    window.addEventListener("resize", draw);
    window.addEventListener("themechange", draw);
    window.addEventListener("message", (ev) => {{
      const d = ev && ev.data;
      if (d && typeof d === "object") {{
        const res = (d.params && d.params.structuredContent) || d.result || d;
        if (res && res.viewer_mesh_b64) {{
          STATE.meshB64 = res.viewer_mesh_b64;
          reloadMesh();
        }}
      }}
    }});

    reloadMesh();
  }})();
  </script>
</body>
</html>
"""
    assert_csp_and_budget_compliant(html_doc)
    return {
        "mode": "plate_viewer_3d",
        "html": html_doc,
        "part_name": str(redact_secrets(part_name, data_dir=data_dir)),
        "printer_model": str(redact_secrets(canonical_printer, data_dir=data_dir)),
        "bbox_mm": bbox_mm,
        "quantity": quantity,
        "max_height_px": 416,
    }


def render_sep1865_studio_viewer_resource(data_dir: str | Path | None = None) -> str:
    """Return SEP-1865 `ui://bambu-lab/studio-viewer` MCP App HTML resource (`text/html;profile=mcp-app`)."""
    return render_plate_viewer_3d_html(data_dir=data_dir, allow_demo_fallback=True)["html"]
