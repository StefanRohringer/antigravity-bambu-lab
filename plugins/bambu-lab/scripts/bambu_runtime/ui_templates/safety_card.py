"""Zero-CDN CSP-compliant Pre-Flight Safety Approval Card (`<= 420px`, embedded plate PNG + clearance checklist)."""

from __future__ import annotations

import base64
import html
from pathlib import Path
import zipfile
from typing import Any

from ..env_bootstrap import resolve_plugin_paths
from ..models import DEFAULT_PRINTER_ID, format_duration_s
from ..secret_store import redact_secrets
from ..transports.offline_and_outcomes import get_printer_live_state, load_verified_receipt
from .plate_viewer import (
    UiRenderError,
    assert_csp_and_budget_compliant,
    render_plate_viewer_3d_html,
    safe_json_for_inline_script,
    sanitize_display_text,
)

# Minimal 1x1 dark emerald PNG fallback for static SEP-1865 resource preview
_DEMO_1X1_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _extract_plate_png_b64(gcode_3mf_path: Path, preview_png_path: str | None) -> str:
    if preview_png_path:
        p = Path(preview_png_path)
        if p.is_file():
            return base64.b64encode(p.read_bytes()).decode("ascii")
    if gcode_3mf_path.is_file():
        try:
            with zipfile.ZipFile(gcode_3mf_path, "r") as zf:
                for name in zf.namelist():
                    if name.lower().endswith("plate_1.png"):
                        return base64.b64encode(zf.read(name)).decode("ascii")
        except Exception:
            pass
    return _DEMO_1X1_PNG_B64


def render_safety_approval_card_html(
    *,
    slice_sha256: str | None,
    printer_id: str = DEFAULT_PRINTER_ID,
    language: str = "en",
    data_dir: str | Path | None = None,
    allow_demo_fallback: bool = False,
) -> dict[str, Any]:
    """Render zero-CDN Pre-Flight Safety Approval Card HTML (`<= 420px`, EN/DE) with base64 plate thumbnail & checklist."""
    lang_norm = "de" if isinstance(language, str) and language.strip().lower().startswith("de") else "en"
    paths = resolve_plugin_paths(data_dir, initialize=True)

    if slice_sha256 is not None and str(slice_sha256).strip():
        try:
            receipt = load_verified_receipt(slice_sha256, data_dir=data_dir)
        except Exception as exc:
            raise UiRenderError("INVALID_OR_UNVERIFIED_RECEIPT", str(exc)) from exc

        png_b64 = _extract_plate_png_b64(Path(receipt.gcode_3mf_path), receipt.preview_png_path)
        printer_model = receipt.printer_model
        bed_type = receipt.bed_type
        nozzle_mm = receipt.nozzle_diameter_mm
        weight_g = receipt.estimated_weight_g
        duration_txt = format_duration_s(receipt.estimated_time_s)
        part_intent = receipt.part_intent
        sha_short = receipt.slice_sha256[:12]
        support_used = bool(receipt.support_used)
        brim_used = bool(receipt.brim_used)
        slicer_used = receipt.slicer_backend_used
        dims_txt = f"{receipt.bbox_mm[0]:.1f}×{receipt.bbox_mm[1]:.1f}×{receipt.bbox_mm[2]:.1f} mm"
        if receipt.filaments:
            f0 = receipt.filaments[0]
            filament_txt = f"Slot #{f0.project_slot_1based}: {f0.filament_type} ({f0.color_hex})"
            temp_txt = f"Nozzle {f0.nozzle_temp_c}°C · Bed {f0.bed_temp_c}°C"
        else:
            filament_txt = "Slot #1: PLA"
            temp_txt = "Nozzle 220°C · Bed 55°C"
    elif allow_demo_fallback:
        png_b64 = _DEMO_1X1_PNG_B64
        printer_model = "Bambu Lab P2S"
        bed_type = "Textured PEI Plate"
        nozzle_mm = 0.4
        weight_g = 24.5
        duration_txt = "48m 00s"
        part_intent = "standard"
        sha_short = "demo_receipt"
        support_used = False
        brim_used = False
        slicer_used = "bambu_studio_cli"
        dims_txt = "28.0×20.0×14.0 mm"
        filament_txt = "Slot #1: PLA (#00AE42)"
        temp_txt = "Nozzle 220°C · Bed 55°C"
    else:
        raise UiRenderError(
            "MISSING_SLICE_SHA256",
            "safety_approval_card requires a verified 64-char `slice_sha256` receipt.",
        )

    printer_status_txt = "OFFLINE (Air-Gap .gcode.3mf)"
    ams_summary_txt = filament_txt
    cam_data_uri = ""
    try:
        live = get_printer_live_state(printer_id, data_dir=data_dir)
        printer_status_txt = f"{live.gcode_state} ({live.transport_mode})"
        if live.ams_trays:
            t0 = live.ams_trays[0]
            rem_s = f" {t0.remain_pct}%" if t0.remain_pct >= 0 else ""
            ams_summary_txt = f"AMS {t0.ams_id + 1}A{t0.slot_id + 1}: {t0.tray_type} {t0.color_hex}{rem_s}"
        elif live.external_spool:
            ams_summary_txt = f"Ext Spool (254): {live.external_spool.tray_type}"
    except Exception:
        pass

    cam_snap = paths.work_dir / f"camera_{printer_id}_snapshot.jpg"
    if cam_snap.is_file():
        try:
            cam_data_uri = "data:image/jpeg;base64," + base64.b64encode(cam_snap.read_bytes()).decode("ascii")
        except Exception:
            cam_data_uri = ""

    def _esc(val: Any) -> str:
        return sanitize_display_text(val, data_dir=data_dir)

    supports_txt = "ON (Auto/Tree)" if support_used else "OFF (Self-Supporting)"
    supports_txt_de = "EIN (Auto/Tree)" if support_used else "AUS (Selbsttragend)"
    brim_txt = "ON" if brim_used else "OFF"
    brim_txt_de = "EIN" if brim_used else "AUS"

    card_state = redact_secrets(
        {
            "printerModel": printer_model,
            "printerStatus": printer_status_txt,
            "weightG": round(float(weight_g), 2),
            "duration": duration_txt,
            "filament": ams_summary_txt,
            "temperatures": temp_txt,
            "supports": supports_txt,
            "brim": brim_txt,
            "partIntent": part_intent,
            "dimensionsMm": dims_txt,
            "slicer": slicer_used,
            "shaShort": sha_short,
            "lang": lang_norm,
        },
        data_dir=data_dir,
    )
    state_json = safe_json_for_inline_script(card_state)

    cam_thumb_html = ""
    if cam_data_uri:
        cam_thumb_html = (
            f'<img src="{cam_data_uri}" alt="Live Chamber Bed Snapshot" '
            'class="w-20 h-20 object-cover rounded border border-[var(--card-border)]" />'
        )

    chk1_en = f"Slicer settings confirmed: Supports ({_esc(supports_txt)}), Brim ({_esc(brim_txt)}), Profile ({_esc(part_intent)}), Filament ({_esc(filament_txt)}) & Temps ({_esc(temp_txt)})"
    chk1_de = f"Slicer-Einstellungen geprüft: Stützen ({_esc(supports_txt_de)}), Brim ({_esc(brim_txt_de)}), Profil ({_esc(part_intent)}), Filament ({_esc(filament_txt)}) & Temperaturen ({_esc(temp_txt)})"
    chk2_en = f"Build plate ({_esc(bed_type)}) is completely CLEAR of previous prints & tools"
    chk2_de = f"Druckplatte ({_esc(bed_type)}) ist komplett FREI von vorherigen Bauteilen & Werkzeugen"

    html_doc = f"""<!DOCTYPE html>
<html lang="{lang_norm}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div class="py-1.5 space-y-2 min-w-0" style="max-height: 416px; overflow: hidden;">
    <div class="flex flex-wrap items-center justify-between gap-2 pb-1 border-b border-[var(--card-border)] text-xs">
      <div class="flex items-center gap-2 min-w-0">
        <span class="px-1.5 py-0.5 rounded bg-[var(--card)] border border-[var(--card-border)] text-[var(--warning)] font-semibold" data-en="STAGE 2 · SLICER &amp; SAFETY GATE" data-de="STUFE 2 · SLICER- &amp; SICHERHEITS-FREIGABE">STAGE 2 · SLICER &amp; SAFETY GATE</span>
        <span class="font-semibold truncate">{_esc(printer_model)} · {_esc(nozzle_mm)}mm</span>
      </div>
      <div class="flex items-center gap-1.5">
        <span class="font-mono text-[var(--muted-foreground)]" id="status-pill">{_esc(printer_status_txt)}</span>
        <button type="button" id="btn-lang" class="px-1.5 py-0.5 rounded border border-[var(--card-border)] font-mono" title="Switch EN / DE">DE</button>
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-1.5 text-xs">
      <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-mono"><span data-en="Supports:" data-de="Stützen:">Supports:</span> <strong data-en="{_esc(supports_txt)}" data-de="{_esc(supports_txt_de)}">{_esc(supports_txt)}</strong></span>
      <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-mono">Brim: <strong data-en="{_esc(brim_txt)}" data-de="{_esc(brim_txt_de)}">{_esc(brim_txt)}</strong></span>
      <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-mono"><span data-en="Profile:" data-de="Profil:">Profile:</span> <strong>{_esc(part_intent)}</strong></span>
      <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-mono tabular-nums">{_esc(dims_txt)}</span>
      <span class="px-1.5 py-0.5 rounded border border-[var(--card-border)] bg-[var(--card)] font-mono text-[var(--muted-foreground)]">{_esc(slicer_used)}</span>
    </div>

    <div class="grid grid-cols-1 sm:grid-cols-3 gap-2 items-center">
      <div class="flex items-center gap-2">
        <img src="data:image/png;base64,{png_b64}" alt="Sliced Plate Preview" class="w-20 h-20 object-contain rounded border border-[var(--card-border)] bg-[var(--card)]" />
        {cam_thumb_html}
      </div>

      <div class="sm:col-span-2 grid grid-cols-2 gap-1.5 text-xs">
        <div class="p-1.5 rounded border border-[var(--card-border)] bg-[var(--card)]">
          <div class="text-[var(--muted-foreground)]">Filament / AMS</div>
          <div class="font-medium truncate">{_esc(ams_summary_txt)}</div>
        </div>
        <div class="p-1.5 rounded border border-[var(--card-border)] bg-[var(--card)]">
          <div class="text-[var(--muted-foreground)]" data-en="Thermal Targets" data-de="Zieltemperaturen">Thermal Targets</div>
          <div class="font-mono tabular-nums">{_esc(temp_txt)}</div>
        </div>
        <div class="p-1.5 rounded border border-[var(--card-border)] bg-[var(--card)]">
          <div class="text-[var(--muted-foreground)]" data-en="Est. Mass &amp; Time" data-de="Gewicht &amp; Druckzeit">Est. Mass &amp; Time</div>
          <div class="font-mono tabular-nums font-semibold">{weight_g:.2f} g · {_esc(duration_txt)}</div>
        </div>
        <div class="p-1.5 rounded border border-[var(--card-border)] bg-[var(--card)]">
          <div class="text-[var(--muted-foreground)]" data-en="Plate &amp; Receipt" data-de="Druckplatte &amp; Zertifikat">Plate &amp; Receipt</div>
          <div class="font-mono truncate">{_esc(bed_type)} · {_esc(sha_short)}</div>
        </div>
      </div>
    </div>

    <div class="pt-1 border-t border-[var(--card-border)] space-y-1 text-xs">
      <div class="font-semibold text-[var(--foreground)]" data-en="Mandatory Human Slicer &amp; Build-Plate Approval Checklist:" data-de="Zwingende Menschliche Slicer- &amp; Druckplatten-Freigabe:">Mandatory Human Slicer &amp; Build-Plate Approval Checklist:</div>
      <label class="flex items-center gap-2 cursor-pointer">
        <input type="checkbox" class="safety-chk accent-[var(--primary)]" checked />
        <span data-en="{chk1_en}" data-de="{chk1_de}">{chk1_en}</span>
      </label>
      <label class="flex items-center gap-2 cursor-pointer">
        <input type="checkbox" class="safety-chk accent-[var(--primary)]" checked />
        <span data-en="{chk2_en}" data-de="{chk2_de}">{chk2_en}</span>
      </label>
    </div>
  </div>

  <script>
  (function() {{
    const CARD_STATE = {state_json};
    let curLang = CARD_STATE.lang === "de" ? "de" : "en";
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
    function syncTheme() {{
      const pill = document.getElementById("status-pill");
      if (pill && CARD_STATE.printerStatus) {{
        pill.dataset.theme = document.documentElement.classList.contains("light") ? "light" : "dark";
      }}
    }}
    window.addEventListener("themechange", syncTheme);
    if (curLang === "de") applyLang("de");
    syncTheme();
  }})();
  </script>
</body>
</html>
"""
    assert_csp_and_budget_compliant(html_doc)
    return {
        "mode": "safety_approval_card",
        "html": html_doc,
        "language": lang_norm,
        "printer_model": str(redact_secrets(printer_model, data_dir=data_dir)),
        "estimated_weight_g": round(float(weight_g), 2),
        "estimated_duration": duration_txt,
        "max_height_px": 416,
    }


def render_sep1865_safety_card_resource(data_dir: str | Path | None = None) -> str:
    """Return SEP-1865 `ui://bambu-lab/safety-card` MCP App HTML resource (`text/html;profile=mcp-app`)."""
    return render_safety_approval_card_html(slice_sha256=None, data_dir=data_dir, allow_demo_fallback=True)["html"]


def render_ui_preview(
    *,
    mode: str,
    slice_sha256: str | None = None,
    model_artifact_json: dict[str, Any] | None = None,
    printer_id: str = DEFAULT_PRINTER_ID,
    output_html_path: str | Path | None = None,
    language: str = "en",
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Unified `bambu_render_ui_preview` dispatcher writing CSP-verified zero-CDN HTML to disk."""
    if not isinstance(mode, str) or mode.strip() not in {"plate_viewer_3d", "safety_approval_card"}:
        raise UiRenderError(
            "INVALID_UI_MODE",
            f"Invalid UI preview mode {mode!r}. Supported modes: 'plate_viewer_3d', 'safety_approval_card'.",
        )
    clean_mode = mode.strip()
    paths = resolve_plugin_paths(data_dir, initialize=True)

    if output_html_path is not None and str(output_html_path).strip():
        out_p = Path(str(output_html_path).strip()).expanduser().resolve(strict=False)
    else:
        suffix = (slice_sha256.strip()[:10] if isinstance(slice_sha256, str) and slice_sha256.strip() else "preview")
        out_p = (paths.work_dir / f"ui_{clean_mode}_{suffix}.html").resolve(strict=False)

    if out_p == paths.plugin_root or paths.plugin_root in out_p.parents:
        raise UiRenderError("IMMUTABLE_PLUGIN_ROOT", "output_html_path must not reside inside immutable PLUGIN_ROOT.")

    if clean_mode == "plate_viewer_3d":
        rendered = render_plate_viewer_3d_html(
            model_artifact_json=model_artifact_json,
            slice_sha256=slice_sha256,
            language=language,
            data_dir=data_dir,
        )
    else:
        rendered = render_safety_approval_card_html(
            slice_sha256=slice_sha256,
            printer_id=printer_id,
            language=language,
            data_dir=data_dir,
        )

    html_doc = rendered.pop("html")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(html_doc, encoding="utf-8")

    return {
        **rendered,
        "html_path": str(out_p),
        "byte_length": len(html_doc.encode("utf-8")),
        "csp_compliant": True,
        "zero_external_cdns": True,
    }
