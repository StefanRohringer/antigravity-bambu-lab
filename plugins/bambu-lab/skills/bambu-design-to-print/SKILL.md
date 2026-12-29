---
name: bambu-design-to-print
description: End-to-end natural-language 3D product design, CAD/Blender generation, 6-panel visual inspection, printability verification, automatic Bambu Studio slicing, interactive 3D preview, and gated physical printing on Bambu Lab 3D printers (P2S default + X1/P1/A1/H2 fleet).
---

# Bambu Lab Design-to-Print Orchestrator (`bambu-design-to-print`)

Use this skill whenever the user describes an object, bracket, enclosure, replacement part, or artistic model in natural language (German or English) and wants to design, slice, preview, and 3D-print it on a **Bambu Lab** printer (defaulting to **`Bambu Lab P2S`**, `0.4 mm` nozzle, `256 × 256 × 256 mm` build volume, `Bambu PLA Basic`).

## Step-by-Step Autonomous Workflow

1. **Bootstrap & Discover Active Environment**:
   - Call `bambu_setup_environment()` once if tool availability or printer configuration is unknown; if `ready` is `false` on a fresh machine, call `bambu_setup_environment(install_missing_python_deps=True)` once to provision `${PLUGIN_DATA}/venv`.
   - Check active printer connectivity and loaded AMS / external spool (`vt_tray` `254`) filament via `bambu_get_printer_state(printer_id="default")` (see [`bambu-printer-connect`](../bambu-printer-connect/SKILL.md) for safe `<credential-card>` onboarding and transport switching).

2. **Choose the Optimal 3D Modeling Backend (Dual-Path Interop)**:
   - **External Antigravity CAD / 3D Plugins First**: If a dedicated CAD, OpenSCAD, FreeCAD, Blender, Tripo-3D, or Meshy MCP tool is connected in the workspace and fits the part, invoke it and pass its output `.step`, `.3mf`, `.stl`, `.obj`, `.glb`, or `.blend` file directly into `bambu_ingest_and_verify_model`.
   - **Built-In Mechanical / Parametric Parts (`build123d` / `cadquery` / `openscad` / `freecad`)**:
     - Call `bambu_generate_parametric_cad(engine="build123d", part_name=..., parameters=..., code=...)`.
     - Design strictly in **millimeters (`mm`)**, seat the primary flat contact face at **`Z = 0`**, fillet stress risers (`>= 1.0 mm`), chamfer underside ledges at `45°` to eliminate unnecessary supports, and use empirical clearance offsets (`+0.15 mm` press fit, `+0.25 mm` slip fit, `+0.40 mm` free clearance).
   - **Built-In Sculptural / Organic Parts (`blender -b`)**:
     - Call `bambu_blender_headless_build(part_name=..., target_mm_extents=[...], python_code=...)`.

3. **Mandatory 10-Point Printability & 6-Panel Visual QA**:
   - Call `bambu_ingest_and_verify_model(input_path=..., printer_model=..., quantity=..., auto_orient=True, auto_repair=True)`.
   - **MANDATORY VISUAL CHECK**: Inspect the returned `contact_sheet_png_path` (`1600 × 1066` 6-panel orthographic + isometric + bottom footprint + `>45°` overhang heatmap) using `view_file`!
   - If `printability.passed` is `false` or visual inspection reveals floating geometry, collapsed holes, wafer-thin walls (`< 0.8 mm`), or poor bed contact, **fix the CAD/Blender script and re-verify before slicing** (up to 3 self-healing iterations).

4. **Automatic Slicing & 10-Point `.gcode.3mf` Forensic Audit** (see [`bambu-dfm-and-slicing`](../bambu-dfm-and-slicing/SKILL.md)):
   - Select the best `part_intent` (`"draft"`, `"standard"`, `"structural"`, `"fine_detail"`, `"flexible_tpu"`, `"high_temp_engineering"`, `"watertight_container"`, or `"multi_color_batch"`).
   - Call `bambu_auto_slice_and_audit(model_path=artifact["canonical_stl_path"], printer_model=..., part_intent=..., quantity=..., nozzle_diameter_mm=...)`.
   - Confirm `checks_passed == true` and retain the cryptographic `slice_sha256` receipt.

5. **Interactive 3D Preview & Pre-Flight Safety Approval Card**:
   - Render `bambu_render_ui_preview(mode="plate_viewer_3d", model_artifact_json=artifact)` and `bambu_render_ui_preview(mode="safety_approval_card", slice_sha256=slice_sha256, printer_id="default")`.
   - If the printer is online in `lan_direct` or `local_bridge` mode, capture a live bed check via `bambu_capture_camera_snapshot(printer_id="default")` and inspect it with `view_file` to confirm the build plate is clear.
   - Present weight (`g`), duration, filament slot/color, temperatures, and build-plate clearance checklist to the user and **wait for explicit user confirmation**.

6. **Gated Print Dispatch or Air-Gap `.gcode.3mf` Export**:
   - **Live LAN / Local Bridge**: After explicit user confirmation, call `bambu_start_print(slice_sha256=slice_sha256, printer_id="default", use_ams=..., ams_slot_mapping=..., human_confirmed=True)`.
   - **Air-Gap / `firma.py` Handoff (`offline_3mf`)**: Call `bambu_export_offline_3mf(slice_sha256=slice_sha256, part_id="P001", version=1)` to write `<ID>_v<n>.gcode.3mf` + `<ID>_v<n>.stl` into `druckdateien/`.
   - **Post-Print Empirical Feedback (`gedruckt`)**: When the user reports real print weight/time or fit feedback (e.g. `gedruckt P007 ok 41g 1h50` or `fehl`), call `bambu_record_print_outcome(...)` to calibrate future estimates and generate targeted v2 CAD/slicer fixes.
