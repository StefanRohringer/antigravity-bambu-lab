# Bambu Lab 3D Print Studio (`bambu-lab`)

Native hardware plugin for **Google Antigravity** (Linux & macOS) connecting parametric CAD & Blender modeling, 10-point geometric & `.gcode.3mf` forensic QA, interactive 3D G-code layer previews (`EN / DE`), live Wi-Fi camera snapshots, and human-gated printing across the **Bambu Lab** fleet (`P2S` default + `X1C`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, `H2D`).

## Quickstart

```bash
# Install into Antigravity Desktop App (~/.gemini/config/plugins/bambu-lab):
bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
```

1. **Wi-Fi Direct (`lan_direct`, Zero App Restart)**: On your Bambu touchscreen, enable **LAN Only Mode** + **Developer Mode** (+ **LAN Mode Liveview** for camera). Run `bambu_discover_printers` in chat — `bambu_configure_printer(..., prompt_access_code_gui=True)` opens a masked native OS password popup (`0600` Fernet-encrypted in `${PLUGIN_DATA}/secrets/`, active immediately in the live chat with zero App restart and rotatable anytime; terminal alternative: `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`).
2. **Air-Gap / Bambu Studio (`offline_3mf`)**: Export forensically audited `.gcode.3mf` plates into `${PLUGIN_DATA}/druckdateien/` for 1-click opening in **Bambu Studio** or **OrcaSlicer**.
3. **Remote Sandbox (`local_bridge`)**: Relay encrypted commands from remote cloud sessions via `bambu_local_bridge.py`.

## Mandatory 3-Stage Human Approval

- **Stage 1 — 3D Design Gate**: Agent stops after CAD/Blender generation and embeds the 3D Build-Plate Viewer (`EN / DE`) + 6-panel QA sheet before slicing.
- **Stage 2 — Slicer & Supports Gate**: Agent stops after slicing (`slice_sha256`) and embeds the 3D G-code Layer Viewer (`Layer 1..N`, supports, brim, infill) + Pre-Flight Safety Cockpit + live camera check before printing.
- **Stage 3 — Hardware Print Gate**: `hooks.json` (`pre_print_safety_hook.py`) verifies the `.gcode.3mf` SHA-256 and triggers Antigravity's native **Allow / Deny** dialog (`force_ask`). Emergency `stop` and `pause` execute immediately (`allow`).

## Bundled Components

- **Skills**: `/bambu-design-to-print`, `/bambu-dfm-and-slicing`, `/bambu-printer-connect`
- **MCP Server (`bambu-lab_bambu`)**: 14 tools + 2 SEP-1865 UI views (`ui://bambu-lab/studio-viewer`, `ui://bambu-lab/safety-card`)
- **Agent**: `bambu-print-engineer` (`agy --agent bambu-print-engineer`)
- **Full Documentation & 12 Example Prompts (EN / DE)**: [`docs/USER_GUIDE.md`](https://github.com/StefanRohringer/antigravity-bambu-lab/blob/main/docs/USER_GUIDE.md) · [`docs/USER_GUIDE.de.md`](https://github.com/StefanRohringer/antigravity-bambu-lab/blob/main/docs/USER_GUIDE.de.md) · **License**: [MIT](./LICENSE) (Stefan Rohringer)
