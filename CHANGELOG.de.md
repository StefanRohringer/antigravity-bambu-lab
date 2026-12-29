# Versionshistorie (Changelog)

**Sprache:** **[🇬🇧 English](CHANGELOG.md)** | **🇩🇪 Deutsch**

Alle wesentlichen Änderungen an **Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)** werden in dieser Datei nach **[Semantic Versioning 2.0.0](https://semver.org/)** (`MAJOR.MINOR.PATCH`) dokumentiert.

---

## [1.4.0] - 2026-12-29

### Hinzugefügt
- **RFC-2617-RTSP-Digest-Authentifizierung & P2S-1080p-H.264-Kamera-Dekodierung (`camera_client.py`)**:
  - [`camera_client.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/camera_client.py) unterstützt auf RTSPS (`:322`) jetzt sowohl `Basic` als auch **RFC 2617 / RFC 2069 `WWW-Authenticate: Digest`** (`MD5`, `MD5-sess`, `SHA-256`, mit und ohne `qop="auth"`), sodass Live555-basierte Bambu-Kameraserver (P2S / H2 / X1) nicht mehr mit `401 Unauthorized` abbrechen.
  - Vollständige **RFC-6184-H.264-Depaketierung (`PT=96`, Single NAL, `STAP-A`, `FU-A`)** direkt über den authentifizierten TLS-Socket (inkl. `rtsp://` -> `rtsps://` SDP-Korrektur gegen `:322`-301-Schleifen) mit netzwerkfreier `stdin`-Dekodierung über `ffmpeg` / `PyAV` (kein Zugriffscode in Prozessargumenten).
- **Direktstart in Bambu Studio ohne USB-Stick / im Cloud-Modus (`open_in_bambu_studio=True`)**:
  - Neues Flag `open_in_bambu_studio` in `bambu_export_offline_3mf` ([`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py), [`offline_and_outcomes.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/offline_and_outcomes.py)) öffnet die 10/10-geprüfte `.gcode.3mf` direkt in Bambu Studio auf dem Desktop (ideal für Drucke auf den internen P2S-eMMC-Speicher ohne USB-Stick oder bei aktivem Bambu Cloud / Bambu Handy).

### Behoben
- **Automatische `/cache`-Ordneranlage auf frischen P2S-USB-Sticks & exakte P2S-Menüpfade (`ftps_client.py`, `mqtt_client.py`)**:
  - [`ftps_client.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/ftps_client.py) legt `/cache` per `MKD /cache` automatisch an, wenn ein frisch formatierter FAT32/exFAT-USB-Stick am Bambu Lab P2S / H2 noch keinen `/cache`-Ordner besitzt, und nennt bei gesperrtem FTPS `:990` präzise beide P2S-Voraussetzungen (eingesteckter USB-Stick am P2S-USB-Port + exaktes Touchscreen-Menü **`Einstellungen → Nur LAN`** für *Nur-LAN-Modus*, *Entwicklermodus* und *Live-Ansicht*).
- **Datenschutzhinweise (`PRIVACY.md` / `PRIVACY.de.md`)**:
  - Zweisprachige Zero-Telemetry-Datenschutzerklärung ergänzt.

---

## [1.3.0] - 2026-12-29

### Hinzugefügt
- **Zugangscode-Eingabe & Code-Wechsel OHNE App-Neustart und OHNE `<credential-card>`-Kollision (`prompt_access_code_gui=True` & `--set-access-code`)**:
  - Neues Modul [`local_pairing.py`](plugins/bambu-lab/scripts/bambu_runtime/transports/local_pairing.py) und `prompt_access_code_gui=True` in `bambu_configure_printer`: Öffnet direkt aus dem laufenden MCP-Prozess ein maskiertes System-Passwortfenster (`zenity` / `kdialog` / `tkinter` unter Linux, `osascript` unter macOS oder ein einmaliges `127.0.0.1`-Browser-Formular) und speichert den 8-stelligen Bambu-Zugangscode sofort `0600`-Fernet-verschlüsselt in `${PLUGIN_DATA}/secrets/<printer_id>.access_code.enc` — **sofort im laufenden Chat wirksam, ohne Antigravity-Neustart und ohne Schlüsselkollision**.
  - Neue CLI-Helfer `--set-access-code` (unsichtbare Terminaleingabe) und `--sync-env-secrets` in [`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py) inklusive Multi-Env-Fallback und automatischer Beibehaltung von `printer_ip`, `ams_enabled` und `serial`.

### Behoben
- **Einheitliche Erkennung von Antigravitys nativem `${PLUGIN_DATA}`-Ordner (`~/.gemini/antigravity/plugin_data/bambu-lab`)**:
  - [`env_bootstrap.py`](plugins/bambu-lab/scripts/bambu_runtime/env_bootstrap.py), [`bambu_mcp_server.py`](plugins/bambu-lab/scripts/bambu_mcp_server.py) und [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) erkennen `~/.gemini/antigravity/plugin_data/bambu-lab` jetzt automatisch, sodass `--bootstrap`, CLI-Tresor-Befehle und der `PreToolUse`-Sicherheits-Hook exakt denselben Ordner nutzen wie der laufende Antigravity-MCP-Server.

---

## [1.2.0] - 2026-12-29

### Geändert
- **Radikal entschlackter Plugin-Ordner (`~83 %` weniger Text-/Metadaten & `~78 %` kleinerer Always-on-Kontext)**:
  - Die `28 KB` große In-Plugin-`README.md` wurde auf eine übersichtliche `~2,4 KB` **Overview-Karte** für die Antigravity App reduziert; die ausführlichen Handbücher mit allen 12 Beispiel-Prompts liegen jetzt sauber im Repository unter [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) und [`docs/USER_GUIDE.de.md`](docs/USER_GUIDE.de.md).
  - [`plugins/bambu-lab/rules/AGENTS.md`](plugins/bambu-lab/rules/AGENTS.md) von `10,9 KB` auf kompakte `~2,3 KB` gekürzt (`~78 %` weniger Kontext-Tokens in jedem Chat bei 100 % Erhalt aller Sicherheits- und Freigaberegeln).
  - Überflüssige Dateien im installierten Plugin-Root (`README.de.md`, `THIRD_PARTY_NOTICES.md`, `VERSION`, Root-`requirements.txt`), doppelte Agent-/Rule-Einträge sowie der `25 KB` Repo-Validator ([`scripts/validate_plugin.py`](scripts/validate_plugin.py)) wurden aus `~/.gemini/config/plugins/bambu-lab` entfernt.

---

## [1.1.0] - 2026-12-29

### Hinzugefügt
- **Vollständige Antigravity-Plugin-Spezifikation & Marketplace-Readiness (`agy plugin validate --strict`)**:
  - Gebündelte Custom Agents unter [`plugins/bambu-lab/agents/`](plugins/bambu-lab/agents/): [`bambu-print-engineer.md`](plugins/bambu-lab/agents/bambu-print-engineer.md) (`mainAgent: true`, `subagent: true`, direkt wählbar in der App oder via `agy --agent bambu-print-engineer`) sowie [`bambu-safety-auditor.md`](plugins/bambu-lab/agents/bambu-safety-auditor.md) (Read-only 3D-Mesh- & `.gcode.3mf`-Sicherheitsprüfer) für den **Agents**-Tab.
  - Dateibasierte Glob-Regel [`plugins/bambu-lab/rules/bambu-3d-files.md`](plugins/bambu-lab/rules/bambu-3d-files.md) (`trigger: glob`, kommagetrennter `globs`-String für `.scad`, `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.blend`, `.FCStd`) ergänzend zu [`rules/AGENTS.md`](plugins/bambu-lab/rules/AGENTS.md) für den **Rules**-Tab.
  - Skill-Referenz [`skills/bambu-design-to-print/references/approval-gates.md`](plugins/bambu-lab/skills/bambu-design-to-print/references/approval-gates.md) sowie `license`- und `compatibility`-Frontmatter in allen drei `SKILL.md`-Dateien.
  - Strikter Offline-Validator [`plugins/bambu-lab/scripts/validate_plugin.py`](plugins/bambu-lab/scripts/validate_plugin.py) (`--strict`, `--json`, `0755`), direkt integriert in `install_global.sh --verify`.

### Geändert
- **Strikte Konformität mit `https://antigravity.google/schemas/v1/plugin.json`**:
  - `"category": "hardware"` nach `"extensions": {"com.google.antigravity": {"category": "hardware"}}` verschoben (`additionalProperties: false` im offiziellen v1-Schema), `author.url`, `homepage` und `repository` ergänzt und `description` auf `148` Zeichen (`120–160` Marketplace-Empfehlung) optimiert.
  - `"enabled": true` ergänzt und [`plugins/bambu-lab/hooks.json`](plugins/bambu-lab/hooks.json) auf relativen `./scripts/pre_print_safety_hook.py`-Aufruf ohne literales `${PLUGIN_ROOT}` umgestellt.
  - [`plugins/bambu-lab/assets/logo.svg`](plugins/bambu-lab/assets/logo.svg) auf `~10 %` transparenten Außenabstand (`13 px` im `128 × 128`-Quadrat) mit Light-/Dark-Kontrastrand aktualisiert.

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
