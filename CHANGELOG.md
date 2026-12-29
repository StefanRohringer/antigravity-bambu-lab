# Changelog

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](docs/de/CHANGELOG.md)**

All notable changes to **3D Print Studio for Bambu Lab (`bambu-lab`)** are documented in this file.  
This project adheres to **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) and **[Keep a Changelog](https://keepachangelog.com/)**.

---

## [1.0.0] - 2026-12-29

### Added
- **Native Google Antigravity Hardware Plugin (`bambu-lab`, Strict `v1` Schema)**:
  - Complete standalone plugin compliant with `https://antigravity.google/schemas/v1/plugin.json` (`0 errors, 0 warnings`), bundling 3 on-demand skills (`/bambu-design-to-print`, `/bambu-dfm-and-slicing`, `/bambu-printer-connect`), MCP server `bambu-lab_bambu` (14 tools + 2 SEP-1865 UI resources), custom agent `bambu-print-engineer`, slim always-on safety rule `rules/AGENTS.md` (`~2.7 KB`), and root `PreToolUse` hardware safety hook.
- **Parametric CAD, Blender & 10-Point Geometric / 6-Panel Visual QA**:
  - Multi-backend 3D generation (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`, headless `Blender`) plus `.stl` / `.step` / `.3mf` / `.obj` import, canonical manifold validation (`trimesh` + `manifold3d`), `> 45°` overhang analysis, and 6-panel orthographic QA rendering.
- **Automated Slicing & 10-Point `.gcode.3mf` Forensic Audit (`slice_sha256`)**:
  - Headless **Bambu Studio** / **OrcaSlicer** CLI slicing (with runtime priority overlay of locally installed `system/BBL` factory machine, process, and filament presets — preserving 1:1 factory `machine_start_gcode` poop-chute purge, nozzle wipe, `G29` mesh bed leveling, flow calibration, `machine_end_gcode`, and `LC_NUMERIC=C` decimal protection with zero AGPL file redistribution) plus a built-in planar FFF fallback slicer across 10 Bambu Lab models (`P2S` `N7` default, `X1C`, `X1`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, `H2D` / `H2D Pro`) and 8 `part_intent` archetypes (including `flexible_tpu` external-spool `ams_mapping2` protection).
  - Cryptographic `ForensicSliceReceipt` (`slice_sha256`) verifying printer model, build-plate & service-zone bounds, filament compatibility, active print-layer extrusion temperatures, flow throughput (`g/h`), leading-dot C++ `GCodeWriter` decimals (`E.26298`) & `G2`/`G3` arc toolpaths, MD5 integrity, and Bambu Studio `02.08+` metadata quirks.
- **Mandatory 3-Stage Graphical Human-in-the-Loop Approval (`EN / DE`)**:
  - Zero-CDN interactive HTML5 3D Build-Plate & Bambu-Studio-colored 3D G-code Layer Viewer (`Layer 1..N`, walls, green supports, cyan brim, red infill) and Pre-Flight Safety Cockpit (`STAGE 1 · 3D DESIGN GATE` before slicing, `STAGE 2 · SLICER & SAFETY GATE` before printing), backed by uncacheable `PreToolUse` `force_ask` hardware print confirmation (`pre_print_safety_hook.py`) and zero-delay emergency `stop`/`pause`.
- **Wi-Fi Direct Printing, RFC 2617 / H.264 Live Camera, Zero-Restart Vault & Stick-Less Export**:
  - Wireless `lan_direct` transport (`UDP SSDP :2021/:1990` + `/24` TLS `:8883` discovery, MQTT `:8883` telemetry including live `sdcard_present` USB/SD detection, Implicit FTPS `:990` upload with TLS 1.2 session reuse, timeout-bounded TLS `close_notify` preventing OpenSSL 3 `vsftpd` `426`, `/cache`, `MKD /cache`, and FTPS `/` root fallback, and **RFC 2617 Digest Auth + RFC 6184 1080p H.264 (`PT=96`) RTSPS `:322` / TLS `:6000` live camera snapshots**).
  - Zero-restart local `0600` Fernet Access Code Vault via masked native OS password dialog (`prompt_access_code_gui=True`) and `--set-access-code` CLI, automatic `mtime`-based hot-reload of `bambu_runtime.*` on live plugin upgrades, `offline_3mf` export with both `open_in_bambu_studio=True` (Linux & macOS) and official `bambu-connect://import-file` URL scheme (`bambu_connect_url` / `open_in_bambu_connect=True`), `local_bridge`, `cloud_readonly`, and full **Antigravity Mobile (Android & iOS) Remote Control** compatibility.
- **Bilingual Documentation (`EN / DE`), Zero-Telemetry Privacy Policy & 204-Test E2E Suite**:
  - Complete English & German documentation (`README`, `docs/USER_GUIDE`, `docs/de/`, `SECURITY`, `PRIVACY`, `CONTRIBUTING`, `THIRD_PARTY_NOTICES`) and offline unit, integration, and 4-tier 204-test opaque-box E2E verification.

### Known Limitations (v1.0.0)
- **Newer 2026 Multi-Nozzle / Toolchanger Models (`X2D`, `H2C`, `H3C`, `P3C`):** Not yet registered in `fleet_registry.py` for direct `lan_direct` printing (notably `X2D` no longer uses classic FTPS upload and relies on Bambu's networking plugin). However, CAD / Blender → 10-point QA → *"Open directly in Bambu Studio"* (`offline_3mf`) works for any printer. `Bambu Lab P2S` is live hardware-verified; peer fleet models are verified against the loopback protocol harness, and dual-nozzle `H2D` mixed left/right nozzle diameters are not yet specialized.
- **Firmware & Storage Requirements for `lan_direct`:** All 10 supported fleet models require **LAN Only Mode + Developer Mode** enabled on the touchscreen (plus a **MicroSD card** on `X1`/`P1`/`A1` or a **FAT32 USB flash drive** on `P2S`/`H2`). Without Developer Mode (or in Cloud Mode), *"Open the finished sliced file directly in Bambu Studio"* (`offline_3mf`) works on every printer.
- **Operating Systems:** `v1.0.0` supports **Linux and macOS** (no Windows installer yet).
