# 3-Stage Human Approval & Hardware Safety Gates

Every physical 3D print workflow orchestrated by `bambu-design-to-print` enforces three sequential, human-verified gates:

| Stage | Artifact Shown to User | What the Human Confirms | Hard Enforcement |
| :--- | :--- | :--- | :--- |
| **Stage 1 — 3D Design Gate** | Interactive 3D Build-Plate Viewer (`plate_viewer_3d`, `EN / DE`) + 6-panel `1600 × 1066` orthographic/overhang PNG | Exact `X × Y × Z mm` dimensions, wall geometry, orientation (`Z = 0`), and initial support/brim recommendation | Agent stops before calling `bambu_auto_slice_and_audit` until the user approves the 3D design or requests geometry edits |
| **Stage 2 — Slicer & Supports Gate** | Sliced 3D G-code Layer Viewer (`Layer 1..N` slider, color-coded outer/inner walls, infill, green supports, cyan brim) + Pre-Flight Safety Cockpit (`safety_approval_card`, `EN / DE`) + live camera snapshot | Supports (`ON/OFF`, `normal`/`tree`), Brim (`ON/OFF`), `part_intent` profile, AMS/external filament slot, nozzle/bed temperatures, weight (`g`), duration, and clear PEI build plate | Cryptographic `ForensicSliceReceipt` (`slice_sha256`) stored in `${PLUGIN_DATA}/receipts/<sha256>.json` after passing all 10 forensic `.gcode.3mf` checks |
| **Stage 3 — Hardware Print Gate** | Native Antigravity App `PreToolUse` `force_ask` confirmation modal | Final authorization to heat nozzle/bed and start motion on the Bambu Lab printer | `hooks.json` (`./scripts/pre_print_safety_hook.py`) recomputes disk SHA-256 on every invocation; denies unverified/tampered files and returns `force_ask` on verified starts (`pause` / `stop` / `light_*` remain instant `allow`) |
