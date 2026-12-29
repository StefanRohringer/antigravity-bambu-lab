---
name: bambu-printer-connect
description: >-
  Discover, authenticate, monitor, capture live camera snapshots, rotate LAN
  Access Codes without restarting Antigravity, and control Bambu Lab 3D printers
  via Wi-Fi LAN Direct (FTPS :990 + TLS MQTT :8883), Local LAN Bridge, or Air-Gap
  .gcode.3mf export. Use when connecting a Bambu Lab printer, entering/rotating
  the 8-character LAN Access Code, checking AMS or temperatures, viewing the live
  camera, or pausing/stopping prints.
license: MIT
compatibility: Python 3.10+ on Linux or macOS; Wi-Fi LAN Developer Mode, Local LAN Bridge, or Air-Gap offline 3MF
---

# Bambu Lab Printer Connectivity & Zero-Restart Security Setup (`bambu-printer-connect`)

> **First-Run Cold-Start Auto-Setup**: If any tool returns `MISSING_RUNTIME_DEPENDENCIES` (or `bambu_setup_environment()` reports `ready: false`), call `bambu_setup_environment(install_missing_python_deps=True)` once to provision `${PLUGIN_DATA}/venv` — activates immediately in the same session.

## Zero-Leak & Zero-Restart LAN Access Code Pairing / Rotation

**NEVER** ask the user to paste their 8-character Bambu LAN Access Code in chat prose, and **NEVER** rename `access_code_env` (e.g. `BAMBU_P2S_ACCESS_CODE`) to dodge `<credential-card>` duplicate-key collisions!

### 1. Local Antigravity Desktop App (Linux & macOS — Recommended, Zero Restart!)

Long-lived MCP `stdio` servers have a frozen startup `os.environ` and do not receive new `<credential-card>` env vars without restarting Antigravity. Instead, vault directly into `${PLUGIN_DATA}/secrets/<printer_id>.access_code.enc` (`0600` Fernet) inside the running MCP server:

1. **Native Masked Password Popup (`prompt_access_code_gui=True`)**:
   - Call `bambu_configure_printer(printer_id="default", printer_model="Bambu Lab P2S", transport_mode="lan_direct", printer_ip="192.168.1.50", rotate_access_code=True, prompt_access_code_gui=True)`.
   - Opens a native masked password window on the user's desktop (`zenity` / `kdialog` / `tkinter` on Linux, `osascript` on macOS, or a `127.0.0.1` one-time browser pairing card).
   - As soon as the user clicks **Save Encrypted**, `has_vaulted_access_code` becomes `true` and `bambu_get_printer_state` / `bambu_capture_camera_snapshot` / `bambu_start_print` work **immediately in the same chat turn with zero App restart**!
2. **Instant Terminal Fallback (`--set-access-code`, Echo Off)**:
   - If the user prefers terminal entry (or headless SSH), ask them to run once in their terminal:
     ```bash
     python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code
     ```
   - Automatically detects `~/.gemini/antigravity/plugin_data/bambu-lab` and unlocks the already-running chat immediately with **zero App restart**.

### 2. Remote Cloud Sandboxes (`<credential-card>` + `local_bridge`)

In headless remote cloud VMs without a local desktop display, emit `<credential-card>` on its own line:

```html
<credential-card kind="raw_secret" label="Bambu Local LAN Bridge Bearer Token" env-var="BAMBU_BRIDGE_TOKEN" reason="Authenticate encrypted relay requests between Antigravity and bambu_local_bridge.py"></credential-card>
```

(If `<credential-card>` injected `BAMBU_LAN_ACCESS_CODE` into `run_command` locally, `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --sync-env-secrets` syncs it into the `0600` vault without restarting Antigravity.)

## Transport Modes (`bambu_configure_printer`)

1. **`lan_direct` (Home/Office Wi-Fi — No Ethernet Cable Needed; Works with Antigravity Mobile via Remote Control)**:
   - Discover via `bambu_discover_printers()` or accept the printer IP.
   - **Touchscreen setup**:
     - **Bambu Lab P2S / H2 / X1**: **Settings → LAN Only** (`Einstellungen → Nur LAN`) → **LAN Only Mode: ON**, **Developer Mode: ON**, and **LAN Only Liveview: ON** (enables `:322` RTSPS Digest/H.264 1080p camera; Liveview also works independently when LAN Only Mode is OFF).
     - **Bambu Lab A1 / A1 Mini**: **Settings → Page 3** → **LAN Only Mode: ON** → **Developer Mode: ON** · **P1S / P1P**: **Settings → WLAN** → **LAN Only Mode: ON** → **Developer Mode: ON**.
   - **Storage requirement & FAT32 formatting for direct Wi-Fi FTPS (`:990`)**:
     - On **P2S / H2-series**, insert a **FAT32 USB flash drive** into the printer's USB port (`bambu_get_printer_state` reports live `sdcard_present: true/false`; FTPS `:990` writes exclusively to external USB storage, not internal eMMC; MicroSD card on X1/P1/A1).
     - To format a USB stick (< 2 TB) directly on the P2S/H2 touchscreen to Bambu's `FAT32` layout: **Settings → USB Storage → Format External Storage** (`Einstellungen → USB-Speicher → Externen Speicher formatieren`).
     - `ftps_client.py` negotiates `TLSv1.2` session reuse + timeout-bounded TLS `close_notify` (`unwrap()` + `SHUT_WR`, preventing OpenSSL 3 `vsftpd` `426 Failure reading network stream.`) and automatically handles `/cache`, `MKD /cache`, and FTPS `/` root fallback (`ftp:///<name>.gcode.3mf`).
   - **Antigravity Mobile (Android & iOS) via Remote Control**: When a user pairs their local desktop Antigravity App or `agy --hub` with **Remote Control**, `lan_direct` runs locally on their home PC while interactive 3D G-code previews, 1080p live camera snapshots, and Stage 3 `force_ask` print approvals (`Needs you` push queue) work natively on their phone.
2. **`local_bridge` (Standalone Cloud Remote Agent VM → Home LAN)**:
   - Run standalone [`bambu_local_bridge.py`](./scripts/bambu_local_bridge.py) on a LAN machine (`python3 -B ... --host 127.0.0.1 --port 18880 --printer-ip 192.168.1.50 --serial ... --printer-model "Bambu Lab P2S"`), expose via Tailscale/Cloudflare Tunnel, and configure `transport_mode="local_bridge"`.
3. **`offline_3mf` (Air-Gap / Stick-Less P2S eMMC / Cloud Mode Handoff via Bambu Studio or Bambu Connect)**:
   - Exports verified `<part_id>_v<version>.gcode.3mf` + `.stl` into `${PLUGIN_DATA}/druckdateien/` and returns the official **`bambu_connect_url`** (`bambu-connect://import-file?path=...&name=...&version=1.0.0`).
   - Pass **`open_in_bambu_studio=True`** on `bambu_export_offline_3mf` (Linux & macOS) to open the pre-sliced plate directly in **Bambu Studio** / **OrcaSlicer**, or **`open_in_bambu_connect=True`** (macOS 13+; Linux Bambu Connect is still in development by Bambu Lab) — ideal for printing to P2S internal eMMC without a USB stick or while keeping Bambu Cloud / Bambu Handy active.

## Hardware Safety Controls (`bambu_control_print`)

- **Immediate (`allow`)**: `pause`, `stop`, `light_on`, `light_off`.
- **Confirmation-Gated (`force_ask`)**: `resume`, `set_speed` (`1..4`), `skip_objects`.
