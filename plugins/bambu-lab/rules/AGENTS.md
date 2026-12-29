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
- **Redaction & serial masking**: Always scrub credentials to `[REDACTED]` and display printer serial numbers only in masked form (`serial_masked`, e.g., `01P***456`).

## 3. Dual-Path CAD / Blender Interop & Mandatory 10-Point Printability + Visual QA

- **Authoring & Interop**:
  - Accept existing `.step`/`.stp`, `.3mf`, `.stl`, `.obj`, `.glb`/`.gltf`, `.ply`, `.blend`, `.scad`, or `.FCStd` files directly.
  - Interoperate seamlessly with connected `cad` (`CAD and Simulation`), `blender`, `tripo-3d`, or `meshy` plugins when enabled (or offer `<plugin-card catalog-id="cad"></plugin-card>` / `<plugin-card catalog-id="blender"></plugin-card>` when external authoring is requested).
  - Use built-in `bambu_generate_parametric_cad` (`build123d`, `openscad`, `freecad`) or `bambu_blender_headless_build` when operating standalone.
- **Mandatory Pre-Slice QA Gate**:
  - **Never slice an unverified model.** Always run `bambu_ingest_and_verify_model` before slicing to enforce millimeter unit scale (`1000x`/`25.4x` trap detection), `z_min = 0.0` bed seating, 2-manifold watertightness repair, positive volume, target Bambu build-envelope & exclusion-zone fit, flat bed contact (`>= 25 mm²`), overhang/bridge analysis, minimum wall thickness, multi-part clearance, and 3MF extruder assignments.
  - Visually inspect the generated 6-panel diagnostic contact sheet PNG (`contact_sheet_png_path`) using `view_file` to verify geometry, orientation, and overhang heatmap before proceeding to slicing.

## 4. Flattened Profile Slicing & 10-Point `.gcode.3mf` Forensic Validation

- **Default Target Hardware**: Default to **`Bambu Lab P2S`** (`model_id: "N7"`, `0.4 mm` nozzle, `256 x 256 x 256 mm` build volume, `Textured PEI Plate`, process `0.20mm Standard @BBL P2S`, filament `Bambu PLA Basic @BBL P2S`) unless the user selects another supported Bambu fleet model (`X1C` `BL-P001`, `X1E` `C13`, `P1S` `C12`, `P1P` `C11`, `A1` `N2S`, `A1 Mini` `N1`, `H2S` `O1S`, `H2D` `O1D`).
- **Always slice via `bambu_auto_slice_and_audit`**:
  - Flattens 3-layer `inherits` -> `include` -> leaf BBL JSON profiles prior to CLI slicing, preventing the Bambu Studio `02.08` CLI profile-inheritance bug (`density=0`, `200x200` fallback bed, missing machine G-code templates, and `#9699` double-quote `compatible_printers`).
  - Applies 8-archetype part-intent rules (`draft`, `standard`, `structural`, `fine_detail`, `flexible_tpu`, `high_temp_engineering`, `watertight_container`, `multi_color_batch`).
  - Runs the 10-point `firma_3mf.py`-grade `.gcode.3mf` forensic audit: ZIP structure, `plate_1.gcode` MD5 integrity, `value=""...""` XML sanitization, empty-`weight` fallback (`used_m * 2.40528 * density`), `printer_model_id` & nozzle match, `outside == "false"` & Z/bed bounds, manifold & mass-flow plausibility (`2–60 g/h`), thermal safety bounds, and `Metadata/plate_1.png` (`512x512`) thumbnail backfill.
  - Emits a cryptographic `ForensicSliceReceipt` (`slice_sha256`) at `${PLUGIN_DATA}/receipts/<slice_sha256>.json`.

## 5. Zero-CDN 3D Preview & Defense-in-Depth Hardware Safety Gate

- **Mandatory Pre-Flight Preview & Readiness Check**: Before calling `bambu_start_print`:
  1. Render the zero-CDN interactive 3D build-plate preview (`mode="plate_viewer_3d"`) and Pre-Flight Safety Approval Card (`mode="safety_approval_card"`) via `bambu_render_ui_preview`. All generated HTML must obey CSP (zero external CDNs except optional `https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js`; inline `<agent-embed>` height `<= 420px`, never `100vh`/`h-screen`).
  2. Check `bambu_get_printer_state`: confirm the printer is `IDLE`, LAN-Only Developer Mode (`print.fun & 0x20000000`) is active when using `lan_direct`, compatible AMS slots or external spool (`vt_tray` `254`) match the slice's filament requirements, and no blocking HMS faults are active. Optionally capture a bed snapshot with `bambu_capture_camera_snapshot`.
  3. **Mandatory Two-Phase Human Approval (Never Auto-Start Without Explicit Human Turn Approval)**: Even if the user's initial prompt says *"create X, slice it, and print it directly"*, **never** call `bambu_start_print(..., human_confirmed=True)` in the same turn before the user has seen the preview and explicitly approved it:
     - **Phase 1 (Explicit Chat Approval After Slicing & Preview)**: Complete CAD/ingest/QA and `bambu_auto_slice_and_audit`, present the **3D Build-Plate Viewer** (`plate_viewer_3d`), **Pre-Flight Safety Approval Card** (`safety_approval_card`), and (when connected) a fresh **camera snapshot** in chat, then stop and ask the user to confirm dimensions, supports, filament/AMS slot, temperatures, and a clear build plate.
     - **Phase 2 (Uncacheable Antigravity App Dialog via `PreToolUse` `force_ask`)**: Only after the user explicitly replies with approval in chat may you call `bambu_start_print(..., human_confirmed=True)`. `hooks.json` (`scripts/pre_print_safety_hook.py`) then cryptographically verifies `${PLUGIN_DATA}/receipts/<slice_sha256>.json` and the `.gcode.3mf` file and enforces `{"decision": "force_ask", ...}` (a native Allow/Deny confirmation dialog in the Antigravity App that cannot be bypassed even in Auto/Turbo mode).
- **Root `PreToolUse` Safety Hook Compliance**:
  - `hooks.json` (`scripts/pre_print_safety_hook.py`) cryptographically re-verifies `${PLUGIN_DATA}/receipts/<slice_sha256>.json` and the live on-disk `.gcode.3mf` SHA-256, denying any unverified/modified slice or raw command (`bambu_send_raw_command`) and enforcing `force_ask` before any print start, resume, speed change, or object skip.
  - Never attempt to forge, edit, or bypass `ForensicSliceReceipt` files.
  - Execute emergency `bambu_control_print(action="stop")` or `bambu_control_print(action="pause")` immediately whenever the user requests halting or pausing a print.

## 6. Empirical Print Outcome Calibration (`gedruckt`)

- When the user reports physical print results (including `firma.sh` shorthand such as `gedruckt P007 ok 41g 1h50` or `gedruckt P007 fehl 41g 1h50`), call `bambu_record_print_outcome` to persist the outcome to `${PLUGIN_DATA}/print_history.jsonl`, update empirical weight/time calibration factors, and provide concrete CAD or slicer remediation guidance on failures.
