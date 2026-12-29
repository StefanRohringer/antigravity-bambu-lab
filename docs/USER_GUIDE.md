# 3D Print Studio for Bambu Lab — Native Antigravity Plugin (`bambu-lab`)

**Version `1.0.0`** · **License: [MIT](../LICENSE)** · **Author: Stefan Rohringer** · **Platform: Linux & macOS**  
**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](./USER_GUIDE.de.md)**

`bambu-lab` (`v1.0.0`) is a standalone, all-in-one native hardware plugin for **Google Antigravity** (App, CLI, and IDE on Linux & macOS). Describe any 3D product idea in plain text in chat — the plugin generates precision parametric CAD or Blender geometry, runs 10-point geometric and overhang QA, slices automatically (including supports, brim, infill, and material profiles) into a forensically verified `.gcode.3mf`, renders an interactive 3D G-code layer viewer (`EN / DE`) and live Wi-Fi camera snapshot in chat, and **dispatches the print over Wi-Fi to your Bambu Lab 3D printer strictly after multi-stage human approval**.

> [!CAUTION]
> **Mandatory Human-in-the-Loop Hardware Safety:**
> A 3D printer moves motorized axes and heats the nozzle and bed up to **320 °C / 120 °C**. This plugin **never** starts a print autonomously, never heats without confirmation, and never stores plaintext passwords. Four independent safety layers — culminating in an uncacheable native **Allow / Deny** system dialog in the Antigravity App (`PreToolUse` → `force_ask`) — guard every physical print action.

---

## Table of Contents

1. [Mandatory 3-Stage Human Approval Architecture](#1-mandatory-3-stage-human-approval-architecture)
2. [60-Second Installation & Wi-Fi Setup (Linux & macOS)](#2-60-second-installation--wi-fi-setup-linux--macos)
3. [End-to-End Workflow: CAD → QA → Slicer (with Supports) → Printer](#3-end-to-end-workflow-cad--qa--slicer-with-supports--printer)
4. [12 Copy-Paste Example Prompts](#4-12-copy-paste-example-prompts)
5. [Supported Bambu Lab Fleet, Limitations & 8 Slicer Archetypes](#5-supported-bambu-lab-fleet-limitations--8-slicer-archetypes)
6. [Transport Modes, `${PLUGIN_DATA}` Layout & All 14 MCP Tools](#6-transport-modes-plugin_data-layout--all-14-mcp-tools)
7. [Troubleshooting, Clean Uninstall & License](#7-troubleshooting-clean-uninstall--license)

---

## 1. Mandatory 3-Stage Human Approval Architecture

Even if your prompt asks *"Design X, slice it, and print it right away!"*, `bambu-lab` enforces a **3-stage graphical human approval workflow** inside the Antigravity App:

```mermaid
flowchart LR
    A["1. CAD / Blender Model\n+ Graphical 3D Viewer\n(STAGE 1 · 3D DESIGN GATE)"] -->|"1. Human Approval\n(Shape & Dimensions OK)"| B["2. Automated Slicing\n(Bambu Studio / Planar\n+ 10-Pt .gcode.3mf Audit)"]
    B --> C["3. Graphical Slicer Cockpit\n(STAGE 2: 3D G-Code Layers, Supports,\nBrim, Temps, Time & Live Cam)"]
    C -->|"2. Human Approval\n(Supports & Settings OK)"| D["4. Antigravity Native Dialog\n(PreToolUse Hook: force_ask)"]
    D -->|"3. Click Allow"| E["Wi-Fi Print Dispatch\n(FTPS :990 + MQTT :8883)"]
```

| Safety & Approval Gate | What You Visually Inspect & Approve in Antigravity | Enforced By |
| :--- | :--- | :--- |
| **Setup: Plugin & Secret Custody** | **You** enable the plugin in Antigravity (*Settings → Plugins*) and enter your 8-character **LAN Access Code** via the masked native OS password popup (`bambu_configure_printer(..., prompt_access_code_gui=True)` / `--set-access-code` on local desktop with zero App restart, or `<credential-card kind="raw_secret">` in remote/headless sandboxes — `0600` Fernet-encrypted in `${PLUGIN_DATA}/secrets/`, zero plaintext anywhere). | [`plugin.json`](../plugins/bambu-lab/plugin.json), [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md), [`secret_store.py`](../plugins/bambu-lab/scripts/bambu_runtime/secret_store.py) |
| **Gate 1: Graphical 3D Design Gate (BEFORE Slicing)** | After generating CAD (`build123d` / `OpenSCAD` / `FreeCAD`) or `Blender` geometry, the agent stops and displays the **interactive 3D Build-Plate Viewer (`STAGE 1 · 3D DESIGN GATE`, switchable `EN / DE`)** with red `>45°` overhang heatmap, `Supports / Brim` recommendations, and 6-panel orthographic QA sheet. Request any dimension/fillet tweaks — slicing starts only after your approval. | [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md) §3, [`plate_viewer.py`](../plugins/bambu-lab/scripts/bambu_runtime/ui_templates/plate_viewer.py) |
| **Gate 2: Graphical Slicer, Supports & Safety Gate (BEFORE Printing)** | After slicing, the agent stops again and embeds both the **3D G-Code Layer Viewer (`STAGE 2 · SLICED PLATE` with Bambu Studio colors for walls, green supports, cyan brim, red infill & `Layer 1..N` slider)** and the **Safety Cockpit (`STAGE 2 · SLICER & SAFETY GATE`, `EN / DE`)** showing **Supports (`ON/OFF`)**, **Brim (`ON/OFF`)**, **Profile (`part_intent`)**, **Dimensions**, **Filament/AMS Slot**, **Nozzle & Bed Temps**, **Mass (`g`) & Print Time**, **Plate Thumbnail**, and **Live Camera Snapshot**. | [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md) §3, [`safety_card.py`](../plugins/bambu-lab/scripts/bambu_runtime/ui_templates/safety_card.py) |
| **Gate 3: Uncacheable App Dialog (`force_ask`)** | Only after your explicit Stage 2 approval does the agent invoke `bambu_start_print(..., human_confirmed=True)`. The root `PreToolUse` hook cryptographically re-verifies `${PLUGIN_DATA}/receipts/<slice_sha256>.json` + `.gcode.3mf`: **tampered / unverified → `deny`**; **valid → `force_ask` (native Allow/Deny system dialog in the Antigravity App, even in Auto/Turbo mode)**. Raw G-code commands (`bambu_send_raw_command`) are always `deny`. | [`hooks.json`](../plugins/bambu-lab/hooks.json), [`pre_print_safety_hook.py`](../plugins/bambu-lab/scripts/pre_print_safety_hook.py) |
| **Zero-Delay Emergency Stop (`allow`)** | Non-heating emergency and lighting controls (`stop`, `pause`, `light_on`, `light_off`) execute immediately with zero confirmation delay. | [`pre_print_safety_hook.py`](../plugins/bambu-lab/scripts/pre_print_safety_hook.py) |

---

## 2. 60-Second Installation & Wi-Fi Setup (Linux & macOS)

### Prerequisites

- **Python**: `3.10–3.13` (`3.12` recommended). All three entrypoints (`bambu_mcp_server.py`, `pre_print_safety_hook.py`, `bambu_local_bridge.py`) cold-start on **pure Python stdlib** with zero pre-installed third-party packages.
  - **macOS (Apple CLT Python 3.9)**: When `uv` is installed (`/opt/homebrew/bin/uv`, `/usr/local/bin/uv`, `~/.local/bin/uv`), `bambu_setup_environment(install_missing_python_deps=True)` automatically provisions a Python `3.12` virtual environment inside `${PLUGIN_DATA}/venv` for `build123d`, `cadquery`, and `cadquery-ocp`.
- **Optional Companion Binaries** *(auto-discovered across `PATH`, `${PLUGIN_DATA}/bin/`, macOS `/Applications/*.app` & `~/Applications/*.app`, Homebrew, Linux Flatpak, Snap & `~/Applications/*.AppImage`)*:
  - **Slicer & Handoff**: **Bambu Studio** `02.08+` / `02.09+` or **OrcaSlicer** (plus optional **Bambu Connect** URL handoff on macOS 13+). When neither slicer is installed, the built-in planar FFF slicer (`trimesh` + `shapely`) slices directly into forensically verified `.gcode.3mf` archives.
  - **CAD & 3D**: `build123d` & `cadquery` (auto-installed in `${PLUGIN_DATA}/venv`), optional `openscad`, `freecadcmd` / `FreeCAD.app`, and `blender` (`4.x` / `5.x`). Interoperates seamlessly with `cad`, `blender`, `robotics`, `tripo-3d`, and `meshy` plugins.
  - **Camera H.264 Decode (`RTSPS :322`)**: Optional `ffmpeg` CLI (`brew install ffmpeg` / `sudo apt install ffmpeg`, invoked via zero-network `stdin`/`stdout` pipe; optional host `PyAV` fallback) for decoding 1080p H.264 RTSPS `:322` frames on P2S/X1/H2 (RFC 2435 JPEG RTSPS and TLS `:6000` require no external tools).

### Step 1 — Validate & Install Globally (~15 Seconds)

```bash
# Option A — Official Antigravity CLI:
agy plugin validate --strict ./plugins/bambu-lab
agy plugin install ./plugins/bambu-lab
agy plugin list
agy agents

# Option B — Standalone installer (copies to ~/.gemini/config/plugins/bambu-lab + optional Python CAD/3D venv bootstrap):
bash plugins/bambu-lab/scripts/install_global.sh --verify
bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
```

Even **without** `--bootstrap`, the plugin works out of the box: on the first chat call, `bambu_setup_environment(install_missing_python_deps=True)` provisions `${PLUGIN_DATA}/venv` automatically and continues in the **same active chat session** (**zero app restart required**).

Supported installer flags:
- `--target-dir <dir>`: Custom plugin install path (default: `~/.gemini/config/plugins/bambu-lab`)
- `--data-dir <dir>`: Custom `${PLUGIN_DATA}` directory (default: `~/.gemini/antigravity/plugin_data/bambu-lab` in Antigravity Desktop App, or `~/.local/share/antigravity-bambu-lab` standalone)
- `--bootstrap`, `--bootstrap-venv`: Immediately install all 16 CAD/mesh/slicer/MCP packages from [`requirements.txt`](../plugins/bambu-lab/scripts/requirements.txt) into `${PLUGIN_DATA}/venv`
- `--verify`: Run strict Antigravity `v1` manifest/component validation ([`scripts/validate_plugin.py`](../scripts/validate_plugin.py)) plus offline checks on safety hook, MCP `stdio`/`--cli`, local bridge, SemVer sync, and zero `__pycache__`
- `--dry-run`: Preview all planned operations and path guards without modifying disk
- `-V`, `--version`: Print plugin version (`bambu-lab 1.0.0`) and exit

### Step 2 — Inspect & Use in the Antigravity App or CLI

1. Open **Settings → General → Interface Layout** and select **Software Engineering** (so the Plugins & MCP panel is visible).
2. Open **Plugins → Installed → 3D Print Studio for Bambu Lab** (`bambu-lab` `v1.0.0`) to inspect all 5 populated component tabs:
   - **Overview**: 3 clickable starter prompt chips and the Marketplace `README.md`.
   - **Skills**: `/bambu-design-to-print`, `/bambu-dfm-and-slicing`, and `/bambu-printer-connect` (triggered automatically from natural chat or via `/<skill-name>`).
   - **MCP**: `bambu-lab_bambu` (`14` tools + `2` interactive `EN / DE` SEP-1865 UI resources).
   - **Agents**: `bambu-print-engineer` (selectable primary agent via UI or `agy --agent bambu-print-engineer`, and background subagent).
   - **Rules**: `AGENTS.md` (slim `~2.7 KB` always-on hardware & credential guardrails).

### Step 3 — Prepare Your Bambu Lab Printer for Wireless Wi-Fi Access

> [!NOTE]
> **No Ethernet cable required!** Bambu's *"LAN Only Mode"* means **local home/office Wi-Fi** (direct encrypted communication between your computer and your printer over your local Wi-Fi router without routing through Bambu Cloud).

- **For Direct Wireless Printing + Live 1080p Camera over Wi-Fi (`lan_direct`):**
  1. **Touchscreen Settings:**
     - **Bambu Lab P2S / H2 Series / X1 Series:** **Gear (`Settings`) → `LAN Only`** → **`LAN Only Mode`: ON** (+ **`LAN Only Liveview`: ON** for `:322` RTSPS Digest/H.264 live camera) → **`Developer Mode`: ON**.
     - **A1 / A1 Mini:** **`Settings` → Page 3 → `LAN Only Mode`: ON → `Developer Mode`: ON**.
     - **P1S / P1P:** **`Settings` → `WLAN` → `LAN Only Mode`: ON → scroll down → `Developer Mode`: ON**.
     That screen displays your **Wi-Fi IP address** and 8-character **Access Code** (the 15-character serial number is extracted automatically from the printer's TLS certificate).
  2. **External Storage & `FAT32` Formatting on Bambu Lab P2S / H2 (`:990` FTPS):**
     - On **P2S / H2**, FTPS `:990` writes exclusively to an external **FAT32 USB flash drive** plugged into the printer's USB port (MicroSD card on X1/P1/A1). `bambu_get_printer_state` reports live `sdcard_present: true/false`.
     - Format any USB drive (`< 2 TB`) directly on the P2S/H2 touchscreen in 5 seconds: **`Settings → USB Storage → Format External Storage`**.
- **Zero-Restart Protected 8-Character LAN Access Code & Anytime Touchscreen Rotation:**
  1. **Zero Chat Plaintext & Zero App Restart (`prompt_access_code_gui=True`):** You **never** type the Access Code as a chat message. Calling `bambu_configure_printer(..., prompt_access_code_gui=True)` opens a masked native OS password dialog (`zenity` / `kdialog` / `tkinter` on Linux, `osascript` on macOS, or `127.0.0.1` one-time browser vault) — or run `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code` in your terminal.
  2. **Encrypted Local Vault (`0600` Fernet):** Encrypted locally with **Fernet (`AES-128-CBC + HMAC-SHA256`)** under owner-only `0600` permissions in `~/.gemini/antigravity/plugin_data/bambu-lab/secrets/` (`[REDACTED]` in all outputs) — **active immediately in the running chat with zero Antigravity App restart**.
  3. **Regenerate / Revoke Anytime on the Printer Touchscreen:** Tap **Refresh** next to the Access Code on your Bambu printer anytime — old codes are revoked immediately, and `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` updates the vault in-place while preserving your IP and printer profile.
- **Stick-Less P2S eMMC / Cloud Mode Handoff (`offline_3mf` — Open Directly in Bambu Studio / Bambu Connect from Chat):**
  You never have to type `open_in_bambu_studio=True` or edit config files — simply say in plain chat *"Open the finished sliced file directly in Bambu Studio now!"* (either spontaneously at Stage 2 or upfront in your first prompt). The agent exports the verified `.gcode.3mf` (+ `.stl`) into `${PLUGIN_DATA}/druckdateien/` and automatically launches your desktop Bambu Studio window (`open_in_bambu_studio=True` on Linux & macOS) or official Bambu Connect (`bambu-connect://import-file?path=...&name=...&version=1.0.0` on macOS 13+).
- **Antigravity Mobile (Android & iOS) via Remote Control:**
  Pair your home PC's Antigravity Desktop App or `agy --hub` with **Remote Control** to design parts from your phone, inspect interactive 3D G-code layer previews and 1080p live camera snapshots in Mobile *Interactive Artifact Preview*, and approve Stage 3 `force_ask` print prompts from the *Needs you* push notification queue.

---

## 3. End-to-End Workflow: CAD → QA → Slicer (with Supports) → Printer

1. **Dual-Path 3D Creation or Import**:
   - **Path A — Text-to-CAD / Blender in Chat:** Describe dimensions, function, and quantity. The agent generates exact B-Rep solids in `mm` via `build123d` / `CadQuery` / `OpenSCAD` / `FreeCAD` (`.step`, `.3mf`, `.stl`) or organic meshes via `blender`, and iterates live on feedback (*"Round the edges by 3 mm and thicken the wall by 1 mm"*).
   - **Path B — Existing Mesh/CAD File Interop:** Supply any `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.glb`, `.gltf`, `.ply`, `.blend`, `.scad`, or `.FCStd` file. Automatic millimeter normalization catches `1000×` meter and `25.4×` inch scale traps, seats `Z_min = 0`, auto-orients onto the most stable face, and repairs minor open edges.
2. **10-Point Geometric Gate & 6-Panel Visual QA (`bambu_ingest_and_verify_model`)**: Verifies 2-manifold watertightness, positive volume, unit scale, Bambu build-envelope & exclusion-zone fit, minimum wall thickness, flat bed contact (`>= 25 mm²`), overhang/bridge angles, multi-part clearance, and multi-color extruder assignments, rendering a `1600×1066` 6-panel diagnostic contact sheet + Stage 1 3D Viewer.
3. **Flattened Profile Slicing, Supports & 10-Point `.gcode.3mf` Forensics (`bambu_auto_slice_and_audit`)**:
   - Flattens 3-layer BBL JSON inheritance (`inherits` → `include` → leaf preset) with automatic runtime priority for your locally installed Bambu Studio / OrcaSlicer `system/BBL` factory presets (read strictly from your own local disk into ephemeral scratch files at runtime — zero `AGPL-3.0` presets or factory G-code macros are bundled in this MIT repository, which ships 65 minimal clean-room MIT fallback profiles; preserves 1:1 local factory `machine_start_gcode` poop-chute purge, silicone nozzle wipe, full `G29` mesh bed leveling, flow calibration, `machine_end_gcode`, and `LC_NUMERIC=C` decimal safety) — eliminating the Bambu Studio `02.08` CLI inheritance bug (`density=0`, `200×200` fallback bed, missing start/end G-code, `#9699` double-quoted `compatible_printers`).
   - **Automatic Supports & Adhesion:** Overhangs `> 45°` automatically enable `enable_support = "1"` (`normal(auto)` or `tree(auto)` with computed threshold angle), slender parts enable **Auto-Brim**, and thin walls activate **Arachne**.
   - **10-Point Forensic Audit:** Verifies ZIP structure, `plate_1.gcode` MD5, XML sanitization, mass fallback (`used_m × 2.40528 × density`), `printer_model_id` & nozzle match, `outside == "false"` & X/Y/Z build-plate / service-zone envelope bounds, mass flow (`g/h`), active print-layer extrusion thermal limits, and `512×512` `Metadata/plate_1.png`, sealing `${PLUGIN_DATA}/receipts/<slice_sha256>.json`.
4. **Full Parameter Dispatch After Human Approval (`bambu_start_print`)**: Uploads the verified `.gcode.3mf` via **Implicit FTPS (`:990`, with TLS 1.2 PASV session reuse & `close_notify`)** and publishes **TLS MQTT (`:8883`)** `print.project_file` with exact AMS slot mapping (`ams_mapping2` or external spool `ams_id: 255` / `254`), `bed_leveling=True`, `flow_cali=True`, `layer_inspect=True`, `vibration_cali`, `timelapse`, and MD5 verification.

---

## 4. 12 Copy-Paste Example Prompts

All print workflows automatically pause at **Stage 1 (3D Design Viewer)** and **Stage 2 (3D G-Code Layer Viewer + Safety Cockpit)** for your explicit human approval!

### 1. Auto-Discover & Pair Printer over Wi-Fi
```text
Find my Bambu Lab printer on Wi-Fi, check its status (Developer Mode, AMS filament slots, nozzle and bed temperatures), and pair it securely!
```
*What happens:* Runs `bambu_setup_environment` and `bambu_discover_printers` (Wi-Fi UDP SSDP + TLS `:8883` fallback), masks serial numbers (`01P***456`), and pairs your 8-character LAN Access Code via `bambu_configure_printer(..., prompt_access_code_gui=True)` (masked native OS password popup with zero App restart, or `<credential-card>` in remote cloud sandboxes).

### 2. Parametric Desk Hardware Batch (Design → QA → Slice → Approval)
```text
Design 4 sturdy desk cable clips for a 28 mm desk edge with two 6 mm cable channels each. Verify printability, show me the 3D preview for approval, then slice for my Bambu Lab P2S in Bambu PLA Basic (structural profile) and show the Safety Card.
```

### 3. Iterative Conversational CAD (Design First, Slice Later)
```text
Design a compact business-card box (90 × 58 × 18 mm, 2 mm wall thickness, front thumb cutout) and show me ONLY the 3D preview and QA sheet first — do NOT slice or print yet!
```
*Follow-up prompt:*
```text
Round all outer vertical edges with a 3 mm fillet, lower the height to 15 mm, and slice the final version now for my Bambu Lab P2S in standard PLA.
```

### 4. Overhang Part with Automatic Supports & 3D G-Code Support Layer Inspection
```text
Design a wall-mounted studio headphone hanger (48 mm headband width, curved cradle, 60 mm projection, two 4.5 mm countersunk screw holes). Auto-detect overhangs, enable supports, show me the 3D G-code layer viewer with green supports and the Safety Card, and wait for my approval.
```

### 5. Organic Sculpture in Headless Blender + Fine-Detail Slicing
```text
Use headless Blender to create a decorative twisted mini vase (65 mm tall, 2.5 mm wall thickness) in millimeters, repair the mesh watertight, slice with fine_detail (0.12 mm layer height and tree supports if needed) for my Bambu Lab P2S, and show me the preview.
```

### 6. Import, Auto-Orient & Repair an Existing `.step` / `.stl` / `.3mf` File
```text
Import ./my_bracket.step, auto-orient it onto its most stable flat face, repair any open mesh edges, run all 10 printability checks for my Bambu Lab A1 Mini (180×180 mm bed), and slice with automatic supports.
```

### 7. Fast < 10-Minute Flexible TPU 95A Test Ring (External Spool)
```text
Create a tiny flexible TPU cable ring (20 × 10 × 2.4 mm with a small pull tab) that prints in under 10 minutes. Slice it with flexible_tpu for my Bambu Lab P2S using the external spool (not AMS!) and show me preview, temperatures, and duration for approval.
```

### 8. Multi-Color AMS / AMS 2 Pro Print with Live Spool Matching
```text
Load ./logo_badge.3mf (2 colors: Black #202020 and Green #00AE42), match colors against the spools loaded in my AMS / AMS 2 Pro, slice with multi_color_batch including prime tower, and show the AMS slot mapping on the Safety Card for approval.
```

### 9. Weatherproof High-Temp Outdoor Enclosure in ASA / ABS
```text
Design a weatherproof outdoor sensor enclosure (50 × 40 × 22 mm, 2.4 mm walls, screw bosses), slice it with high_temp_engineering in Bambu ASA including an 8 mm auto-brim, and verify that my configured printer has an enclosed chamber.
```

### 10. Live Wi-Fi Camera Snapshot & Print Telemetry in Chat
```text
Turn on my Bambu Lab printer's chamber light, capture a live camera snapshot of the build plate into chat, and report print progress, current layer, remaining time, temperatures, and any HMS warnings.
```

### 11. Mid-Print Object Skip or Zero-Delay Emergency Stop
```text
Part #202 detached from the build plate — pause the print immediately and skip object 202 so the remaining parts finish cleanly!
```
*Or emergency halt:*
```text
STOP! Abort the print immediately!
```

### 12. Open Directly in Bambu Studio from Chat (2 Easy Ways — Zero Code!) & Empirical Calibration (`gedruckt`)

You never need to type `open_in_bambu_studio=True` manually — just ask in plain language in chat:

**Option A — Spontaneously at Stage 2 (after slicing, instead of "Start print"):**
```text
Open the finished sliced file directly in Bambu Studio now!
```

**Option B — Right from your very first prompt:**
```text
Design a 30 mm desk cable grommet, slice it for my Bambu Lab P2S in PLA, and open the finished build plate directly in Bambu Studio afterwards!
```
*(Ideal when you want to hand-paint multi-color zones in Bambu Studio or print via normal Bambu Cloud Mode without Developer Mode / USB flash drive. For normal wireless direct printing, simply reply **"Start print"** at Stage 2.)*

*Optional measured outcome feedback after printing physically:*
```text
gedruckt P007 ok 41g 1h50
```

---

## 5. Supported Bambu Lab Fleet, Limitations & 8 Slicer Archetypes

### Printer Fleet Matrix (10 Registered Models)

| Printer Model | `model_id` | Build Volume (`X × Y × Z mm`) | Nozzles (`mm`) | Default Plate | Dispatch & Wi-Fi Camera |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`Bambu Lab P2S`** *(Default, live hardware-verified)* | `N7` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab X1 Carbon` (`X1C`) / `X1` | `BL-P001` / `BL-P002` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab X1E` | `C13` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab P1S` | `C12` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab P1P` | `C11` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1` | `N2S` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1 Mini` | `N1` | `180 × 180 × 180` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab H2S` | `O1S` | `340 × 320 × 340` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab H2D` / `H2D Pro` | `O1D` | `350 × 320 × 325` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |

*(Supports **AMS / AMS 2 Pro / AMS Lite** slots `0..15` and **external spool** `vt_tray = 254`. Live physical hardware validation in `v1.0.0` was performed on `Bambu Lab P2S`; peer models are verified against the loopback FTPS/MQTT/camera protocol harness.)*

### Current Limitations & Requirements (`v1.0.0`)

- **Newer 2026 Multi-Nozzle / Toolchanger Models (`X2D`, `H2C`, `H3C`, `P3C`):** Not yet registered in `fleet_registry.py` for direct `lan_direct` chat printing (in particular, `X2D` no longer uses classic FTPS upload and relies on Bambu's networking plugin). Dual-nozzle `H2D` (`O1D`) mixed left/right nozzle diameters are also not yet specialized. For all of these printers, **CAD / Blender → 10-point QA → *"Open directly in Bambu Studio"* (`offline_3mf`)** works out of the box.
- **Firmware & Storage Requirements for `lan_direct`:** All 10 supported fleet models require **LAN Only Mode + Developer Mode** enabled on the touchscreen (plus a **MicroSD card** on `X1`/`P1`/`A1` or a **FAT32 USB flash drive** on `P2S`/`H2`). Without Developer Mode / in Cloud Mode, *"Open the finished sliced file directly in Bambu Studio"* (`offline_3mf` / `bambu-connect://`) works on every printer.
- **Operating Systems:** `v1.0.0` supports **Linux and macOS** (no Windows installer yet).

### 8 Slicer Archetypes (`part_intent`)

| `part_intent` | Layer / Walls / Infill | Automated Heuristics |
| :--- | :--- | :--- |
| `draft` | `0.28 mm` · 2 walls · 10 % Grid | Fast fit-check prototypes |
| `standard` | `0.20 mm` · 3 walls · 15 % Gyroid | Balanced everyday parts |
| `structural` | `0.20 mm` · 5 walls · 38 % Gyroid | High strength + `normal(auto)` supports on overhangs |
| `fine_detail` | `0.12 mm` · 3 walls · 18 % Gyroid | `Arachne` walls, slow outer perimeter, `tree(auto)` supports |
| `flexible_tpu` | `0.20 mm` · 3 walls · 15 % Gyroid | `Bambu TPU 95A`, `230 °C` / `40 °C`, `3.5 mm³/s` max volumetric flow, AMS guard (`use_ams=False`) |
| `high_temp_engineering` | `0.20 mm` · 4 walls · 25 % Gyroid | `Bambu ASA`, `260 °C` / `95 °C`, `8 mm` outer auto-brim, enclosure enforcement |
| `watertight_container` | `0.16 mm` · 4 walls · 20 % Gyroid | 6 top/bottom shells, `random` seam for pressure/liquid vessels |
| `multi_color_batch` | `0.20 mm` · multi-extruder | Prime tower enabled, live AMS color/material pre-flight check |

---

## 6. Transport Modes, `${PLUGIN_DATA}` Layout & All 14 MCP Tools

### Transport Modes (`transport_mode`)

1. **`offline_3mf` (Default — Air-Gap / Bambu Studio & Bambu Connect Handoff)**: Zero network traffic to the printer; exports verified `<part_id>_v<version>.gcode.3mf` + `.stl` into `${PLUGIN_DATA}/druckdateien/` with `open_in_bambu_studio=True`, `open_in_bambu_connect=True` (`bambu-connect://import-file`), and optional Google Drive upload.
2. **`lan_direct` (Direct Home/Office Wi-Fi)**: Implicit FTPS (`:990`), TLS MQTT (`:8883`), live camera (`RTSPS :322` / `TLS :6000`), UDP SSDP discovery (`2021`/`1990`) + TLS `:8883` certificate discovery, and seamless Access Code hot-rotation.
3. **`local_bridge` (Remote Cloud Chat → Home Wi-Fi Relay)**: Pure-stdlib zero-dependency HTTP relay run on a home computer/Raspberry Pi and exposed over Tailscale/Cloudflare/SSH:
   ```bash
   export BAMBU_BRIDGE_TOKEN="$(openssl rand -hex 24)"
   export BAMBU_LAN_ACCESS_CODE="<8-char-code-from-touchscreen>"
   python3 -B ~/.gemini/config/plugins/bambu-lab/skills/bambu-printer-connect/scripts/bambu_local_bridge.py \
     --host 127.0.0.1 --port 18880 \
     --printer-ip <PRINTER_LAN_IP> \
     --serial <PRINTER_SERIAL> \
     --printer-model "Bambu Lab P2S"
   ```
4. **`cloud_readonly`**: Read-only status telemetry with zero heating or motion commands.

### Immutable `${PLUGIN_ROOT}` vs. Writable `${PLUGIN_DATA}`

`${PLUGIN_ROOT}` (`~/.gemini/config/plugins/bambu-lab`) remains **100% read-only and free of `__pycache__` / `.pyc`**. All mutable state resides under `${PLUGIN_DATA}` (default: `~/.gemini/antigravity/plugin_data/bambu-lab` in the Antigravity Desktop App, or `~/.local/share/antigravity-bambu-lab` standalone):

```text
~/.gemini/antigravity/plugin_data/bambu-lab/  # ${PLUGIN_DATA} (or ~/.local/share/antigravity-bambu-lab/)
├── venv/                                     # Isolated Python 3.12 runtime (build123d, cadquery, trimesh, ...)
├── bin/                                      # Optional AppImages / CLI binaries
├── secrets/                                  # 0700 directory with 0600 Fernet-encrypted credentials
├── receipts/                                 # Cryptographic <slice_sha256>.json ForensicSliceReceipts
├── work/                                     # Temporary CAD, Blender, slicer, HTML & camera scratch files
├── druckdateien/                             # Air-Gap / Bambu Studio <ID>_v<n>.gcode.3mf + .stl exports
├── printers.json                             # 0600 printer profiles (zero plaintext secrets)
└── print_history.jsonl                       # Empirical gedruckt ok/fehl calibration log
```

### All 14 Canonical MCP Tools (`stdio` + `--cli`)

| Tool | Purpose |
| :--- | :--- |
| `bambu_setup_environment` | Initialize `${PLUGIN_DATA}`, optionally provision `${PLUGIN_DATA}/venv`, report `plugin_version`, binaries & 9 fleet specs. |
| `bambu_configure_printer` | Save redacted printer profile (`lan_direct`, `local_bridge`, `offline_3mf`, `cloud_readonly`), vault/rotate secrets (`prompt_access_code_gui=True`, `rotate_access_code=True`). |
| `bambu_discover_printers` | Auto-discover Bambu Lab printers on Wi-Fi/LAN via UDP SSDP (`2021`/`1990`) + TLS `:8883` Bambu X.509 probe. |
| `bambu_get_printer_state` | Query live temperatures, progress, `sdcard_present` USB/SD status, Developer Mode readiness, AMS/external spool slots & decoded 64-bit HMS faults. |
| `bambu_capture_camera_snapshot` | Capture live build-plate JPEG snapshot over Wi-Fi (`RTSPS :322` RFC 2617 Digest + 1080p H.264 or `TLS :6000`). |
| `bambu_generate_parametric_cad` | Build precision B-Rep CAD parts in `mm` (`Z_min = 0`) via `build123d`, `cadquery`, `openscad`, or `freecad`. |
| `bambu_blender_headless_build` | Run headless `blender -b --factory-startup` with millimeter scaling & `bmesh` manifold repair. |
| `bambu_ingest_and_verify_model` | Normalize 11 3D formats, run 10-point printability QA + auto-orient/repair + bed packing & render 6-panel PNG. |
| `bambu_auto_slice_and_audit` | Flatten 3-layer BBL + local Bambu Studio profiles, apply 8-intent & support rules, slice & seal `slice_sha256`. |
| `bambu_render_ui_preview` | Render zero-CDN CSP-compliant HTML (`plate_viewer_3d` or `safety_approval_card`, `<= 420px`, `EN / DE`). |
| `bambu_start_print` | Verify human approval (`human_confirmed=True` + `PreToolUse` `force_ask`), upload via FTPS (`TLSv1.2` + `close_notify`) & start MQTT job. |
| `bambu_control_print` | QoS-1 print control: `pause`, `resume`, `stop`, `set_speed` (`1..4`), `light_on`, `light_off`, `skip_objects`. |
| `bambu_export_offline_3mf` | Export `<part_id>_v<version>.gcode.3mf` + `.stl` into `druckdateien/`, return `bambu_connect_url`, and optionally launch Bambu Studio (`open_in_bambu_studio=True`) or Bambu Connect (`open_in_bambu_connect=True`). |
| `bambu_record_print_outcome` | Log `gedruckt ok/fehl <weight> <duration>`, update calibration multipliers & return failure remediation. |

---

## 7. Troubleshooting, Clean Uninstall & License

### Troubleshooting

- **`MISSING_RUNTIME_DEPENDENCIES`**: Run `bambu_setup_environment(install_missing_python_deps=True)` in chat or `bash plugins/bambu-lab/scripts/install_global.sh --bootstrap-venv --verify` in terminal.
- **FTPS `550` or `DEVELOPER_MODE_REQUIRED` (P2S / H2 / Auth-Control Firmware)**: Check both requirements: (1) on P2S/H2, insert a **`FAT32` USB flash drive** (`sdcard_present: true`; format via **Settings → USB Storage → Format External Storage**), and (2) enable **LAN Only Mode** + **Developer Mode** under **Settings → LAN Only** (**Settings → Page 3** on A1/A1 Mini; **Settings → WLAN** on P1S/P1P). Without a USB drive or in Cloud Mode, use `bambu_export_offline_3mf(..., open_in_bambu_studio=True)` (or `open_in_bambu_connect=True` on macOS 13+).
- **`MQTT_AUTH_FAILED` / `FTPS_AUTH_FAILED` after regenerating the Access Code on the printer**: Call `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` (masked desktop popup, zero restart) or run `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`.
- **No camera image in chat**: Ensure **Settings → LAN Only → LAN Only Liveview: ON** is enabled on the printer touchscreen, and install `ffmpeg` (`brew install ffmpeg` on macOS / `sudo apt install ffmpeg` on Linux) for RTSPS `:322` 1080p H.264 single-frame decoding.
- **TPU with `use_ams=True`**: Do not load soft `95A`/`85A` TPU into a standard AMS — feed from the external spool holder (`use_ams=False`; automatically maps `ams_mapping: [-1]` + `ams_id: 255` on P2S/H2).

### Clean Uninstall

```bash
rm -rf ~/.gemini/config/plugins/bambu-lab
# Optional: remove cached runtime venv, encrypted secrets, slice receipts, and exports:
rm -rf ~/.gemini/antigravity/plugin_data/bambu-lab ~/.local/share/antigravity-bambu-lab
```

### License, Third-Party Notices & Trademarks

Released as Open Source under the **[MIT License](../LICENSE)** — **Copyright (c) 2026 Stefan Rohringer**.  
Third-party SPDX licenses, Bambu Studio / OrcaSlicer `AGPL-3.0` clean-process boundaries, and trademark notices are documented in [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md). *Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *Bambu Connect*, *AMS*, and printer model designations (*P2S*, *X1C*, *P1S*, *A1*, *H2D*, etc.) are trademarks of **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**; *3D Print Studio for Bambu Lab* is an independent open-source project and is not affiliated with, sponsored by, or endorsed by Bambu Lab.
