---
name: bambu-printer-connect
description: >-
  Discover, authenticate, monitor, capture live camera snapshots, rotate LAN
  Access Codes, and control Bambu Lab 3D printers via Wi-Fi LAN Direct (FTPS
  :990 + TLS MQTT :8883), Local LAN Bridge, or Air-Gap .gcode.3mf export. Use
  when connecting a Bambu Lab printer, checking AMS or temperatures, viewing
  the live camera, rotating credentials, or pausing/stopping prints.
license: MIT
compatibility: Python 3.10+ on Linux or macOS; Wi-Fi LAN Developer Mode, Local LAN Bridge, or Air-Gap offline 3MF
---

# Bambu Lab Printer Connectivity & Security Setup (`bambu-printer-connect`)

Use this skill when discovering Bambu Lab printers on the LAN, setting up credentials safely via `<credential-card>`, switching between `lan_direct`, `local_bridge`, `offline_3mf`, and `cloud_readonly` transport modes, troubleshooting P2S / Authorization-Control firmware (`Developer Mode`), capturing live build-plate camera snapshots, or controlling active prints.

> **First-Run Cold-Start Auto-Setup**: If any tool returns `MISSING_RUNTIME_DEPENDENCIES` (or `bambu_setup_environment()` reports `ready: false` on a fresh machine), call `bambu_setup_environment(install_missing_python_deps=True)` once to provision `${PLUGIN_DATA}/venv` — subsequent tool calls in the same chat session delegate automatically without restarting Antigravity.

## Zero-Leak Credential Protocol

**NEVER** ask the user to type their 8-character Bambu LAN Access Code, Serial Number, or Bridge Bearer Token in chat prose! Emit `<credential-card>` on its own line instead:

```html
<credential-card kind="raw_secret" label="Bambu Lab 8-Character LAN Access Code" env-var="BAMBU_LAN_ACCESS_CODE" reason="Authenticate local TLS MQTT (:8883), Implicit FTPS (:990), and camera (:322/:6000) to your Bambu Lab printer"></credential-card>
```

For remote sessions using `bambu_local_bridge.py`:

```html
<credential-card kind="raw_secret" label="Bambu Local LAN Bridge Bearer Token" env-var="BAMBU_BRIDGE_TOKEN" reason="Authenticate encrypted relay requests between Antigravity and bambu_local_bridge.py on your LAN"></credential-card>
```

### Rotating / Changing the LAN Access Code Anytime

Users can tap **Refresh / Regenerate Access Code** on the Bambu printer touchscreen (`Settings → LAN Only / WLAN`) at any time to revoke access:
1. If a tool reports `MQTT_AUTH_FAILED`, `FTPS_AUTH_FAILED`, or `CAMERA_AUTH_FAILED` (or the user says they changed the code on the printer), run `bambu_configure_printer(printer_id="default", rotate_access_code=True)` to purge the old `0600` Fernet-encrypted vault entry while keeping `printer_ip`, `printer_model`, and `transport_mode`.
2. Emit a fresh `<credential-card kind="raw_secret" env-var="BAMBU_LAN_ACCESS_CODE" ...>` so the user enters the new 8-character code in a masked field (never in chat text).
3. As soon as `BAMBU_LAN_ACCESS_CODE` is updated, all live LAN tools (`bambu_get_printer_state`, `bambu_capture_camera_snapshot`, `bambu_start_print`, `bambu_control_print`) also hot-rotate automatically and atomically overwrite `${PLUGIN_DATA}/secrets/<printer_id>.access_code.enc`.

## Choosing & Configuring Transport Modes (`bambu_configure_printer`)

1. **`lan_direct` (Local Workstation on Same Subnet as Printer)**:
   - Run `bambu_discover_printers()` (UDP SSDP `urn:bambulab-com:device:3dprinter:1`) or accept the printer IP.
   - Configure via `bambu_configure_printer(printer_id="default", printer_model="Bambu Lab P2S", transport_mode="lan_direct", printer_ip="192.168.1.50", serial=..., access_code_env="BAMBU_LAN_ACCESS_CODE")`.
   - **Mandatory Bambu Lab P2S / Auth-Control Touchscreen Setup**:
     - If `bambu_get_printer_state` reports `signature_required: true` (`print.fun & 0x20000000 != 0`) or FTPS returns `550 Permission denied` on `/cache`, instruct the user on the printer touchscreen:
       1. **Settings → WLAN → LAN Only Mode: ON**
       2. **Settings → WLAN → Developer Mode: ON**
       3. For camera snapshots (`:322` RTSPS on P2S/X1/H2): **Settings → General → LAN Mode Liveview: ON**

2. **`local_bridge` (Remote Antigravity Cloud VM → Home/Office LAN Printer)**:
   - On a machine on the user's home/office LAN, start the bundled standalone zero-dependency relay script [`bambu_local_bridge.py`](./scripts/bambu_local_bridge.py) (runs directly on bare Python 3.10+ stdlib without `pip` packages):
     ```bash
     export BAMBU_BRIDGE_TOKEN="$(openssl rand -hex 24)"
     export BAMBU_LAN_ACCESS_CODE="<8-char-code-from-touchscreen>"
     # Global install path (or plugins/bambu-lab/skills/bambu-printer-connect/scripts/bambu_local_bridge.py in workspace):
     python3 -B ~/.gemini/config/plugins/bambu-lab/skills/bambu-printer-connect/scripts/bambu_local_bridge.py \
       --host 127.0.0.1 --port 18880 \
       --printer-ip 192.168.1.50 \
       --serial 01P00A451800123 \
       --printer-model "Bambu Lab P2S"
     ```
   - Expose `127.0.0.1:18880` over Tailscale / Cloudflare Tunnel / SSH reverse tunnel and configure:
     `bambu_configure_printer(transport_mode="local_bridge", bridge_url="https://...", bridge_token_env="BAMBU_BRIDGE_TOKEN")`.

3. **`offline_3mf` (Air-Gap / Local Bambu Studio File Handoff)**:
   - Zero network traffic to the printer; `bambu_export_offline_3mf` or `bambu_start_print` exports verified `<part_id>_v<version>.gcode.3mf` + `<part_id>_v<version>.stl` into `${PLUGIN_DATA}/druckdateien/` (and optionally uploads via `gdrive` when `upload_gdrive_folder_id` is supplied).

## Hardware Safety Controls (`bambu_control_print`)

- **Immediate Emergency Controls** (`PreToolUse` hook returns `"allow"` without confirmation delay):
  - `bambu_control_print(action="pause")`
  - `bambu_control_print(action="stop")`
  - `bambu_control_print(action="light_on")` / `bambu_control_print(action="light_off")`
- **Confirmation-Gated Motion/Speed Controls** (`PreToolUse` hook enforces `"force_ask"`):
  - `bambu_control_print(action="resume")`
  - `bambu_control_print(action="set_speed", value=1..4)` (`1`=Silent, `2`=Standard, `3`=Sport, `4`=Ludicrous)
  - `bambu_control_print(action="skip_objects", value=[identify_id, ...])`
