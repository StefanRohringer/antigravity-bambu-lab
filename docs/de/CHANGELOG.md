# Versionshistorie (Changelog)

**Sprache:** **[🇬🇧 English](../../CHANGELOG.md)** | **🇩🇪 Deutsch**

Alle wesentlichen Änderungen an **3D Print Studio for Bambu Lab (`bambu-lab`)** werden in dieser Datei nach **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) und **[Keep a Changelog](https://keepachangelog.com/)** dokumentiert.

---

## [1.0.0] - 2026-12-29

### Hinzugefügt
- **Natives Google-Antigravity-Hardware-Plugin (`bambu-lab`, striktes `v1`-Schema)**:
  - Eigenständiges Plugin nach `https://antigravity.google/schemas/v1/plugin.json` (`0 errors, 0 warnings`) mit 3 On-Demand-Skills (`/bambu-design-to-print`, `/bambu-dfm-and-slicing`, `/bambu-printer-connect`), MCP-Server `bambu-lab_bambu` (14 Tools + 2 SEP-1865-UI-Ressourcen), Custom Agent `bambu-print-engineer`, schlanker Sicherheitsregel `rules/AGENTS.md` (`~2,7 KB`) und `PreToolUse`-Hardware-Safety-Hook.
- **Parametrisches CAD, Blender & 10-Punkte-Geometrie- / 6-Ansichten-QA**:
  - 3D-Modellierung über `build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD` und `Blender` sowie `.stl`- / `.step`- / `.3mf`- / `.obj`-Import, Manifold-Prüfung (`trimesh` + `manifold3d`), `> 45°`-Überhanganalyse und 6-Ansichten-Kontrollblatt.
- **Automatisches Slicing & 10-Punkte-`.gcode.3mf`-Forensik (`slice_sha256`)**:
  - Headless-Slicing über **Bambu Studio** / **OrcaSlicer** (mit vorrangiger Laufzeit-Übernahme der lokal installierten `system/BBL`-Werksprofile inkl. 1:1-Original-`machine_start_gcode` für Filament-Abpumpen/Spülen, Silikon-Düsenabstreifer, vollständige `G29`-Druckbettvermessung, Flusskalibrierung, `machine_end_gcode` und `LC_NUMERIC=C`-Dezimalschutz ohne AGPL-Dateiverteilung) sowie eingebauter planarer FFF-Fallback-Slicer für 10 Bambu-Lab-Modelle (`P2S` `N7` Standard, `X1C`, `X1`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, `H2D` / `H2D Pro`) und 8 `part_intent`-Archetypen (inkl. `flexible_tpu` mit `ams_mapping2`-Schutz für externe Spulen).
  - Kryptografisches `ForensicSliceReceipt` (`slice_sha256`) zur Prüfung von Druckermodell, Druckplatten- & Servicezonen-Grenzen, Filament, aktiven Schicht-Drucktemperaturen, Durchsatz (`g/h`), C++-`GCodeWriter`-Dezimalwerten ohne führende Null (`E.26298`) & `G2`/`G3`-Bogenbahnen sowie MD5-Integrität.
- **Zwingende grafische 3-Stufen-Freigabe durch den Menschen (`EN / DE`)**:
  - Interaktiver Zero-CDN-3D-Viewer (Bauteil + Bambu-Studio-farbige 3D-G-Code-Schichten `1..N` mit Wänden, grünen Stützen, türkisem Brim und rotem Infill) sowie Safety-Cockpit (`STUFE 1 · 3D-DESIGN-FREIGABE` vor dem Slicen, `STUFE 2 · SLICER- & SICHERHEITS-FREIGABE` vor dem Druck) und unumgehbarer `PreToolUse`-Systemdialog (`force_ask`) vor jedem Druckstart (Not-Stopp `stop`/`pause` jederzeit verzögerungsfrei).
- **WLAN-Direktdruck, RFC-2617-/H.264-Live-Kamera, Tresor ohne Neustart & Bambu-Studio-Übergabe**:
  - Drahtloser `lan_direct`-Modus (`UDP SSDP :2021/:1990` + `/24`-TLS-`:8883`-Erkennung, MQTT-`:8883`-Live-Telemetrie inkl. `sdcard_present`-USB/SD-Erkennung, Implicit-FTPS-`:990`-Upload mit `TLSv1.2`-Session-Reuse, Timeout-geschütztem TLS-`close_notify` gegen OpenSSL-3-`vsftpd`-`426`-Abbrüche, `/cache`, `MKD /cache` und FTPS-`/`-Root-Fallback sowie **RFC-2617-Digest-Auth + RFC-6184-1080p-H.264-Live-Kamerabilder auf RTSPS `:322` / TLS `:6000`**).
  - Lokaler `0600`-Fernet-Zugangscode-Tresor ohne App-Neustart über maskiertes System-Passwortfenster (`prompt_access_code_gui=True`) und `--set-access-code`, automatischer `mtime`-Hot-Reload von `bambu_runtime.*` bei Live-Plugin-Updates, `offline_3mf`-Export mit `open_in_bambu_studio=True` (Linux & macOS) sowie offiziellem `bambu-connect://import-file`-URL-Schema (`bambu_connect_url` / `open_in_bambu_connect=True`), `local_bridge`, `cloud_readonly` sowie volle **Antigravity Mobile (Android & iOS) Remote-Control**-Kompatibilität.
- **Zweisprachige Dokumentation (`EN / DE`), Zero-Telemetry-Datenschutz & 204-Tests-E2E-Suite**:
  - Vollständige Dokumentation auf Englisch und Deutsch (`README`, `docs/USER_GUIDE`, `docs/de/`, `SECURITY`, `PRIVACY`, `CONTRIBUTING`, `THIRD_PARTY_NOTICES`) sowie Unit-, Integrations- und 4-stufige Opaque-Box-E2E-Testsuite.

### Bekannte Grenzen (v1.0.0)
- **Neue Multi-Nozzle-/Toolchanger-Modelle (`X2D`, `H2C`, `H3C`, `P3C`):** Noch nicht in `fleet_registry.py` für direkten `lan_direct`-Druck hinterlegt (insbesondere nutzt der `X2D` kein klassisches FTPS mehr, sondern Bambus eigenes Netzwerk-Plugin). CAD / Blender → 10-Punkte-QA → *„Direkt in Bambu Studio öffnen“* (`offline_3mf`) funktioniert jedoch für jeden Drucker. Zudem ist der `Bambu Lab P2S` live auf echter Hardware verifiziert; die übrigen 9 Modelle sind per Loopback-Protokoll-Harness geprüft, und gemischte Düsendurchmesser links/rechts beim `H2D` sind noch nicht spezialisiert.
- **Firmware- & Speicher-Voraussetzungen für `lan_direct`:** Alle 10 unterstützten Modelle benötigen aktivierten **Nur-LAN-Modus + Entwicklermodus** (sowie MicroSD bei `X1`/`P1`/`A1` bzw. FAT32-USB-Stick bei `P2S`/`H2`). Ohne Entwicklermodus oder im Cloud-Modus läuft jederzeit der Weg *„Öffne die fertige Datei direkt in Bambu Studio“* (`offline_3mf`).
- **Betriebssysteme:** `v1.0.0` unterstützt **Linux und macOS** (noch kein Windows-Installer).
