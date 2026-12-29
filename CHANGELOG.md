# Changelog

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](CHANGELOG.de.md)**

All notable changes to **Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)** are documented in this file.  
This project adheres to **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) and **[Keep a Changelog](https://keepachangelog.com/)**.

---

## [1.4.0] - 2026-12-29

### Added
- **RFC 2617 RTSP Digest Authentication & Real P2S 1080p H.264 (`PT=96`) Camera Decoding (`camera_client.py`)**:
  - [`camera_client.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/camera_client.py) now negotiates both `Basic` and **RFC 2617 / RFC 2069 `WWW-Authenticate: Digest`** challenges (`MD5`, `MD5-sess`, `SHA-256`, with or without `qop="auth"`) on RTSPS (`:322`), preventing `401 Unauthorized` rejections on Live555-based Bambu Lab P2S / H2 / X1 camera servers.
  - Added full **RFC 6184 RTP H.264 (`PT=96`, Single NAL, `STAP-A`, `FU-A`)** Annex-B keyframe depacketization over the authenticated TLS socket (plus `rtsp://` -> `rtsps://` SDP `a=control:` rewrite to prevent `:322` `301` redirect loops) with zero-network `stdin` `ffmpeg` / `PyAV` JPEG decoding (never exposing LAN Access Codes on subprocess `argv`).
- **1-Command Local Bambu Studio Desktop Launch (`open_in_bambu_studio=True`)**:
  - Added `open_in_bambu_studio` to `bambu_export_offline_3mf` ([`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py), [`offline_and_outcomes.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/offline_and_outcomes.py)) to open forensically verified `.gcode.3mf` plates directly in local Bambu Studio / OrcaSlicer — ideal for printing to the **Bambu Lab P2S internal eMMC cache without a USB flash drive** or while keeping **Bambu Cloud & Bambu Handy** active.

### Fixed
- **Bambu Lab P2S Fresh USB Flash Drive `/cache` Auto-Creation & Hardware Diagnostics (`ftps_client.py`, `mqtt_client.py`)**:
  - [`ftps_client.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/ftps_client.py) now automatically issues `MKD /cache` + `CWD /cache` when a newly formatted FAT32/exFAT USB flash drive on P2S/H2 returns `550` on initial `CWD /cache`, and surfaces exact P2S hardware guidance (external USB flash drive required on FTPS `:990` + exact touchscreen menu **`Settings -> LAN Only`** for `LAN Only Mode`, `Developer Mode`, and `LAN Only Liveview`).
- **Privacy Documentation (`PRIVACY.md` / `PRIVACY.de.md`)**:
  - Added transparent zero-telemetry data & local network privacy notices in English and German.

---

## [1.3.0] - 2026-12-29

### Added
- **Zero-Restart, Zero-Collision Local Access Code Vault (`prompt_access_code_gui=True` & `--set-access-code`)**:
  - Added [`local_pairing.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/local_pairing.py) and `prompt_access_code_gui=True` on `bambu_configure_printer`: opens a native masked OS password popup (`zenity` / `kdialog` / `tkinter` on Linux, `osascript` on macOS, or an ephemeral `127.0.0.1` CSRF-protected one-time browser form) inside the running MCP `stdio` server and writes `${PLUGIN_DATA}/secrets/<printer_id>.access_code.enc` (`0600` Fernet) directly — eliminating `<credential-card>` duplicate-key collisions and requiring **zero Antigravity App restart**.
  - Added `--set-access-code` (hidden terminal input via `getpass`) and `--sync-env-secrets` CLI helpers on [`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py) plus automatic multi-env fallback (`BAMBU_LAN_ACCESS_CODE` / `BAMBU_*_ACCESS_CODE`) and automatic healing of custom `access_code_env` overrides while preserving existing `printer_ip`, `ams_enabled`, and `serial`.

### Fixed
- **Unified Antigravity Native `${PLUGIN_DATA}` Path Detection (`~/.gemini/antigravity/plugin_data/bambu-lab`)**:
  - [`env_bootstrap.py`](plugins/bambu-lab/scripts/bambu_runtime/env_bootstrap.py), [`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py), and [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) now automatically detect Antigravity Desktop App's native `~/.gemini/antigravity/plugin_data/bambu-lab` directory whenever `PLUGIN_DATA` / `--data-dir` is omitted, ensuring `install_global.sh --bootstrap`, CLI vault helpers, and `PreToolUse` receipt verification always share the exact same runtime directory as the live MCP server.

---

## [1.2.0] - 2026-12-29

### Changed
- **Lean Installed Plugin Footprint (`~83%` Smaller Markdown/Metadata & `~78%` Smaller Always-On Rule Context)**:
  - Replaced the 314-line (`28 KB`) in-plugin `README.md` with a concise 35-line (`~2.4 KB`) Marketplace Overview Card tailored for Antigravity's **Plugins → Installed → Overview** panel, moving the complete 12-prompt manuals to [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) and [`docs/USER_GUIDE.de.md`](docs/USER_GUIDE.de.md).
  - Slimmed always-on [`plugins/bambu-lab/rules/AGENTS.md`](plugins/bambu-lab/rules/AGENTS.md) from `10.9 KB` down to `~2.3 KB` (`~78%` fewer always-on context tokens per chat) while preserving every credential, `${PLUGIN_DATA}`, and 3-stage human approval guardrail.
  - Removed non-standard root clutter (`README.de.md`, `THIRD_PARTY_NOTICES.md`, `VERSION`, root `requirements.txt`), redundant second agent/glob rule, and moved [`scripts/validate_plugin.py`](scripts/validate_plugin.py) (`25 KB`) out of the installed plugin directory to the repository root `scripts/` folder (now enforcing strict root-directory hygiene against unrecognized files).

---

## [1.1.0] - 2026-12-29

### Added
- **Full Antigravity Plugin Specification & Marketplace Readiness (`agy plugin validate --strict`)**:
  - Bundled custom agents under [`plugins/bambu-lab/agents/`](plugins/bambu-lab/agents/): [`bambu-print-engineer.md`](plugins/bambu-lab/agents/bambu-print-engineer.md) (`mainAgent: true`, `subagent: true`, selectable via App UI or `agy --agent bambu-print-engineer`) and [`bambu-safety-auditor.md`](plugins/bambu-lab/agents/bambu-safety-auditor.md) (read-only 3D mesh & `.gcode.3mf` forensic subagent), populating the **Agents** tab in Antigravity.
  - Glob-triggered rule [`plugins/bambu-lab/rules/bambu-3d-files.md`](plugins/bambu-lab/rules/bambu-3d-files.md) (`trigger: glob`, comma-separated `globs` string for `.scad`, `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.blend`, `.FCStd`) alongside always-on [`rules/AGENTS.md`](plugins/bambu-lab/rules/AGENTS.md), populating the **Rules** tab.
  - Skill-scoped approval gate reference [`skills/bambu-design-to-print/references/approval-gates.md`](plugins/bambu-lab/skills/bambu-design-to-print/references/approval-gates.md) plus `license` and `compatibility` frontmatter across all three `SKILL.md` files.
  - Pure-stdlib offline strict validator [`plugins/bambu-lab/scripts/validate_plugin.py`](plugins/bambu-lab/scripts/validate_plugin.py) (`--strict`, `--json`, `0755`), integrated into `install_global.sh --verify`.

### Changed
- **Strict `https://antigravity.google/schemas/v1/plugin.json` Compliance**:
  - Moved custom `"category": "hardware"` metadata into `"extensions": {"com.google.antigravity": {"category": "hardware"}}` to satisfy `"additionalProperties": false` in the official v1 JSON schema, added `author.url`, `homepage`, and `repository`, and tuned `description` to `148` characters (`120–160` Marketplace card sweet spot).
  - Added `"enabled": true` and migrated [`plugins/bambu-lab/hooks.json`](plugins/bambu-lab/hooks.json) to relative `./scripts/pre_print_safety_hook.py` execution without literal `${PLUGIN_ROOT}` template tokens.
  - Updated [`plugins/bambu-lab/assets/logo.svg`](plugins/bambu-lab/assets/logo.svg) with `~10%` transparent outer padding (`13 px` inset inside `128 × 128`) and high-contrast Light/Dark border.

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
