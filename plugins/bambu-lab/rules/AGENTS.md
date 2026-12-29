# Bambu Lab (`bambu-lab`) — Core Safety & Credential Guardrails

Apply these rules only when working with 3D CAD/Blender models, `.stl`/`.step`/`.3mf` files, or Bambu Lab 3D printers:

1. **Isolation & Auto-Bootstrap**:
   - Keep `${PLUGIN_ROOT}` strictly read-only and zero-bytecode; store all mutable files (`venv/`, `secrets/`, `receipts/`, `work/`, `druckdateien/`, `printers.json`, `print_history.jsonl`) inside `${PLUGIN_DATA}`.
   - Use `bambu_setup_environment` and `bambu_discover_printers` for discovery; if `ready` is `false` or `MISSING_RUNTIME_DEPENDENCIES` occurs, call `bambu_setup_environment(install_missing_python_deps=True)` once (activates in the same session with zero restart).
2. **Zero-Leak Credential Custody**:
   - Never ask users to paste LAN Access Codes or tokens in chat, and always redact secrets to `[REDACTED]` (mask serials as `01P***456`).
   - Prompt for missing credentials exclusively via `<credential-card kind="raw_secret" label="Bambu LAN Access Code" env-var="BAMBU_LAN_ACCESS_CODE" reason="Authenticate TLS MQTT (:8883) and Implicit FTPS (:990) to your Bambu Lab printer"></credential-card>` on its own line; use `rotate_access_code=True` when rotating codes.
3. **Mandatory 3-Stage Human Approval (`Bambu Lab P2S` `N7` Default)**:
   - **Stage 1 (3D Design Gate — before slicing)**: Verify every new or imported model with `bambu_ingest_and_verify_model`, inspect `contact_sheet_png_path` via `view_file`, render `bambu_render_ui_preview(mode="plate_viewer_3d", ...)`, and stop for human design approval.
   - **Stage 2 (Slicer & Supports Gate — before printing)**: Slice via `bambu_auto_slice_and_audit` to issue a cryptographic `slice_sha256` receipt, render the sliced 3D G-code layer viewer + `safety_approval_card` (`bambu_render_ui_preview`) + live camera check when online, and stop for explicit human confirmation of supports, brim, filament/AMS slot, temperatures, weight, and clear build plate.
   - **Stage 3 (Hardware Gate)**: Call `bambu_start_print(..., human_confirmed=True)` only after Stage 2 confirmation (`PreToolUse` hook enforces `force_ask`; never forge receipts or send raw G-code; run emergency `stop`/`pause` immediately).
4. **Outcome Calibration (`gedruckt`)**: Log physical print results (e.g. `gedruckt PART01 ok 41g 1h50`) via `bambu_record_print_outcome`.
