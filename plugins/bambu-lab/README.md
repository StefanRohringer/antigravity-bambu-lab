# 3D Print Studio for Bambu Lab (`bambu-lab`)

Native hardware plugin for **Google Antigravity** (Linux & macOS) connecting parametric CAD & Blender modeling, 10-point geometric & `.gcode.3mf` forensic QA, interactive 3D G-code layer previews (`EN / DE`), live Wi-Fi camera snapshots, and human-gated printing across the **Bambu Lab** fleet (`P2S` default + `X1C`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, `H2D`).

## Quickstart

```bash
# Install into Antigravity Desktop App (~/.gemini/config/plugins/bambu-lab):
bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
```

1. **Wi-Fi Direct (`lan_direct`, Zero App Restart + Antigravity Mobile Remote Control)**: On your Bambu touchscreen (**Settings → LAN Only** on P2S/H2/X1; **Settings → WLAN** on P1/A1), enable **LAN Only Mode**, **Developer Mode**, and **LAN Only Liveview** (`:322` RTSPS camera), and insert a **FAT32 USB flash drive** on P2S/H2 (format directly via **Settings → USB Storage → Format External Storage**; MicroSD on X1/P1/A1) for `:990` FTPS uploads (`sdcard_present: true`). Run `bambu_discover_printers` in chat — `bambu_configure_printer(..., prompt_access_code_gui=True)` opens a masked native OS password popup (`0600` Fernet-encrypted in `${PLUGIN_DATA}/secrets/`, zero App restart). Pair your desktop App or `agy --hub` via **Remote Control** to steer prints & `Needs you` approvals from **Antigravity Mobile (Android/iOS)**.
2. **Air-Gap / Stick-Less P2S / Cloud Mode (`offline_3mf` — Bambu Studio & Bambu Connect)**: Export forensically audited `.gcode.3mf` plates into `${PLUGIN_DATA}/druckdateien/` — pass `open_in_bambu_studio=True` (Linux & macOS) or `open_in_bambu_connect=True` (`bambu-connect://import-file?...&version=1.0.0`, macOS 13+) on `bambu_export_offline_3mf` to print to P2S internal eMMC without a USB stick or while keeping Bambu Cloud / Bambu Handy active.
3. **Cloud Remote Sandbox (`local_bridge`)**: Relay encrypted commands from standalone cloud sessions via `bambu_local_bridge.py`.

## Mandatory 3-Stage Human Approval

- **Stage 1 — 3D Design Gate**: Agent stops after CAD/Blender generation and embeds the 3D Build-Plate Viewer (`EN / DE`) + 6-panel QA sheet before slicing.
- **Stage 2 — Slicer & Supports Gate**: Agent stops after slicing (`slice_sha256`) and embeds the 3D G-code Layer Viewer (`Layer 1..N`, supports, brim, infill) + Pre-Flight Safety Cockpit + live camera check before printing.
- **Stage 3 — Hardware Print Gate**: `hooks.json` (`pre_print_safety_hook.py`) verifies the `.gcode.3mf` SHA-256 and triggers Antigravity's native **Allow / Deny** dialog (`force_ask`). Emergency `stop` and `pause` execute immediately (`allow`).

## Bundled Components

- **Skills**: `/bambu-design-to-print`, `/bambu-dfm-and-slicing`, `/bambu-printer-connect`
- **MCP Server (`bambu-lab_bambu`)**: 14 tools + 2 SEP-1865 UI views (`ui://bambu-lab/studio-viewer`, `ui://bambu-lab/safety-card`)
- **Agent**: `bambu-print-engineer` (`agy --agent bambu-print-engineer`)
- **Full Documentation & 12 Example Prompts (EN / DE)**: [`docs/USER_GUIDE.md`](https://github.com/StefanRohringer/antigravity-bambu-lab/blob/main/docs/USER_GUIDE.md) · [`docs/USER_GUIDE.de.md`](https://github.com/StefanRohringer/antigravity-bambu-lab/blob/main/docs/USER_GUIDE.de.md) · **License**: [MIT](./LICENSE) *(Independent open-source plugin; not affiliated with or endorsed by Bambu Lab.)*
