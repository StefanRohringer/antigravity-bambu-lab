# Privacy Policy — 3D Print Studio for Bambu Lab (`bambu-lab`)

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](docs/de/PRIVACY.md)**  
**Effective Date:** December 29, 2026 · **Author:** Stefan Rohringer · **License:** [MIT](LICENSE)

`bambu-lab` is an open-source, **local-first** hardware plugin for Google Antigravity. The plugin author operates **no external servers, collects zero telemetry or analytics, and receives zero user data**.

---

## 1. Data Stored Strictly Locally on Your Device (`Zero Telemetry`)

All mutable runtime files remain exclusively on your computer inside `${PLUGIN_DATA}` (`~/.gemini/antigravity/plugin_data/bambu-lab` or `~/.local/share/antigravity-bambu-lab`):

- **Printer Credentials (`0600` Encrypted)**: Your 8-character Bambu LAN Access Code and optional Local Bridge token are entered via a local masked OS password dialog (`prompt_access_code_gui=True`) or hidden terminal prompt (`--set-access-code`) and encrypted at rest using **Fernet (`AES-128-CBC + HMAC-SHA256`)** under owner-only `0600` permissions in `${PLUGIN_DATA}/secrets/`. Raw credentials are **never** sent to the AI model and are automatically scrubbed to `[REDACTED]` in all tool outputs.
- **Printer Serial Numbers**: Full 15-character Bambu serial numbers are stored locally in the encrypted vault and masked (e.g., `01P***123`) in tool responses.
- **3D Models, Slices & Print History**: Generated CAD/Blender files, `.gcode.3mf` plates, cryptographic `ForensicSliceReceipt` files, and local calibration logs (`print_history.jsonl`) are stored locally on your disk.

## 2. Direct Local Wi-Fi / LAN Printer Traffic

In `lan_direct` and `local_bridge` modes, network communication runs directly between your machine and your Bambu Lab printer over your local network (`TLS MQTT :8883`, `Implicit FTPS :990`, `RTSPS :322` / `TLS :6000`, `UDP SSDP :2021`/`:1990`). No print jobs or credentials traverse third-party servers.

*(Optional `cloud_readonly` queries contact `api.bambulab.com` only if explicitly configured by the user under Bambu Lab's own terms and privacy policy.)*

## 3. Data Processed by Google Antigravity During Chat Sessions

When you interact with the plugin inside Google Antigravity, the AI agent receives tool results necessary to fulfill your request — including 3D part dimensions, redacted printer telemetry (temperatures, progress, AMS filament types, local IP, masked serial), 6-panel CAD QA renders, and **chamber camera snapshots (`bambu_capture_camera_snapshot`) when you request a camera check**.

> **Camera Privacy Notice:** Ensure no bystanders or sensitive items are visible in or behind your 3D printer's build chamber before requesting a live camera snapshot in chat.

Processing of chat prompts, tool outputs, and images by Google Antigravity and Gemini models is governed by the **[Google Privacy Policy](https://policies.google.com/privacy)** and the terms of your Google Antigravity plan.

## 4. Complete Local Data Deletion

You can permanently erase all locally stored credentials, printer profiles, receipts, and cached slices at any time by deleting your local plugin data directory:

```bash
rm -rf ~/.gemini/antigravity/plugin_data/bambu-lab ~/.local/share/antigravity-bambu-lab
```
