# 3D Print Studio for Bambu Lab (`bambu-lab`)

**Version `1.0.0`** · **License: [MIT](LICENSE)** · **Author: Stefan Rohringer** · **Platform: Linux & macOS**  
**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](README.de.md)**

![3D Print Studio for Bambu Lab](docs/assets/social-preview.jpg)

**3D Print Studio for Bambu Lab** (`bambu-lab`, `v1.0.0`) is an all-in-one, standalone native **Antigravity Plugin** (App, CLI & IDE on Linux & macOS) that turns natural-language ideas in chat into precision 3D CAD or Blender models (built-in `build123d` & `CadQuery`, plus local `OpenSCAD`, `FreeCAD`, or `Blender`), runs 10-point geometric & 6-panel visual QA, slices automatically with local **Bambu Studio / OrcaSlicer** 1:1 factory profiles (supports, brim, infill) into forensically verified `.gcode.3mf` plates (`slice_sha256`), previews interactive 3D G-code toolpaths (`EN / DE`) and live Wi-Fi camera snapshots in chat, and dispatches prints to **Bambu Lab 3D printers** (`lan_direct` over home Wi-Fi, `offline_3mf` handoff to Bambu Studio / Bambu Connect, or `local_bridge` for remote sessions).

- **Full User Manual & 12 Copy-Paste Example Prompts:** **[`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)** ([Deutsch](docs/USER_GUIDE.de.md))
- **Release History & Versioning:** **[`CHANGELOG.md`](CHANGELOG.md)** ([Deutsch](docs/de/CHANGELOG.md)) · **[`VERSION`](VERSION)**
- **Security, Privacy & Contributing:** **[`SECURITY.md`](SECURITY.md)** ([Deutsch](docs/de/SECURITY.md)) · **[`PRIVACY.md`](PRIVACY.md)** ([Deutsch](docs/de/PRIVACY.md)) · **[`CONTRIBUTING.md`](CONTRIBUTING.md)** ([Deutsch](docs/de/CONTRIBUTING.md))

---

## Mandatory 3-Stage Human-in-the-Loop Hardware Approval

> [!CAUTION]
> **No heating and no axis motion ever start without multi-stage human approval:**
> 1. **Approval Gate 1 — Graphical 3D Design Gate (BEFORE Slicing):** After building a CAD or Blender part, the agent stops and embeds the **interactive 3D Build-Plate Viewer (`STAGE 1 · 3D DESIGN GATE`, switchable `EN / DE`)** with `>45°` overhang heatmap, supports/brim recommendations, and 6-panel QA sheet. Only after you approve shape & dimensions does slicing run.
> 2. **Approval Gate 2 — Graphical Slicer, Supports & Safety Cockpit (BEFORE Printing):** After slicing, the agent stops again and presents both the **Bambu-Studio-colored 3D G-Code Layer Viewer (`STAGE 2 · SLICED PLATE` with orange walls, green supports, cyan brim, red infill & interactive `Layer 1..N` slider)** and the **Safety Cockpit (`STAGE 2 · SLICER & SAFETY GATE`, `EN / DE`)** displaying **Supports (`ON/OFF`), Brim (`ON/OFF`), Profile, Dimensions, Filament/AMS Slot, Temperatures, Weight, Print Time, Plate Thumbnail, and Live Wi-Fi Camera Snapshot**.
> 3. **Approval Gate 3 — Uncacheable Native App Dialog (`hooks.json` `PreToolUse` → `force_ask`):** [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) cryptographically verifies the `slice_sha256` receipt and on-disk `.gcode.3mf` before every `bambu_start_print` call — tampered/unverified files are hard-blocked (`deny`); valid receipts enforce an uncacheable **Allow / Deny** dialog in the Antigravity App (`force_ask`), even in Auto/Turbo mode. Emergency stops (`stop`, `pause`, `light_on`, `light_off`) execute immediately (`allow`).

---

## 60-Second Quickstart (Linux & macOS)

1. **Install into your Antigravity Desktop App (`~/.gemini/config/plugins/bambu-lab`)**:
   ```bash
   bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
   ```
   *(Optional — if you also have `antigravity-cli` installed, you can validate and install via `agy plugin validate --strict ./plugins/bambu-lab && agy plugin install ./plugins/bambu-lab`.)*
2. **Open in Antigravity App & pair your Bambu Lab printer over Wi-Fi**:
   - Open **Settings → General → Interface Layout → Software Engineering** → **Plugins → Installed → 3D Print Studio for Bambu Lab (`1.0.0`)**.
   - For direct wireless printing & live camera over home Wi-Fi *(no Ethernet cable needed — Bambu's "LAN Only" runs over Wi-Fi!)*:
     - **Bambu Lab P2S / H2 / X1:** **Gear (`Settings`) → `LAN Only` → `LAN Only Mode`: ON** (+ **`LAN Mode Liveview`: ON** under `LAN Only` or `General`) → **`Developer Mode`: ON** + storage media (**FAT32 USB flash drive** in the P2S/H2 USB port — format in 5 seconds via **`Settings → USB Storage → Format External Storage`**; **MicroSD card** on X1; verified live via `sdcard_present: true`). *Without a USB stick or in Cloud Mode, simply ask in plain chat: "Open the sliced plate directly in Bambu Studio!" (no code flags needed — the agent triggers `open_in_bambu_studio=True` or `bambu-connect://import-file` automatically).*
     - **A1 / A1 Mini:** **`Settings` → Page 3 → `LAN Only Mode`: ON → `Developer Mode`: ON** · **P1S / P1P:** **`Settings` → `WLAN` → `LAN Only Mode`: ON → `Developer Mode`: ON**.
   - **Zero-Restart Protected 8-Character LAN Access Code & Anytime Rotation:** `bambu_configure_printer(..., prompt_access_code_gui=True)` opens a masked native OS password window (`zenity` / `kdialog` / `osascript` / `tkinter` / `127.0.0.1` loopback vault) and encrypts directly into `~/.gemini/antigravity/plugin_data/bambu-lab/secrets/` (`0600` Fernet) — **active immediately in the running chat with zero Antigravity App restart** (terminal alternative: `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`).
   - **Antigravity Mobile (Android & iOS) via Remote Control:** Pair your desktop Antigravity App or `agy --hub` with **Remote Control** to inspect 3D G-code layer previews, view 1080p live P2S camera snapshots, and approve Stage 3 `force_ask` print prompts from your phone's *Needs you* notification queue.

---

## Quickstart Example Prompts (All 12 in [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md))

- **Discover & Pair Wi-Fi Printer:** *"Find my Bambu Lab printer on Wi-Fi, inspect Developer Mode readiness, AMS filament slots, and temperatures, and pair it securely!"*
- **CAD Idea → Slicer (with Supports) → Approval:** *"Design a wall-mounted studio headphone hanger (48 mm headband width, two 4.5 mm countersunk holes), auto-enable supports for overhangs, show me the 3D preview and Safety Card, and wait for my approval before printing."*
- **Live Wi-Fi Camera in Chat:** *"Turn on the chamber light, show me a live camera snapshot of the build plate in chat, and report current layer, remaining time, and temperatures."*
- **Fast < 10-Min TPU Gasket / Flex Test:** *"Design a small TPU flat gasket (24 mm OD, 16 mm ID, 2.4 mm thick), stop at Stage 1 for my 3D design approval, then slice with `flexible_tpu` on the external spool (not AMS)."*
- **Open Directly in Bambu Studio on Desktop (2 Ways in Chat, Zero Code Needed):**
  - *Spontaneously at Stage 2 (after slicing, instead of "Start print"):* *"Open the finished sliced file directly in Bambu Studio now!"*
  - *Or right from your first prompt:* *"Design … , slice it for my Bambu Lab P2S, and open the finished build plate in Bambu Studio afterwards!"*

---

## Compatibility & Limitations (v1.0.0)

`v1.0.0` registers **10 Bambu Lab models** (`P2S` live hardware-verified; `X1C`, `X1`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, and `H2D` / `H2D Pro` verified against the loopback protocol harness). Full fleet matrix in **[`docs/USER_GUIDE.md` §5](docs/USER_GUIDE.md#5-supported-bambu-lab-fleet-limitations--8-slicer-archetypes)**:

- **Newer 2026 Multi-Nozzle / Toolchanger Models (`X2D`, `H2C`, `H3C`, `P3C`):** Not yet registered in `fleet_registry.py` for direct `lan_direct` printing (`X2D` no longer uses classic FTPS upload and relies on Bambu's networking plugin); CAD / Blender → 10-point QA → *"Open directly in Bambu Studio"* (`offline_3mf`) works for any printer. Mixed left/right nozzle diameters on dual-nozzle `H2D` are not yet specialized.
- **Firmware & Storage for `lan_direct`:** All 10 supported models require **LAN Only Mode + Developer Mode** on the touchscreen (plus a **MicroSD card** on `X1`/`P1`/`A1` or a **FAT32 USB flash drive** on `P2S`/`H2`). Without Developer Mode, *"Open the finished sliced file directly in Bambu Studio"* (`offline_3mf`) works on every printer.
- **Operating Systems:** `v1.0.0` supports **Linux and macOS** (no Windows installer yet).

---

## Repository Layout

```text
.
├── VERSION                              # Canonical Semantic Version (1.0.0)
├── README.md / README.de.md             # Project overview (English / Deutsch)
├── CHANGELOG.md                         # Release history (English)
├── CONTRIBUTING.md                      # Developer & release guide (English)
├── SECURITY.md                          # Hardware & credential security policy (English)
├── PRIVACY.md                           # Local-first zero-telemetry privacy policy (English)
├── LICENSE / THIRD_PARTY_NOTICES.md     # MIT License (Stefan Rohringer) & SPDX notices
├── pyproject.toml                       # Workspace metadata (v1.0.0, MIT) & pytest configuration
├── .agents/plugins.json                 # Workspace auto-discovery manifest
├── docs/
│   ├── assets/social-preview.jpg        # Project banner & OpenGraph social preview
│   ├── USER_GUIDE.md                    # Complete English user manual & 12 prompts
│   ├── USER_GUIDE.de.md                 # Complete German user manual & 12 prompts
│   └── de/                              # German companion docs (CHANGELOG, CONTRIBUTING, SECURITY, PRIVACY)
├── examples/
│   └── druckdateien/                    # Clean-room sample .gcode.3mf & .stl export bundle
├── scripts/
│   └── validate_plugin.py               # Strict offline Antigravity v1 schema validator
├── plugins/
│   └── bambu-lab/                       # Redistributable Antigravity plugin (${PLUGIN_ROOT})
│       ├── plugin.json                  # Strict Antigravity v1 manifest (MIT, v1.0.0)
│       ├── README.md                    # Concise Marketplace Overview Card (~4.0 KB)
│       ├── LICENSE                      # MIT License (Stefan Rohringer)
│       ├── mcp_config.json              # Zero-bytecode MCP stdio launcher (bambu-lab_bambu)
│       ├── hooks.json                   # Relative-path PreToolUse hardware safety hook
│       ├── assets/logo.svg              # 128x128 square SVG icon (~10% transparent padding)
│       ├── agents/bambu-print-engineer.md # Focused 3D CAD & Bambu slicer engineer agent
│       ├── rules/AGENTS.md              # Slim (~2.7 KB) core safety & credential rules
│       ├── scripts/                     # MCP server, PreToolUse hook, installer & bambu_runtime/
│       └── skills/                      # 3 on-demand skills (design-to-print, dfm-slicing, connect)
└── tests/                               # Unit, integration & 4-tier 204-test E2E suite
```

---

## Running Validation, Tests & Version Checks

```bash
# Validate strict Antigravity v1 plugin schema & clean root layout offline
python3 -B scripts/validate_plugin.py --strict plugins/bambu-lab

# Check CLI & installer versions
bash plugins/bambu-lab/scripts/install_global.sh --version
python3 -B plugins/bambu-lab/scripts/bambu_mcp_server.py --version

# Run unit, security, portability & integration tests (zero bytecode)
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration

# Validate & execute the 4-tier 204-test opaque-box E2E suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py
```

## License, Privacy & Trademarks

- **License:** Open Source under the **[MIT License](LICENSE)** — **Copyright (c) 2026 Stefan Rohringer** (see also [`plugins/bambu-lab/LICENSE`](plugins/bambu-lab/LICENSE)).
- **Third-Party & Bambu Studio AGPL-3.0 Process Boundary:** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Hardware Security & Zero-Telemetry Privacy Policy (EN / DE):** [`SECURITY.md`](SECURITY.md) ([DE](docs/de/SECURITY.md)) · [`PRIVACY.md`](PRIVACY.md) ([DE](docs/de/PRIVACY.md)).
- **Trademark Notice:** *Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *Bambu Connect*, *AMS*, and printer model designations (*P2S*, *X1C*, *P1S*, *A1*, *H2D*, etc.) are trademarks of **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**. *3D Print Studio for Bambu Lab* is an independent open-source project and is not affiliated with, sponsored by, or endorsed by Bambu Lab.
