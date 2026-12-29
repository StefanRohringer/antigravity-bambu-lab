# Security & Hardware Safety Policy

## 1. Physical 3D-Printer Hardware Safety Architecture

Because 3D printers operate high-temperature heaters (`up to 320 °C` nozzle / `120 °C` bed) and motorized axes, `bambu-lab` enforces defense-in-depth human-in-the-loop controls:

1. **Stage 1 — Graphical 3D Design Gate**: Newly generated CAD/Blender models pause for human visual inspection in an offline zero-CDN 3D viewer before slicing.
2. **Stage 2 — Graphical Slicer, Supports & Pre-Flight Safety Gate**: Sliced `.gcode.3mf` plates must pass a 10-point forensic integrity & thermal-envelope check (`ForensicSliceReceipt`, `slice_sha256`) and pause for explicit human approval of supports, brim, filament/AMS mapping, temperatures, mass/duration, and build-plate clearance.
3. **Stage 3 — Uncacheable Native App Hook (`PreToolUse` → `force_ask`)**: `hooks.json` (`plugins/bambu-lab/scripts/pre_print_safety_hook.py`) cryptographically re-verifies the on-disk `.gcode.3mf` SHA-256 digest before every `bambu_start_print` call (`deny` on mismatch or raw G-code commands; `force_ask` native confirmation dialog on valid receipts).
4. **Zero-Delay Emergency Controls**: `pause` and `stop` commands bypass confirmation prompts (`allow`) so prints can be halted immediately.

## 2. Credential & Privacy Protection

- **Zero Plaintext Secrets**: LAN Access Codes (`BAMBU_LAN_ACCESS_CODE`), Local Bridge tokens (`BAMBU_BRIDGE_TOKEN`), and printer serial numbers are never written in plaintext to `printers.json`, logs, receipts, or HTML previews.
- **Encrypted Vault (`0600`)**: Secrets are stored exclusively under `${PLUGIN_DATA}/secrets/` (`0700` directory, `0600` Fernet-encrypted ciphertexts) outside `${PLUGIN_ROOT}` and outside Git repositories.
- **Recursive Output Redaction**: All MCP tool responses and UI payloads scrub sensitive keys, known secret values (including URL-encoded and Base64 variants), and mask printer serial numbers (`22E***321`).

## 3. Reporting a Vulnerability

Please report security or hardware-safety issues privately via **GitHub Security Advisories** ("Report a vulnerability" tab on this repository). Do **not** include real printer serial numbers, LAN access codes, or private network captures in bug reports.
