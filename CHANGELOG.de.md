# Versionshistorie (Changelog)

**Sprache:** **[🇬🇧 English](CHANGELOG.md)** | **🇩🇪 Deutsch**

Alle wesentlichen Änderungen an **Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)** werden in dieser Datei nach **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) dokumentiert.

---

## [1.0.0] - 2026-12-29

### Hinzugefügt
- **Englischer Repository-Standard + vollständige deutsche Edition (`*.de.md`)**:
  - Durchgängig englische Primär-Dokumentation & Quelltexte ([`README.md`](README.md), [`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md), [`CHANGELOG.md`](CHANGELOG.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md)) sowie vollständige deutsche Gegenstücke ([`README.de.md`](README.de.md), [`plugins/bambu-lab/README.de.md`](plugins/bambu-lab/README.de.md), [`CHANGELOG.de.md`](CHANGELOG.de.md), [`CONTRIBUTING.de.md`](CONTRIBUTING.de.md), [`SECURITY.de.md`](SECURITY.de.md)).
  - Live-Sprachumschalter `EN / DE` (`#btn-lang`) sowie `language`-Parameter (`"en"` | `"de"`) in beiden grafischen UI-Widgets (`plate_viewer_3d` und `safety_approval_card`).
- **Geschützter 8-stelliger Bambu-Zugangscode & jederzeitiger Code-Wechsel am Drucker**:
  - `rotate_access_code=True` in `bambu_configure_printer` sowie automatische Hot-Rotation über alle 4 Live-WLAN-Operationen (`MQTT :8883`, `FTPS :990`, `RTSPS :322`, `TLS :6000`), sobald am Bambu-Touchscreen ein neuer Zugangscode generiert wird.
- **Lizenzsaubere Bambu-Studio-Funktionen unter MIT-Lizenz**:
  - Automatische Laufzeit-Erkennung lokal installierter Bambu-Studio-/OrcaSlicer-Profile (`discover_local_bambu_studio_profile_dirs`) ohne AGPL-Dateiverteilung.
  - Bambu-Studio-farbige 3D-G-Code-Werkzeugbahnen (Wände, grüne Stützen `#22c55e`, türkiser Brim `#06b6d4`, rotes Infill `#ef4444`) samt interaktivem `Schicht 1..N`-Schieberegler im 3D-Viewer.
- **Einheitliche SemVer-Versionierung (`1.0.0`)**:
  - Synchronisierte `VERSION`-Dateien, `plugin.json`, `pyproject.toml`, `bambu_runtime.__version__`, `plugin_version` in `bambu_setup_environment` sowie `-V` / `--version`-Flags in `install_global.sh` und `bambu_mcp_server.py`.

---

## [0.4.0] - 2026-12-29

- **Grafischer 3-Stufen-Freigabe-Workflow**: `STUFE 1 · 3D-DESIGN-FREIGABE` (vor dem Slicen) und `STUFE 2 · SLICER- & SICHERHEITS-FREIGABE` (Stützen, Brim, Profil, AMS, Temperaturen, Gewicht/Dauer, Thumbnail & Live-Kamera vor dem Druck) vor Stufe 3 (`PreToolUse` `force_ask`).

## [0.3.0] - 2026-12-29

- **Schnellstart der Laufzeit-Venv (`~2 ms`)**: Überspringt redundante `pip`/`uv`-Aufrufe, sobald alle 16 Python-Module in `${PLUGIN_DATA}/venv` vorhanden sind.

## [0.2.0] - 2026-12-29

- **WLAN-Auto-Discovery & automatische Seriennummer-Erkennung**: Dual-Port-SSDP (`:2021` + `:1990`), passiver `NOTIFY`-Listener, `/24`-TLS-`:8883`-Zertifikatsscan und automatische Seriennummer-Extraktion aus dem Bambu-TLS-Zertifikat.

## [0.1.0] - 2026-12-29

- **Erstveröffentlichung des nativen Antigravity-Hardware-Plugins**: 14 MCP-Tools (`stdio` + `--cli`), CAD/Blender-Pipeline, 10-Punkte-Druckbarkeits- & 6-Panel-QA, 3-stufiger BBL-Profil-Flattener (9 Druckermodelle, 8 Archetypen), 10-Punkte-`.gcode.3mf`-Forensik (`slice_sha256`), `0600`-Fernet-Tresor, `PreToolUse`-Safety-Hook und 204-Tests-E2E-Suite.
