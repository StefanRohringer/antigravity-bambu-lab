# Security & Hardware Safety Policy

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](docs/de/SECURITY.md)**

| Version | Supported |
| :--- | :--- |
| `1.0.x` | Yes |
| `< 1.0.0` | Please upgrade to `1.0.0` |

---

## 1. Physical 3D-Printer Hardware Safety Architecture

Because 3D printers operate high-temperature heaters (up to `320 °C` nozzle / `120 °C` bed) and motorized axes, `bambu-lab` enforces defense-in-depth human-in-the-loop controls:

1. **Stage 1 — Graphical 3D Design Gate**: Newly generated CAD/Blender models pause for human visual inspection in an offline zero-CDN 3D viewer (`EN / DE`) before slicing.
2. **Stage 2 — Graphical Slicer, Supports & Pre-Flight Safety Gate**: Sliced `.gcode.3mf` plates must pass a 10-point forensic integrity & thermal-envelope audit (`ForensicSliceReceipt`, `slice_sha256`) and pause for explicit human approval of 3D G-code layers, supports, brim, filament/AMS mapping, temperatures, mass/duration, and build-plate clearance.
3. **Stage 3 — Uncacheable Native App Hook (`PreToolUse` → `force_ask`)**: `hooks.json` (`plugins/bambu-lab/scripts/pre_print_safety_hook.py`) cryptographically re-verifies the on-disk `.gcode.3mf` SHA-256 digest before every `bambu_start_print` call (`deny` on mismatch or raw G-code commands; `force_ask` native confirmation dialog on valid receipts).
4. **Zero-Delay Emergency Controls**: `pause` and `stop` commands bypass confirmation prompts (`allow`) so prints can be halted immediately.

## 2. Credential Protection & Anytime Access-Code Rotation

- **Zero Plaintext in Chat or Config**: 8-character LAN Access Codes (`BAMBU_LAN_ACCESS_CODE`), Local Bridge tokens (`BAMBU_BRIDGE_TOKEN`), and full serial numbers are entered via masked native OS password dialogs (`bambu_configure_printer(..., prompt_access_code_gui=True)` / `--set-access-code` on local desktop, or `<credential-card kind="raw_secret">` in remote/headless sandboxes) and never written in plaintext to `printers.json`, logs, receipts, or HTML previews (`[REDACTED]`, `01P***456`).
- **Encrypted Local Vault (`0600` Fernet)**: Secrets are stored exclusively under `${PLUGIN_DATA}/secrets/` (`0700` directory, `0600` AES-128-CBC + HMAC-SHA256 Fernet ciphertexts) outside `${PLUGIN_ROOT}` and outside Git.
- **Anytime Touchscreen Code Rotation**: Regenerating the 8-character LAN Access Code on the Bambu printer touchscreen immediately invalidates old sessions; `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` and automatic LAN hot-rotation atomically purge and re-encrypt the new code without losing printer settings or restarting Antigravity.

## 3. Reporting a Vulnerability

Please report security or hardware-safety issues privately via **GitHub Security Advisories** ("Report a vulnerability" tab on this repository). Never include real printer serial numbers, LAN Access Codes, or private network captures in bug reports.
