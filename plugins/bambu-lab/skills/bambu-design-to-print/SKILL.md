---
name: bambu-design-to-print
description: >-
  Orchestrate end-to-end 3D product design in parametric CAD or Blender,
  10-point printability and 6-panel visual QA, Bambu Studio slicing, 3D G-code
  layer preview (EN/DE), and human-gated printing on Bambu Lab 3D printers.
  Use when the user asks to create, model, customize, preview, or 3D-print an
  object from natural language or existing CAD/mesh files.
license: MIT
compatibility: Python 3.10+ on Linux or macOS; optional Bambu Studio / OrcaSlicer, OpenSCAD, FreeCAD, Blender
---

# Bambu Lab Design-to-Print Orchestrator (`bambu-design-to-print`)

Use this skill whenever the user describes an object, bracket, enclosure, replacement part, or artistic model in natural language (German or English) and wants to design, slice, preview, and 3D-print it on a **Bambu Lab** printer (defaulting to **`Bambu Lab P2S`**, `0.4 mm` nozzle, `256 × 256 × 256 mm` build volume, `Bambu PLA Basic`). Follow the 3-stage human approval specification in [`references/approval-gates.md`](./references/approval-gates.md).

## Step-by-Step Autonomous Workflow

1. **Bootstrap & Discover Active Environment**:
   - Call `bambu_setup_environment()` once if tool availability or printer configuration is unknown; if `ready` is `false` on a fresh machine, call `bambu_setup_environment(install_missing_python_deps=True)` once to provision `${PLUGIN_DATA}/venv`.
   - Check active printer connectivity and loaded AMS / external spool (`vt_tray` `254`) filament via `bambu_get_printer_state(printer_id="default")` (see [`bambu-printer-connect`](../bambu-printer-connect/SKILL.md) for zero-restart `prompt_access_code_gui=True` local desktop pairing, remote `<credential-card>` fallback, and transport switching).

2. **Choose the Optimal 3D Modeling Backend (Dual-Path Interop)**:
   - **External Antigravity CAD / 3D Plugins First**: If a dedicated CAD, OpenSCAD, FreeCAD, Blender, Tripo-3D, or Meshy MCP tool is connected in the workspace and fits the part, invoke it and pass its output `.step`, `.3mf`, `.stl`, `.obj`, `.glb`, or `.blend` file directly into `bambu_ingest_and_verify_model`.
   - **Built-In Mechanical / Parametric Parts (`build123d` / `cadquery` / `openscad` / `freecad`)**:
     - Call `bambu_generate_parametric_cad(engine="build123d", part_name=..., parameters=..., code=...)`.
     - Design strictly in **millimeters (`mm`)**, seat the primary flat contact face at **`Z = 0`**, fillet stress risers (`>= 1.0 mm`), chamfer underside ledges at `45°` to eliminate unnecessary supports, and use empirical clearance offsets (`+0.15 mm` press fit, `+0.25 mm` slip fit, `+0.40 mm` free clearance).
   - **Built-In Sculptural / Organic Parts (`blender -b`)**:
     - Call `bambu_blender_headless_build(part_name=..., target_mm_extents=[...], python_code=...)`.

3. **Stage 1 — Mandatory 10-Point Printability, Graphical 3D Viewer & Human Design Approval Gate (BEFORE Slicing)**:
   - Call `bambu_ingest_and_verify_model(input_path=..., printer_model=..., quantity=..., auto_orient=True, auto_repair=True)`.
   - **MANDATORY VISUAL CHECK**: Inspect `contact_sheet_png_path` (`1600 × 1066` 6-panel orthographic + isometric + bottom footprint + `>45°` overhang heatmap) using `view_file`. Fix CAD/Blender scripts (up to 3 self-healing iterations) if `printability.passed` is `false` or defects appear.
   - Render the interactive 3D Build-Plate Viewer via `bambu_render_ui_preview(mode="plate_viewer_3d", model_artifact_json=artifact)` and embed it graphically in chat (`<agent-embed>` / artifact HTML + 6-panel PNG), highlighting `Supports: Recommended / Not Needed` and `Brim: Recommended / Optional`.
   - **MANDATORY HUMAN STOP #1 (Design Gate)**: Present the graphical 3D model, exact dimensions (`X × Y × Z mm`), and recommended print settings (filament, `part_intent`, supports ON/OFF, brim ON/OFF). **Stop and wait for the human to approve the 3D design** (or request geometry tweaks / slicer preferences) before calling `bambu_auto_slice_and_audit`!

4. **Stage 2 — Automatic Slicing, 10-Point `.gcode.3mf` Audit & Graphical Slicer/Supports Cockpit** (see [`bambu-dfm-and-slicing`](../bambu-dfm-and-slicing/SKILL.md)):
   - Once the user approves Stage 1, select the confirmed `part_intent` (`"draft"`, `"standard"`, `"structural"`, `"fine_detail"`, `"flexible_tpu"`, `"high_temp_engineering"`, `"watertight_container"`, or `"multi_color_batch"`) and any user `overrides` (e.g. `enable_support`, `support_type`, `brim_type`, `sparse_infill_density`).
   - Call `bambu_auto_slice_and_audit(model_path=artifact["canonical_stl_path"], printer_model=..., part_intent=..., quantity=..., overrides=..., nozzle_diameter_mm=...)` and retain the cryptographic `slice_sha256` receipt.
   - Render the graphical **Stage 2 Slicer & Safety Cockpit** (`bambu_render_ui_preview(mode="safety_approval_card", slice_sha256=slice_sha256, printer_id="default")`) and sliced 3D plate (`bambu_render_ui_preview(mode="plate_viewer_3d", slice_sha256=slice_sha256)`), plus a fresh live bed check (`bambu_capture_camera_snapshot(printer_id="default")`) when online.
   - **MANDATORY HUMAN STOP #2 (Slicer & Supports Gate)**: Embed the graphical Slicer & Safety Cockpit in chat so the user visually confirms **Supports (`ON/OFF`), Brim (`ON/OFF`), Profile (`part_intent`), Filament/AMS slot, Nozzle/Bed temperatures, Weight (`g`), Duration, Sliced Thumbnail, and Clear Build Plate**. If the user wants adjustments (e.g. tree supports on/off, thicker infill), re-slice and show the updated graphical card. **Wait for explicit Stage 2 human confirmation before printing!**

5. **Stage 3 — Gated Print Dispatch (`PreToolUse` `force_ask`) or Air-Gap `.gcode.3mf` Export**:
   - **Live LAN / Local Bridge**: Only after explicit Stage 2 user confirmation, call `bambu_start_print(slice_sha256=slice_sha256, printer_id="default", use_ams=..., ams_slot_mapping=..., human_confirmed=True)` (which also triggers the uncacheable native Antigravity App `force_ask` confirmation dialog).
   - **Air-Gap / Local Slicer Handoff (`offline_3mf`)**: Call `bambu_export_offline_3mf(slice_sha256=slice_sha256, part_id="PART01", version=1, open_in_bambu_studio=..., open_in_bambu_connect=...)` to write `<ID>_v<n>.gcode.3mf` + `<ID>_v<n>.stl` into `druckdateien/` — pass `open_in_bambu_studio=True` (Linux & macOS) or `open_in_bambu_connect=True` (`bambu-connect://import-file`, macOS 13+) whenever the user asks in chat to open the finished plate directly in Bambu Studio or Bambu Connect.
   - **Post-Print Empirical Feedback (`gedruckt`)**: When the user reports real print weight/time or fit feedback (e.g. `gedruckt PART01 ok 41g 1h50` or `fehl`), call `bambu_record_print_outcome(...)` to calibrate future estimates and generate targeted v2 CAD/slicer fixes.
