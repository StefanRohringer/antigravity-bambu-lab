# Bambu Lab 3D Print Studio (`bambu-lab`) — Operational & Hardware Safety Rules

These rules govern every 3D modeling, slicing, preview, and Bambu Lab printer operation when the `bambu-lab` plugin is active.

## 1. MCP-First Execution, Automatic Cold-Start Venv Setup & `${PLUGIN_ROOT}` / `${PLUGIN_DATA}` Isolation

- **Prefer `bambu_*` MCP tools** over ad-hoc shell invocations. Start onboarding, discovery, or diagnostic turns with `bambu_setup_environment` (plus `bambu_discover_printers` to find Bambu Lab printers on Wi-Fi/LAN and `bambu_get_printer_state` to inspect status & AMS slots).
- **Automatic First-Chat-Call Venv Provisioning (Zero Restart Needed)**:
  - On a fresh user machine (e.g. local Antigravity Desktop App installed without `--bootstrap`), `bambu_mcp_server.py` boots in pure Python stdlib. If `bambu_setup_environment()` reports `ready: false` (or if any tool returns `MISSING_RUNTIME_DEPENDENCIES`), immediately invoke `bambu_setup_environment(install_missing_python_deps=True)` once to provision `${PLUGIN_DATA}/venv` — then continue directly with CAD/slicing/printing in the **same chat session** (never ask the user to restart Antigravity, because `bambu_mcp_server.py` automatically delegates subsequent calls to `${PLUGIN_DATA}/venv`).
- **Immutable `${PLUGIN_ROOT}`**: Treat `${PLUGIN_ROOT}` as strictly read-only and zero-bytecode at runtime. Never write virtual environments, `__pycache__`, temporary meshes, `.gcode.3mf` slices, receipts, or configuration files inside `${PLUGIN_ROOT}`.
- **Writable `${PLUGIN_DATA}`**: Store all mutable runtime artifacts exclusively under `${PLUGIN_DATA}` (defaulting to `~/.local/share/antigravity-bambu-lab` when `PLUGIN_DATA` is unset):
  - `${PLUGIN_DATA}/venv/` — isolated Python runtime (`build123d==0.12.0`, `cadquery==2.8.0`, `cadquery-ocp==7.9.3.1.1`, `trimesh`, `manifold3d`, `shapely`, `scipy`, `matplotlib`, `paho-mqtt`, `mcp<2`)
  - `${PLUGIN_DATA}/secrets/` — `0700` directory containing `0600` Fernet-encrypted credentials
  - `${PLUGIN_DATA}/receipts/<slice_sha256>.json` — cryptographic `ForensicSliceReceipt` records
  - `${PLUGIN_DATA}/work/` — scratch CAD, mesh repair, and slicing workspaces
  - `${PLUGIN_DATA}/druckdateien/` — Air-Gap (`offline_3mf`) handoff directory (`<part_id>_v<version>.gcode.3mf` + `.stl`)
  - `${PLUGIN_DATA}/printers.json` — zero-secret printer profiles
  - `${PLUGIN_DATA}/print_history.jsonl` — empirical `gedruckt` outcome & calibration log
- Never read or modify `~/.gemini/config/*` directly (sandbox-protected).

## 2. Zero-Leak Credential & Serial Number Discipline

- **Zero plaintext secrets in chat or files**: Never ask the user to paste `BAMBU_LAN_ACCESS_CODE`, `BAMBU_BRIDGE_TOKEN`, or `BAMBU_CLOUD_TOKEN` in chat, and never pass raw credentials on CLI command lines or persist them in `printers.json`, slice receipts, logs, or HTML previews.
- **Prompting for missing secrets**: When a printer credential is missing, emit `<credential-card kind="raw_secret" label="Bambu LAN Access Code" env-var="BAMBU_LAN_ACCESS_CODE" reason="Authenticate TLS MQTT (:8883) and Implicit FTPS (:990) to your Bambu Lab printer"></credential-card>` on its own line (use `BAMBU_BRIDGE_TOKEN` or `BAMBU_CLOUD_TOKEN` when applicable). **Never** use `kind="http_secret"` for non-HTTP raw TLS MQTT (`:8883`) or Implicit FTPS (`:990`).
- **Rotating / changing the LAN Access Code anytime**: Users can regenerate their 8-character LAN Access Code on the Bambu touchscreen at any time (immediately invalidating old codes). On `MQTT_AUTH_FAILED`, `FTPS_AUTH_FAILED`, `CAMERA_AUTH_FAILED`, or whenever the user asks to change/reset their code, call `bambu_configure_printer(printer_id="default", rotate_access_code=True)` (which purges the old `0600` Fernet `.enc` secret while preserving `printer_ip`/model/mode) and emit a fresh `<credential-card kind="raw_secret" env-var="BAMBU_LAN_ACCESS_CODE" ...>` — once entered, all live LAN tools also hot-rotate and re-encrypt the new code automatically.
- **Redaction & serial masking**: Always scrub credentials to `[REDACTED]` and display printer serial numbers only in masked form (`serial_masked`, e.g., `01P***456`).

## 3. Dual-Path CAD / Blender Interop & Mandatory 10-Point Printability + Visual QA

- **Authoring & Interop**:
  - Accept existing `.step`/`.stp`, `.3mf`, `.stl`, `.obj`, `.glb`/`.gltf`, `.ply`, `.blend`, `.scad`, or `.FCStd` files directly.
  - Interoperate seamlessly with connected `cad` (`CAD and Simulation`), `blender`, `tripo-3d`, or `meshy` plugins when enabled (or offer `<plugin-card catalog-id="cad"></plugin-card>` / `<plugin-card catalog-id="blender"></plugin-card>` when external authoring is requested).
  - Use built-in `bambu_generate_parametric_cad` (`build123d`, `openscad`, `freecad`) or `bambu_blender_headless_build` when operating standalone.
- **Mandatory Pre-Slice QA & Stage 1 Graphical Design Approval Gate**:
  - **Never slice an unverified or unapproved newly authored model.** Always run `bambu_ingest_and_verify_model` to enforce millimeter unit scale (`1000x`/`25.4x` trap detection), `z_min = 0.0` bed seating, 2-manifold watertightness repair, positive volume, target Bambu build-envelope & exclusion-zone fit, flat bed contact (`>= 25 mm²`), overhang/bridge analysis, minimum wall thickness, multi-part clearance, and 3MF extruder assignments.
  - Visually inspect `contact_sheet_png_path` using `view_file`, then render the interactive 3D Build-Plate Viewer via `bambu_render_ui_preview(mode="plate_viewer_3d", model_artifact_json=...)` and display it graphically in chat (copying the HTML to the conversation artifact directory and embedding via `<agent-embed>` when supported, alongside the 6-panel PNG).
  - **Stage 1 Human Stop (CAD / Blender Approval Before Slicing)**: Whenever a new 3D model was generated or modified in CAD/Blender, **stop after presenting the graphical 3D viewer** and proposed print settings (filament, `part_intent`, supports ON/OFF, brim ON/OFF). Wait for the human to approve the 3D geometry (or request design tweaks / custom support & infill settings) **before** calling `bambu_auto_slice_and_audit` (only skip Stage 1 if the user provided an existing mesh file and explicitly asked to slice immediately).

## 4. Flattened Profile Slicing & 10-Point `.gcode.3mf` Forensic Validation

- **Default Target Hardware**: Default to **`Bambu Lab P2S`** (`model_id: "N7"`, `0.4 mm` nozzle, `256 x 256 x 256 mm` build volume, `Textured PEI Plate`, process `0.20mm Standard @BBL P2S`, filament `Bambu PLA Basic @BBL P2S`) unless the user selects another supported Bambu fleet model (`X1C` `BL-P001`, `X1E` `C13`, `P1S` `C12`, `P1P` `C11`, `A1` `N2S`, `A1 Mini` `N1`, `H2S` `O1S`, `H2D` `O1D`).
- **Always slice via `bambu_auto_slice_and_audit`**:
  - Flattens 3-layer `inherits` -> `include` -> leaf BBL JSON profiles prior to CLI slicing, preventing the Bambu Studio `02.08` CLI profile-inheritance bug (`density=0`, `200x200` fallback bed, missing machine G-code templates, and `#9699` double-quote `compatible_printers`).
  - Applies 8-archetype part-intent rules (`draft`, `standard`, `structural`, `fine_detail`, `flexible_tpu`, `high_temp_engineering`, `watertight_container`, `multi_color_batch`).
  - Runs the 10-point `.gcode.3mf` forensic audit: ZIP structure, `plate_1.gcode` MD5 integrity, `value=""...""` XML sanitization, empty-`weight` fallback (`used_m * 2.40528 * density`), `printer_model_id` & nozzle match, `outside == "false"` & Z/bed bounds, manifold & mass-flow plausibility (`2–60 g/h`), thermal safety bounds, and `Metadata/plate_1.png` (`512x512`) thumbnail backfill.
  - Emits a cryptographic `ForensicSliceReceipt` (`slice_sha256`) at `${PLUGIN_DATA}/receipts/<slice_sha256>.json`.

## 5. Zero-CDN Graphical Cockpit & 3-Stage Human-in-the-Loop Hardware Safety Gate

- **Mandatory Stage 2 Graphical Slicer & Supports Approval Gate**: After `bambu_auto_slice_and_audit` succeeds and **before** calling `bambu_start_print`:
  1. Render both the sliced 3D build-plate preview (`mode="plate_viewer_3d"`, `slice_sha256=...`) and the graphical **Stage 2 Slicer & Pre-Flight Safety Card** (`mode="safety_approval_card"`, `slice_sha256=...`) via `bambu_render_ui_preview`, embedding them graphically in chat (`<agent-embed>` / HTML artifact, obeying CSP with zero external CDNs except optional `https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js`, height `<= 420px`, never `100vh`/`h-screen`).
  2. Check `bambu_get_printer_state` (confirming `IDLE`, LAN-Only Developer Mode `print.fun & 0x20000000` for `lan_direct`, compatible AMS slots or external spool `vt_tray` `254`, and zero fatal HMS faults) and capture a live bed snapshot with `bambu_capture_camera_snapshot` when online.
  3. **Stage 2 Human Stop (Slicer, Supports & Print Settings Approval)**: **Never** call `bambu_start_print(..., human_confirmed=True)` in the same turn as slicing. Present the graphical Slicer & Safety Card showing **Supports (`ON/OFF`), Brim (`ON/OFF`), Profile (`part_intent`), Dimensions, Filament/AMS slot, Nozzle/Bed temperatures, Mass (`g`), Duration, Plate Thumbnail, and Live Camera Snapshot**, then stop and wait for explicit human confirmation (if the user asks to change supports, brim, infill, or filament, re-slice and display the updated graphical card).
  4. **Stage 3 (Uncacheable Antigravity App Dialog via `PreToolUse` `force_ask`)**: Only after the user explicitly approves Stage 2 in chat may you call `bambu_start_print(..., human_confirmed=True)`. `hooks.json` (`scripts/pre_print_safety_hook.py`) cryptographically verifies `${PLUGIN_DATA}/receipts/<slice_sha256>.json` and the `.gcode.3mf` SHA-256 and enforces `{"decision": "force_ask", ...}` (a native Allow/Deny dialog in the Antigravity App that cannot be bypassed even in Auto/Turbo mode).
- **Root `PreToolUse` Safety Hook Compliance**:
  - `hooks.json` (`scripts/pre_print_safety_hook.py`) cryptographically re-verifies `${PLUGIN_DATA}/receipts/<slice_sha256>.json` and the live on-disk `.gcode.3mf` SHA-256, denying any unverified/modified slice or raw command (`bambu_send_raw_command`) and enforcing `force_ask` before any print start, resume, speed change, or object skip.
  - Never attempt to forge, edit, or bypass `ForensicSliceReceipt` files.
  - Execute emergency `bambu_control_print(action="stop")` or `bambu_control_print(action="pause")` immediately whenever the user requests halting or pausing a print.

## 6. Empirical Print Outcome Calibration (`gedruckt`)

- When the user reports physical print results (including CLI shorthand such as `gedruckt PART01 ok 41g 1h50` or `gedruckt PART01 fehl 41g 1h50`), call `bambu_record_print_outcome` to persist the outcome to `${PLUGIN_DATA}/print_history.jsonl`, update empirical weight/time calibration factors, and provide concrete CAD or slicer remediation guidance on failures.
