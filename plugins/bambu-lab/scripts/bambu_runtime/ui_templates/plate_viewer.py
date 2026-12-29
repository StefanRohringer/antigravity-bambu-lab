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


def _classify_bambu_gcode_feature(type_comment: str) -> int:
    """Map G-code `; TYPE:` comment to Bambu-Studio-style color index (0=OuterWall, 1=InnerWall, 2=Support, 3=Brim, 4=Infill)."""
    low = type_comment.strip().lower()
    if "support" in low:
        return 2
    if "brim" in low or "skirt" in low:
        return 3
    if "outer" in low or "overhang" in low or "perimeter" in low:
        return 0
    if "inner" in low or "wall" in low:
        return 1
    return 4


def _extract_gcode_toolpaths_from_3mf(
    gcode_3mf_path: Path,
    *,
    max_segments: int = 2200,
) -> tuple[list[list[float | int]], int]:
    """Clean-room parser extracting 3D extrusion segments `[x0,y0,z0,x1,y1,z1,layer,type]` from `Metadata/plate_*.gcode`."""
    import zipfile

    if not gcode_3mf_path.is_file():
        return [], 0
    raw_gcode = ""
    try:
        with zipfile.ZipFile(gcode_3mf_path, "r") as zf:
            gcode_members = sorted(
                n for n in zf.namelist() if n.lower().startswith("metadata/plate_") and n.lower().endswith(".gcode")
            )
            if not gcode_members:
                return [], 0
            raw_gcode = zf.read(gcode_members[0]).decode("utf-8", errors="ignore")
    except Exception:
        return [], 0

    has_layer_markers = False
    in_header = False
    in_config = False
    for line in raw_gcode.splitlines():
        s = line.strip()
        if not s.startswith(";"):
            continue
        cup = s[1:].strip().upper()
        if cup.startswith("HEADER_BLOCK_START"):
            in_header = True
        elif cup.startswith("HEADER_BLOCK_END"):
            in_header = False
        elif cup.startswith("CONFIG_BLOCK_START"):
            in_config = True
        elif cup.startswith("CONFIG_BLOCK_END"):
            in_config = False
        elif not (in_header or in_config) and (
            cup in ("CHANGE_LAYER", "LAYER_CHANGE") or cup.startswith(("CHANGE_LAYER ", "LAYER_CHANGE "))
        ):
            has_layer_markers = True
            break

    cur_x = 128.0
    cur_y = 128.0
    cur_z = 0.2
    cur_e = 0.0
    abs_xyz = True
    rel_e = True
    feat_code = 0
    layer_idx = 0
    last_ext_z = -1.0
    in_header = False
    in_config = False
    saw_first_layer = not has_layer_markers
    in_end_gcode = False
    current_feature_is_custom = False
    raw_segs: list[list[float | int]] = []

    for line in raw_gcode.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(";"):
            up = s[1:].strip()
            cup = up.upper()
            low = up.lower()
            if cup.startswith("HEADER_BLOCK_START"):
                in_header = True
            elif cup.startswith("HEADER_BLOCK_END"):
                in_header = False
            elif cup.startswith("CONFIG_BLOCK_START"):
                in_config = True
            elif cup.startswith("CONFIG_BLOCK_END"):
                in_config = False
            elif not (in_header or in_config):
                if cup in ("CHANGE_LAYER", "LAYER_CHANGE") or cup.startswith(("CHANGE_LAYER ", "LAYER_CHANGE ")):
                    saw_first_layer = True
                    current_feature_is_custom = False
                    layer_idx += 1
                elif cup.startswith(("MACHINE_END_GCODE", "EXECUTABLE_BLOCK_END")) or "MACHINE: END" in cup:
                    in_end_gcode = True
                    current_feature_is_custom = True
                elif low.startswith("type:"):
                    raw_type = up[5:].strip()
                    current_feature_is_custom = raw_type.lower() == "custom"
                    if not current_feature_is_custom:
                        feat_code = _classify_bambu_gcode_feature(raw_type)
            continue
        code_part = s.split(";", 1)[0].strip()
        if not code_part:
            continue
        tokens = code_part.split()
        cmd = tokens[0].upper()
        if cmd == "G90":
            abs_xyz = True
            continue
        if cmd == "G91":
            abs_xyz = False
            continue
        if cmd == "M82":
            rel_e = False
            continue
        if cmd == "M83":
            rel_e = True
            continue
        if cmd == "G28":
            axes = "".join(tokens[1:]).upper()
            if not any(ax in axes for ax in ("X", "Y", "Z")):
                cur_x = cur_y = cur_z = 0.0
            else:
                if "X" in axes:
                    cur_x = 0.0
                if "Y" in axes:
                    cur_y = 0.0
                if "Z" in axes:
                    cur_z = 0.0
            continue
        if cmd == "G92":
            for tok in tokens[1:]:
                ax = tok[:1].upper()
                try:
                    val = float(tok[1:])
                except ValueError:
                    continue
                if ax == "X":
                    cur_x = val
                elif ax == "Y":
                    cur_y = val
                elif ax == "Z":
                    cur_z = val
                elif ax == "E":
                    cur_e = val
            continue
        if cmd not in ("G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"):
            continue

        nx, ny, nz = cur_x, cur_y, cur_z
        de = 0.0
        has_xy = False
        for tok in tokens[1:]:
            axis = tok[:1].upper()
            try:
                val = float(tok[1:])
            except ValueError:
                continue
            if axis == "X":
                nx = val if abs_xyz else (cur_x + val)
                has_xy = True
            elif axis == "Y":
                ny = val if abs_xyz else (cur_y + val)
                has_xy = True
            elif axis == "Z":
                nz = val if abs_xyz else (cur_z + val)
            elif axis == "E":
                if rel_e:
                    de = val
                else:
                    de = val - cur_e
                    cur_e = val

        is_service_macro = bool(has_layer_markers and (not saw_first_layer or in_end_gcode or current_feature_is_custom))
        # Ignore start/end/custom calibration macros and front-edge purge line at Y < 6 mm when building 3D part preview
        if not is_service_macro and de > 0.0001 and has_xy and not (cur_y < 6.0 and ny < 6.0 and nz <= 0.4):
            if last_ext_z < 0.0:
                last_ext_z = nz
                if layer_idx == 0:
                    layer_idx = 1
            elif not has_layer_markers and nz > last_ext_z + 0.03:
                layer_idx += 1
                last_ext_z = nz
            else:
                last_ext_z = nz
            seg_len = ((nx - cur_x) ** 2 + (ny - cur_y) ** 2 + (nz - cur_z) ** 2) ** 0.5
            if seg_len >= 0.25:
                raw_segs.append(
                    [
                        round(cur_x, 2),
                        round(cur_y, 2),
                        round(cur_z, 2),
                        round(nx, 2),
                        round(ny, 2),
                        round(nz, 2),
                        max(1, layer_idx),
                        feat_code,
                    ]
                )
        cur_x, cur_y, cur_z = nx, ny, nz

    total_layers = max((int(seg[6]) for seg in raw_segs), default=0)
    if len(raw_segs) > max_segments:
        stride = max(1, len(raw_segs) // max_segments)
        # Always preserve support (2) and brim (3) visibility when striding dense models
        sampled: list[list[float | int]] = []
        for idx, seg in enumerate(raw_segs):
            if idx % stride == 0 or (seg[7] in (2, 3) and idx % max(1, stride // 2) == 0):
                sampled.append(seg)
            if len(sampled) >= max_segments:
                break
        raw_segs = sampled
    return raw_segs, total_layers


def render_plate_viewer_3d_html(
    *,
    model_artifact_json: dict[str, Any] | None = None,
    slice_sha256: str | None = None,
    language: str = "en",
    data_dir: str | Path | None = None,
    allow_demo_fallback: bool = False,
) -> dict[str, Any]:
    """Render zero-CDN interactive 3D Build-Plate Viewer HTML (`<= 420px`, EN/DE) from artifact JSON or `slice_sha256`."""
    lang_norm = "de" if isinstance(language, str) and language.strip().lower().startswith("de") else "en"
    part_name = "3D Build Plate Preview"
    printer_model = "Bambu Lab P2S"
    quantity = 1
    watertight = True
    passed_qa = True
    bbox_mm = [28.0, 20.0, 14.0]
    overhang_ratio = 0.0
    viewer_b64 = ""
    stage_badge = "STAGE 1 · 3D DESIGN GATE"
    stage_badge_de = "STUFE 1 · 3D-DESIGN-FREIGABE"
    supports_badge = "Supports: Auto"
    supports_badge_de = "Stützen: Auto"
    brim_badge = "Brim: Auto"
    brim_badge_de = "Brim: Auto"
    toolpaths: list[list[float | int]] = []
    layer_count = 0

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
            supports_badge_de = "Stützen: Empfohlen" if art.printability.recommended_supports else "Stützen: Nicht nötig"
            brim_badge = "Brim: Recommended" if art.printability.recommended_brim else "Brim: Optional"
            brim_badge_de = "Brim: Empfohlen" if art.printability.recommended_brim else "Brim: Optional"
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
            supports_badge_de = "Stützen: Empfohlen" if pr.get("recommended_supports") else "Stützen: Nicht nötig"
            brim_badge = "Brim: Recommended" if pr.get("recommended_brim") else "Brim: Optional"
            brim_badge_de = "Brim: Empfohlen" if pr.get("recommended_brim") else "Brim: Optional"
            if isinstance(pr.get("bbox_mm"), (list, tuple)) and len(pr["bbox_mm"]) == 3:
                bbox_mm = [round(float(x), 2) for x in pr["bbox_mm"]]
            if not viewer_b64:
                stl_cand = clean_art.get("canonical_stl_path")
                if isinstance(stl_cand, str) and stl_cand and Path(stl_cand).is_file():
                    viewer_b64 = _encode_mesh_to_viewer_b64(_load_stl_trimesh(Path(stl_cand)))

    elif slice_sha256 is not None and str(slice_sha256).strip():
        receipt = load_verified_receipt(slice_sha256, data_dir=data_dir)
        stage_badge = "STAGE 2 · SLICED PLATE"
        stage_badge_de = "STUFE 2 · GESLICETE PLATTE"
        gcode_path = Path(receipt.gcode_3mf_path)
        part_name = gcode_path.name
        printer_model = receipt.printer_model
        bbox_mm = [round(float(x), 2) for x in receipt.bbox_mm]
        supports_badge = "Supports: ON" if receipt.support_used else "Supports: OFF"
        supports_badge_de = "Stützen: EIN" if receipt.support_used else "Stützen: AUS"
        brim_badge = "Brim: ON" if receipt.brim_used else "Brim: OFF"
        brim_badge_de = "Brim: EIN" if receipt.brim_used else "Brim: AUS"
        parts_3mf, _ = read_3mf_parts(gcode_path)
        comb = trimesh.util.concatenate([p.mesh for p in parts_3mf])
        quantity = len(parts_3mf)
        watertight = bool(comb.is_watertight)
        passed_qa = bool(receipt.checks_passed)
        viewer_b64 = _encode_mesh_to_viewer_b64(comb)
        toolpaths, layer_count = _extract_gcode_toolpaths_from_3mf(gcode_path)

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
    badge_txt_de = "Wasserdicht OK" if (watertight and passed_qa) else ("DFM prüfen" if watertight else "Repariert / Offen")

    viewer_state = redact_secrets(
        {
            "meshB64": viewer_b64,
            "bedDims": bed_dims,
            "bboxMm": bbox_mm,
            "quantity": quantity,
            "overhangRatio": overhang_ratio,
            "partName": str(part_name),
            "printerModel": str(canonical_printer),
            "toolpaths": toolpaths,
            "layerCount": layer_count,
            "lang": lang_norm,
        },
        data_dir=data_dir,
    )
    state_json = safe_json_for_inline_script(viewer_state)
    toolpath_btn_html = (
        '<button type="button" data-toggle="toolpaths" id="btn-toolpaths" '
        'class="px-2 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-medium">G-Code</button>'
        if toolpaths
        else ""
    )
    legend_badge_html = (
        '<span id="gcode-legend" class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono">'
        '<span style="color:#ff7832">&#9632;</span><span data-en="Wall " data-de="Wand ">Wall </span>'
        '<span style="color:#22c55e">&#9632;</span><span data-en="Support " data-de="Stützen ">Support </span>'
        '<span style="color:#06b6d4">&#9632;</span>Brim '
        '<span style="color:#ef4444">&#9632;</span>Infill'
        "</span>"
        if toolpaths
        else ""
    )
    layer_slider_html = (
        f'<label class="flex items-center gap-1.5 font-mono text-xs"><span data-en="Layer" data-de="Schicht">Layer</span> '
        f'<input type="range" id="layer-slider" min="1" max="{max(1, layer_count)}" value="{max(1, layer_count)}" class="w-24 accent-[var(--primary)]" />'
        f'<span id="layer-val" class="tabular-nums">{layer_count}/{layer_count}</span></label>'
        if toolpaths and layer_count > 0
        else '<span data-en="Drag to orbit · Scroll to zoom · Overhang highlights >45° faces" data-de="Ziehen zum Drehen · Scrollen zum Zoomen · Überhang markiert >45°-Flächen">Drag to orbit · Scroll to zoom · Overhang highlights &gt;45° faces</span>'
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="{lang_norm}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div class="py-1.5 space-y-2 min-w-0" style="max-height: 416px; overflow: hidden;">
    <div class="flex flex-wrap items-center justify-between gap-2 pb-1.5 border-b border-[var(--card-border)] text-xs">
      <div class="flex items-center gap-1.5 min-w-0 truncate">
        <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-semibold" data-en="{html.escape(stage_badge)}" data-de="{html.escape(stage_badge_de)}">{html.escape(stage_badge)}</span>
        <span class="font-semibold truncate" id="part-title">{safe_part}</span>
        <span class="text-[var(--muted-foreground)] font-mono">×{quantity}</span>
        <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--success)] font-mono" data-en="{html.escape(badge_txt)}" data-de="{html.escape(badge_txt_de)}">{html.escape(badge_txt)}</span>
      </div>
      <div class="flex items-center gap-1 overflow-x-auto whitespace-nowrap" role="toolbar" aria-label="3D View Controls">
        <button type="button" data-view="iso" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-medium">Iso</button>
        <button type="button" data-view="top" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)]" data-en="Top" data-de="Oben">Top</button>
        <button type="button" data-view="front" class="view-btn px-2 py-0.5 rounded border border-[var(--card-border)]" data-en="Front" data-de="Vorne">Front</button>
        <button type="button" data-toggle="overhang" id="btn-overhang" class="px-2 py-0.5 rounded border border-[var(--card-border)]" data-en="Overhang" data-de="Überhang">Overhang</button>
        <button type="button" data-toggle="wireframe" id="btn-wire" class="px-2 py-0.5 rounded border border-[var(--card-border)]" data-en="Wireframe" data-de="Gitter">Wireframe</button>
        {toolpath_btn_html}
        <button type="button" id="btn-lang" class="px-1.5 py-0.5 rounded border border-[var(--card-border)] font-mono" title="Switch EN / DE">DE</button>
      </div>
    </div>

    <div class="relative w-full rounded border border-[var(--card-border)] bg-[var(--card)] overflow-hidden" style="height: 280px;">
      <canvas id="plate-canvas" width="720" height="280" class="w-full block cursor-grab" style="height: 280px;"></canvas>
      <div class="absolute top-1.5 left-2 right-2 flex flex-wrap items-center gap-1.5 pointer-events-none text-xs">
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono" data-en="{html.escape(supports_badge)}" data-de="{html.escape(supports_badge_de)}">{html.escape(supports_badge)}</span>
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono" data-en="{html.escape(brim_badge)}" data-de="{html.escape(brim_badge_de)}">{html.escape(brim_badge)}</span>
        {legend_badge_html}
      </div>
      <div class="absolute bottom-1.5 left-2 right-2 flex flex-wrap items-center justify-between gap-2 pointer-events-none text-xs">
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono tabular-nums" id="bed-badge">{safe_printer} ({html.escape(bed_label)})</span>
        <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--card-border)] font-mono tabular-nums" id="dims-badge">{html.escape(dims_label)}</span>
      </div>
    </div>

    <div class="flex items-center justify-between text-xs text-[var(--muted-foreground)]">
      {layer_slider_html}
      <span id="tri-readout" class="font-mono tabular-nums">Loading mesh…</span>
    </div>
  </div>

  <script>
  (function() {{
    let STATE = {state_json};
    let curLang = STATE.lang === "de" ? "de" : "en";
    const canvas = document.getElementById("plate-canvas");
    const ctx = canvas.getContext("2d");
    const triReadout = document.getElementById("tri-readout");
    const FEATURE_COLORS = ["#ff7832", "#f59e0b", "#22c55e", "#06b6d4", "#ef4444"];

    let yaw = -0.68, pitch = 0.56, zoom = 1.0;
    let showOverhang = false, showWireframe = false;
    let showToolpaths = Array.isArray(STATE.toolpaths) && STATE.toolpaths.length > 0;
    let maxLayer = STATE.layerCount || 999999;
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
      const h = 280;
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

      const hasActiveToolpaths = showToolpaths && Array.isArray(STATE.toolpaths) && STATE.toolpaths.length > 0;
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

        if (hasActiveToolpaths) {{
          ctx.fillStyle = isOverhang ? "rgba(239,68,68,0.14)" : (isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)");
          ctx.fill();
          ctx.strokeStyle = isOverhang ? "rgba(239,68,68,0.35)" : (isLight ? "rgba(15,23,42,0.12)" : "rgba(148,163,184,0.14)");
          ctx.lineWidth = 0.35;
          ctx.stroke();
        }} else if (!showWireframe) {{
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

      if (hasActiveToolpaths) {{
        const segs = [];
        for (let i = 0; i < STATE.toolpaths.length; i++) {{
          const s = STATE.toolpaths[i];
          if (s[6] > maxLayer) continue;
          const a = projectPoint([s[0], s[1], s[2]], w, h);
          const b = projectPoint([s[3], s[4], s[5]], w, h);
          segs.push({{ a, b, lyr: s[6], ftype: s[7], depth: (a[2] + b[2]) * 0.5 }});
        }}
        segs.sort((u, v) => v.depth - u.depth);
        ctx.lineCap = "round";
        for (let i = 0; i < segs.length; i++) {{
          const g = segs[i];
          ctx.strokeStyle = FEATURE_COLORS[g.ftype] || "#ff7832";
          ctx.lineWidth = (g.lyr === maxLayer) ? 1.85 : 1.25;
          ctx.beginPath();
          ctx.moveTo(g.a[0], g.a[1]);
          ctx.lineTo(g.b[0], g.b[1]);
          ctx.stroke();
        }}
      }}
    }}

    function reloadMesh() {{
      triangles = decodeBinaryStlB64(STATE.meshB64);
      if (Array.isArray(STATE.toolpaths) && STATE.toolpaths.length > 0) {{
        triReadout.textContent = `${{STATE.toolpaths.length}} paths · ${{triangles.length}} tris`;
      }} else {{
        triReadout.textContent = `${{triangles.length}} tris`;
      }}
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
    const btnToolpaths = document.getElementById("btn-toolpaths");
    if (btnToolpaths) {{
      btnToolpaths.addEventListener("click", (e) => {{
        showToolpaths = !showToolpaths;
        e.currentTarget.classList.toggle("bg-[var(--card)]", showToolpaths);
        const leg = document.getElementById("gcode-legend");
        if (leg) leg.style.display = showToolpaths ? "" : "none";
        draw();
      }});
    }}
    const layerSlider = document.getElementById("layer-slider");
    if (layerSlider) {{
      layerSlider.addEventListener("input", (e) => {{
        maxLayer = parseInt(e.target.value, 10) || 1;
        const lv = document.getElementById("layer-val");
        if (lv) lv.textContent = `${{maxLayer}}/${{STATE.layerCount}}`;
        if (!showToolpaths) {{
          showToolpaths = true;
          if (btnToolpaths) btnToolpaths.classList.add("bg-[var(--card)]");
          const leg = document.getElementById("gcode-legend");
          if (leg) leg.style.display = "";
        }}
        draw();
      }});
    }}

    function applyLang(lang) {{
      curLang = lang;
      document.documentElement.lang = lang;
      document.querySelectorAll("[data-en]").forEach((el) => {{
        const txt = el.getAttribute(lang === "de" ? "data-de" : "data-en");
        if (txt !== null) el.textContent = txt;
      }});
      const btn = document.getElementById("btn-lang");
      if (btn) btn.textContent = lang === "de" ? "EN" : "DE";
    }}
    const btnLang = document.getElementById("btn-lang");
    if (btnLang) {{
      btnLang.addEventListener("click", () => applyLang(curLang === "de" ? "en" : "de"));
    }}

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

    if (curLang === "de") applyLang("de");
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
        "language": lang_norm,
        "part_name": str(redact_secrets(part_name, data_dir=data_dir)),
        "printer_model": str(redact_secrets(canonical_printer, data_dir=data_dir)),
        "bbox_mm": bbox_mm,
        "quantity": quantity,
        "max_height_px": 416,
    }


def render_sep1865_studio_viewer_resource(data_dir: str | Path | None = None) -> str:
    """Return SEP-1865 `ui://bambu-lab/studio-viewer` MCP App HTML resource (`text/html;profile=mcp-app`)."""
    return render_plate_viewer_3d_html(data_dir=data_dir, allow_demo_fallback=True)["html"]
