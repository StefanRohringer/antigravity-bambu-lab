# Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)

**Version `1.1.0`** · **License: [MIT](LICENSE)** · **Author: Stefan Rohringer** · **Platform: Linux & macOS**  
**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](README.de.md)**

`bambu-lab` (`v1.1.0`) is a standalone native **Antigravity Plugin** (App, CLI & IDE on Linux & macOS) that turns natural-language ideas in chat into precision 3D CAD or Blender models (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`, `Blender`), runs 10-point geometric & 6-panel visual QA, slices automatically with supports/brim/infill into forensically verified `.gcode.3mf` plates (`slice_sha256`), previews interactive 3D G-code toolpaths (`EN / DE`) and live Wi-Fi camera snapshots in chat, and dispatches prints directly to **Bambu Lab 3D printers** (`lan_direct` over home Wi-Fi, `offline_3mf` for Bambu Studio, `local_bridge` for remote sessions, `cloud_readonly`).

- **Full Plugin User Manual (12 Copy-Paste Example Prompts):** **[`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md)** ([Deutsch](plugins/bambu-lab/README.de.md))
- **Release History & Versioning:** **[`CHANGELOG.md`](CHANGELOG.md)** ([Deutsch](CHANGELOG.de.md)) · **[`VERSION`](VERSION)**
- **Security & Contributing:** **[`SECURITY.md`](SECURITY.md)** ([Deutsch](SECURITY.de.md)) · **[`CONTRIBUTING.md`](CONTRIBUTING.md)** ([Deutsch](CONTRIBUTING.de.md))

---

## Mandatory 3-Stage Human-in-the-Loop Hardware Approval

> [!CAUTION]
> **No heating and no axis motion ever start without multi-stage human approval:**
> 1. **Approval Gate 1 — Graphical 3D Design Gate (BEFORE Slicing):** After building a CAD or Blender part, the agent stops and embeds the **interactive 3D Build-Plate Viewer (`STAGE 1 · 3D DESIGN GATE`, switchable `EN / DE`)** with `>45°` overhang heatmap, supports/brim recommendations, and 6-panel QA sheet. Only after you approve shape & dimensions does slicing run.
> 2. **Approval Gate 2 — Graphical Slicer, Supports & Safety Cockpit (BEFORE Printing):** After slicing, the agent stops again and presents both the **Bambu-Studio-colored 3D G-Code Layer Viewer (`STAGE 2 · SLICED PLATE` with orange walls, green supports, cyan brim, red infill & interactive `Layer 1..N` slider)** and the **Safety Cockpit (`STAGE 2 · SLICER & SAFETY GATE`, `EN / DE`)** displaying **Supports (`ON/OFF`), Brim (`ON/OFF`), Profile, Dimensions, Filament/AMS Slot, Temperatures, Weight, Print Time, Plate Thumbnail, and Live Wi-Fi Camera Snapshot**.
> 3. **Approval Gate 3 — Uncacheable Native App Dialog (`hooks.json` `PreToolUse` → `force_ask`):** [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) cryptographically verifies the `slice_sha256` receipt and on-disk `.gcode.3mf` before every `bambu_start_print` call — tampered/unverified files are hard-blocked (`deny`); valid receipts enforce an uncacheable **Allow / Deny** dialog in the Antigravity App (`force_ask`), even in Auto/Turbo mode. Emergency stops (`stop`, `pause`, `light_on`, `light_off`) execute immediately (`allow`).

---

## 60-Second Quickstart (Antigravity App, CLI & IDE — Linux & macOS)

1. **Validate & install the plugin (`agy plugin` CLI or standalone installer)**:
   ```bash
   # Option A — Official Antigravity CLI (validates strict v1 schema, installs plugin & registers bundled agents):
   agy plugin validate --strict ./plugins/bambu-lab
   agy plugin install ./plugins/bambu-lab
   agy plugin list
   agy agents

   # Option B — Standalone installer (copies to ~/.gemini/config/plugins/bambu-lab + optional Python CAD/3D venv bootstrap):
   bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
   ```
2. **Enable in Antigravity App & pair your Bambu Lab printer over Wi-Fi**:
   - Open **Settings → General → Interface Layout → Software Engineering** → under **Plugins → Installed**, open **`Bambu Lab 3D Print Studio`** (`bambu-lab` `v1.1.0`) — populating all 5 detail tabs (**Overview**, **Skills**, **MCP**, **Agents**, and **Rules**). You can click one of the 3 starter prompt chips directly, invoke `/bambu-design-to-print`, select the **`bambu-print-engineer`** session agent (`agy --agent bambu-print-engineer`), or simply describe your 3D idea in chat.
   - For direct wireless printing & live camera over home Wi-Fi *(no Ethernet cable needed — Bambu's "LAN Only" runs over Wi-Fi!)*:
     - **Bambu Lab P2S / H2 / X1:** **Gear (`Settings`) → `LAN Only` → `LAN Only Mode`: ON** (+ **`LAN Mode Liveview`: ON**) → **`Developer Mode`: ON**.
     - **A1 / A1 Mini:** **`Settings` → Page 3 → `LAN Only Mode`: ON → `Developer Mode`: ON** · **P1S / P1P:** **`Settings` → `WLAN` → `LAN Only Mode`: ON → `Developer Mode`: ON**.
   - **Protected 8-Character LAN Access Code & Anytime Rotation:** Never type your Access Code in chat text — enter it in the masked `<credential-card kind="raw_secret" env-var="BAMBU_LAN_ACCESS_CODE">` prompt (`0600` Fernet-encrypted locally in `~/.local/share/antigravity-bambu-lab/secrets/`). You can regenerate the code on the Bambu touchscreen anytime; the plugin hot-rotates or resets via `rotate_access_code=True` without losing your IP or printer settings.
   - Or keep `offline_3mf` mode (zero touchscreen changes) to export verified `.gcode.3mf` plates to `druckdateien/` for 1-click opening in **Bambu Studio**.

---

## Quickstart Example Prompts (All 12 in [`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md))

- **Discover & Pair Wi-Fi Printer:** *"Find my Bambu Lab printer on Wi-Fi, inspect Developer Mode readiness, AMS filament slots, and temperatures, and pair it securely!"*
- **CAD Idea → Slicer (with Supports) → Approval:** *"Design a wall-mounted studio headphone hanger (48 mm headband width, two 4.5 mm countersunk holes), auto-enable supports for overhangs, show me the 3D preview and Safety Card, and wait for my approval before printing."*
- **Live Wi-Fi Camera in Chat:** *"Turn on the chamber light, show me a live camera snapshot of the build plate in chat, and report current layer, remaining time, and temperatures."*
- **Fast < 10-Min TPU Flex Test:** *"Create a tiny flexible TPU cable ring (< 10 min), slice it with `flexible_tpu` on the external spool (not AMS!), and show me the preview and duration for approval."*

---

## Repository Layout

```text
.
├── VERSION                             # Canonical Semantic Version (1.1.0)
├── CHANGELOG.md / CHANGELOG.de.md      # Release history (English / Deutsch)
├── CONTRIBUTING.md / CONTRIBUTING.de.md# Developer & release guide (English / Deutsch)
├── SECURITY.md / SECURITY.de.md        # Hardware & credential security policy (English / Deutsch)
├── LICENSE                             # Open-Source MIT License (Stefan Rohringer)
├── THIRD_PARTY_NOTICES.md              # Dependency SPDX notices & AGPL-3.0 CLI boundary
├── README.md / README.de.md            # Root documentation (English / Deutsch)
├── .agents/
│   └── plugins.json                    # Workspace auto-discovery manifest
├── plugins/
│   └── bambu-lab/                      # Standalone redistributable plugin (${PLUGIN_ROOT})
│       ├── VERSION                     # Plugin Semantic Version (1.1.0)
│       ├── plugin.json                 # Strict Antigravity v1 manifest (MIT, v1.1.0)
│       ├── mcp_config.json             # Zero-bytecode MCP stdio launcher (bambu-lab_bambu)
│       ├── hooks.json                  # Relative-path PreToolUse hardware safety hook
│       ├── README.md / README.de.md    # Complete user manual & 12 prompts (English / Deutsch)
│       ├── THIRD_PARTY_NOTICES.md      # Packaged third-party notices
│       ├── requirements.txt            # Pinned CAD/OCCT/mesh/slicer/MCP dependencies
│       ├── LICENSE                     # MIT License (Stefan Rohringer)
│       ├── assets/logo.svg             # 128x128 square SVG icon (~10% transparent padding)
│       ├── agents/
│       │   ├── bambu-print-engineer.md # Primary/subagent 3D CAD & Bambu slicer engineer
│       │   └── bambu-safety-auditor.md # Read-only printability & 3MF forensic subagent
│       ├── rules/
│       │   ├── AGENTS.md               # Always-on hardware safety & 3-gate approval rules
│       │   └── bambu-3d-files.md       # Glob rule (*.scad, *.step, *.stl, *.3mf, *.blend)
│       ├── scripts/
│       │   ├── validate_plugin.py      # Offline strict v1 schema & checklist validator (0755)
│       │   ├── install_global.sh       # Linux/macOS installer (--bootstrap, --verify, --version)
│       │   ├── pre_print_safety_hook.py# Pure-stdlib PreToolUse hook (deny / force_ask / allow)
│       │   ├── bambu_mcp_server.py     # Pure-stdlib cold-start MCP stdio + --cli server (14 tools)
│       │   └── bambu_runtime/          # CAD, visual QA, profile flattener, forensics, transports, EN/DE UI
│       └── skills/
│           ├── bambu-design-to-print/  # Idea -> CAD/Blender -> QA -> Slice -> Approval -> Print
│           ├── bambu-dfm-and-slicing/  # 56 clean-room profiles + runtime local Bambu Studio discovery
│           └── bambu-printer-connect/  # Wi-Fi FTPS/MQTT, code rotation, Air-Gap & bambu_local_bridge.py
├── pyproject.toml                      # Workspace metadata (v1.1.0, MIT) & pytest configuration
└── tests/
    ├── unit/                           # Unit, strict plugin schema, security & portability tests
    ├── integration/                    # MCP stdio, SEP-1865 EN/DE UI & installer integration tests
    └── e2e/                            # 4-tier 204-test opaque-box E2E suite & loopback P2S harness
```

---

## Running Validation, Tests & Version Checks

```bash
# Validate strict Antigravity v1 plugin schema & Marketplace checklist offline
python3 -B plugins/bambu-lab/scripts/validate_plugin.py --strict plugins/bambu-lab

# Check CLI & installer versions
bash plugins/bambu-lab/scripts/install_global.sh --version
python3 -B plugins/bambu-lab/scripts/bambu_mcp_server.py --version

# Run unit, security, portability & integration tests (zero bytecode)
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration

# Validate & execute the 4-tier 204-test opaque-box E2E suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py
```

## License & Security

- **License:** Open Source under the **[MIT License](LICENSE)** — **Copyright (c) 2026 Stefan Rohringer** (see also [`plugins/bambu-lab/LICENSE`](plugins/bambu-lab/LICENSE)).
- **Third-Party & Bambu Studio AGPL-3.0 Process Boundary:** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Hardware & Credential Security Policy (EN / DE):** [`SECURITY.md`](SECURITY.md).
