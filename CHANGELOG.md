# Changelog

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](CHANGELOG.de.md)**

All notable changes to **Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)** are documented in this file.  
This project adheres to **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) and **[Keep a Changelog](https://keepachangelog.com/)**.

---

## [1.0.0] - 2026-12-29

### Added
- **International English Repository Standard + Complete German (`*.de.md`) Edition**:
  - 100% English primary repository documentation ([`README.md`](README.md), [`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md), [`CHANGELOG.md`](CHANGELOG.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md)) paired 1:1 with dedicated German editions ([`README.de.md`](README.de.md), [`plugins/bambu-lab/README.de.md`](plugins/bambu-lab/README.de.md), [`CHANGELOG.de.md`](CHANGELOG.de.md), [`CONTRIBUTING.de.md`](CONTRIBUTING.de.md), [`SECURITY.de.md`](SECURITY.de.md)).
  - Interactive `EN / DE` language toggle (`#btn-lang`) and `language` parameter (`"en"` | `"de"`) in both zero-CDN graphical UI widgets (`plate_viewer_3d` and `safety_approval_card`).
- **Seamless LAN Access Code Protection & Anytime Touchscreen Rotation**:
  - `rotate_access_code=True` option on `bambu_configure_printer` (purges stale `0600` Fernet `.enc` vault entries while preserving IP, model, and transport settings) plus automatic hot-rotation across all 4 live Wi-Fi LAN operations (`MQTT :8883`, `FTPS :990`, `RTSPS :322`, `TLS :6000`) whenever the 8-character Access Code is regenerated on the Bambu touchscreen.
- **AGPL-Clean Bambu Studio Capabilities under MIT**:
  - Runtime discovery of locally installed Bambu Studio / OrcaSlicer `system/BBL` presets (`discover_local_bambu_studio_profile_dirs`, zero AGPL file redistribution).
  - Bambu-Studio-colored 3D G-code toolpath, green Supports (`#22c55e`), cyan Brim (`#06b6d4`), red Infill (`#ef4444`), and interactive `Layer 1..N` slider inside `plate_viewer.py` for sliced `.gcode.3mf` plates.
- **Unified Semantic Versioning (`1.0.0`)**:
  - Synchronized `VERSION`, `plugins/bambu-lab/VERSION`, `plugin.json`, `pyproject.toml`, `bambu_runtime.__version__`, `plugin_version` in `bambu_setup_environment`, and `-V` / `--version` CLI flags on `install_global.sh` and `bambu_mcp_server.py`.

---

## [0.4.0] - 2026-12-29

### Added
- **3-Stage Graphical Human-in-the-Loop Approval Workflow**: `STAGE 1 · 3D DESIGN GATE` (before slicing) and `STAGE 2 · SLICER & SAFETY GATE` graphical cockpit (Supports, Brim, Profile, Filament/AMS, Temps, Mass/Time, Plate Thumbnail & Live Camera before printing) ahead of Stage 3 `PreToolUse` `force_ask`.

## [0.3.0] - 2026-12-29

### Changed
- **Fast Runtime Venv Probe (`~2 ms`)**: `ensure_runtime_venv(install_missing=True)` skips redundant `pip`/`uv` invocations when all 16 required Python modules are already importable in `${PLUGIN_DATA}/venv`.

## [0.2.0] - 2026-12-29

### Added
- **Wi-Fi Auto-Discovery & Auto-Serial Extraction**: Dual-port UDP SSDP (`:2021` + `:1990`), `SO_REUSEPORT` passive `NOTIFY` listener, `/24` TLS `:8883` Bambu X.509 certificate fallback, and automatic 15-character serial extraction from the printer's TLS certificate.

## [0.1.0] - 2026-12-29

### Added
- **Initial Native Antigravity Hardware Plugin Release**: 14 canonical MCP tools (`stdio` + `--cli`), parametric CAD (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`) & headless `Blender`, 10-point printability & 6-panel visual QA, 3-layer BBL profile flattener (9 Bambu fleet models, 8 `part_intent` archetypes), 10-point `.gcode.3mf` forensic validator (`slice_sha256`), `0600` Fernet secret vault, `PreToolUse` fail-closed safety hook, Wi-Fi `lan_direct` / `local_bridge` / `offline_3mf` / `cloud_readonly` transports, and 4-tier 204-test opaque-box E2E suite.
