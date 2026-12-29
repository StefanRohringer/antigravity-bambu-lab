# Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)

**Version `1.1.0`** · **Lizenz: [MIT](LICENSE)** · **Autor: Stefan Rohringer** · **Plattform: Linux & macOS**  
**Sprache / Language:** **[🇬🇧 English](README.md)** | **🇩🇪 Deutsch**

Dieses Repository entwickelt, paketiert und testet **`bambu-lab`** (`v1.1.0`) — ein eigenständiges natives **Antigravity-Plugin** (App, CLI & IDE unter Linux & macOS), das Text-Ideen im Chat durchgängig von CAD/Blender (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`, `Blender`) über 10-Punkte-Geometrie- & 6-Panel-QA, automatisches Slicing inkl. Stützen (`.gcode.3mf` + `slice_sha256`), interaktive 3D-G-Code-Schichtvorschau (`EN / DE`) & Live-WLAN-Kamera bis zum Direktdruck auf **Bambu Lab 3D-Druckern** führt (`lan_direct` über Heim-WLAN, `offline_3mf` für Bambu Studio, `local_bridge` für Remote-Chats, `cloud_readonly`).

- **Vollständiges deutsches Plugin-Handbuch (12 kopierfertige Beispiel-Prompts):** **[`plugins/bambu-lab/README.de.md`](plugins/bambu-lab/README.de.md)** ([English](plugins/bambu-lab/README.md))
- **Versionshistorie & Changelog:** **[`CHANGELOG.de.md`](CHANGELOG.de.md)** ([English](CHANGELOG.md)) · **[`VERSION`](VERSION)**
- **Sicherheit & Entwicklung:** **[`SECURITY.de.md`](SECURITY.de.md)** ([English](SECURITY.md)) · **[`CONTRIBUTING.de.md`](CONTRIBUTING.de.md)** ([English](CONTRIBUTING.md))

---

## Zwingende Menschliche Freigabe (Grafischer 3-Stufen-Workflow in der Antigravity App)

> [!CAUTION]
> **Kein Druck und kein Aufheizen startet jemals ohne mehrstufige menschliche Freigabe:**
> 1. **Freigabe 1 — Grafisches 3D-Design-Gate (VOR dem Slicen):** Nach dem Konstruieren per CAD oder Blender stoppt der Agent und zeigt dir den **interaktiven 3D-Viewer (`STUFE 1 · 3D-DESIGN-FREIGABE`, live umschaltbar `EN / DE`)** zum Drehen/Zoomen (inkl. `>45°`-Überhang-Anzeige & Stützen-Empfehlung) + 6-Ansichten-QA. Erst wenn du Form & Maße freigibst, wird geslict!
> 2. **Freigabe 2 — Grafisches Slicer-, Stützen- & Safety-Cockpit (VOR dem Druck):** Nach dem Slicen stoppt der Agent erneut und zeigt sowohl den **3D-G-Code-Layer-Viewer (`STUFE 2 · GESLICTE PLATTE` in Bambu-Studio-Farben für Wände, grüne Stützen, türkisen Brim, Infill & `Schicht 1..N`-Regler)** als auch das **Safety-Cockpit (`STUFE 2 · SLICER- & SICHERHEITS-FREIGABE`, `EN / DE`)** mit **Stützen (`EIN/AUS`), Brim (`EIN/AUS`), Profil, Maßen, Filament/AMS-Slot, Temperaturen, Gewicht, Druckzeit, Platten-Thumbnail und Live-Kamerabild**.
> 3. **Freigabe 3 — Unumgehbarer App-Dialog (`hooks.json` `PreToolUse` → `force_ask`):** [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) prüft vor jedem `bambu_start_print` kryptografisch das `slice_sha256`-Zertifikat und die `.gcode.3mf` — manipuliert/ungeprüft wird hart blockiert (`deny`), gültig erzwingt selbst im Auto-/Turbo-Modus einen nicht cachebaren **Erlauben / Ablehnen**-Dialog in der Antigravity App (`force_ask`). Not-Stopp (`stop`, `pause`, `light_on`, `light_off`) läuft immer verzögerungsfrei (`allow`).

---

## 60-Sekunden-Schnellstart (Antigravity App, CLI & IDE — Linux & macOS)

1. **Plugin validieren & installieren (`agy plugin`-CLI oder Standalone-Installer)**:
   ```bash
   # Option A — Offizielle Antigravity CLI (prüft striktes v1-Schema, installiert Plugin & registrierte Agents):
   agy plugin validate --strict ./plugins/bambu-lab
   agy plugin install ./plugins/bambu-lab
   agy plugin list
   agy agents

   # Option B — Standalone-Installer (installiert nach ~/.gemini/config/plugins/bambu-lab inkl. optionaler Python-CAD/3D-Venv):
   bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
   ```
2. **Plugin in der Antigravity App öffnen & Drucker per WLAN koppeln**:
   - **Settings → General → Interface Layout → Software Engineering** → unter **Plugins → Installed** das Plugin **`Bambu Lab 3D Print Studio`** (`bambu-lab` `v1.1.0`) öffnen — dort sind jetzt alle 5 Reiter (**Overview**, **Skills**, **MCP**, **Agents** und **Rules**) gefüllt. Du kannst direkt einen der 3 Starter-Prompt-Chips anklicken, `/bambu-design-to-print` nutzen, den Agenten **`bambu-print-engineer`** wählen (`agy --agent bambu-print-engineer`) oder deine Idee einfach frei im Chat beschreiben.
   - Für drahtlosen Direktdruck & Live-Kamera über dein Heim-WLAN am Drucker-Touchscreen aktivieren *(kein Netzwerkkabel nötig — läuft komplett über WLAN!)*:
     - **Bambu Lab P2S / H2 / X1:** **Zahnrad (`Einstellungen`) → `Nur LAN` (`LAN Only`) → `Nur-LAN-Modus`: EIN** (+ **`Live-Ansicht`: EIN**) → darunter **`Entwicklermodus`: EIN**.
     - **A1 / A1 Mini:** **`Einstellungen` → Seite 3 → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN** · **P1S / P1P:** **`Einstellungen` → `WLAN` → `Nur LAN-Modus`: EIN → `Entwicklermodus`: EIN**.
   - **Geschützter 8-stelliger Zugangscode & jederzeitiger Code-Wechsel:** Gib den Code niemals als Chat-Text ein, sondern ausschließlich in das maskierte `<credential-card kind="raw_secret" env-var="BAMBU_LAN_ACCESS_CODE">`-Passwortfeld (`0600` Fernet-verschlüsselt unter `~/.local/share/antigravity-bambu-lab/secrets/`). Du kannst den Code am Bambu-Touchscreen jederzeit per Refresh-Icon neu würfeln — das Plugin übernimmt den neuen Code per Hot-Rotation oder `rotate_access_code=True` sofort, ohne deine IP oder Druckereinstellungen zu löschen.
   - Oder ohne Touchscreen-Umstellung im `offline_3mf`-Modus `.gcode.3mf` nach `druckdateien/` exportieren und lokal in **Bambu Studio** öffnen.

---

## Schnellstart-Beispiel-Prompts (alle 12 in [`plugins/bambu-lab/README.de.md`](plugins/bambu-lab/README.de.md))

- **WLAN-Drucker finden:** *"Finde meinen Bambu Lab Drucker im WLAN, prüfe seinen Status (Developer Mode, AMS-Filamentslots, Temperaturen) und verbinde ihn sicher!"*
- **CAD-Idee → Slicer (inkl. Stützen) → Freigabe:** *"Konstruiere eine Wandhalterung für Studio-Kopfhörer (48 mm Bügelbreite, zwei 4,5 mm Senklöcher), aktiviere automatisch Stützstrukturen bei Überhängen, zeige mir 3D-Vorschau und Sicherheitskarte und warte auf meine Freigabe vor dem Druck."*
- **Live-WLAN-Kamera im Chat:** *"Schalte die Bauraum-Beleuchtung ein, zeig mir ein aktuelles Live-Kamerabild vom Druckbett im Chat und nenne Schicht, Restzeit und Temperaturen."*
- **TPU-Testdruck (< 10 Min.):** *"Erstelle einen kleinen flexiblen TPU-Kabelring (< 10 Min.), slice ihn mit `flexible_tpu` über die externe Spule (nicht AMS!) und zeige mir erst Vorschau und Dauer zur Freigabe."*

---

## Repository-Struktur

```text
.
├── VERSION                             # Kanonische SemVer-Versionsnummer (1.1.0)
├── CHANGELOG.md / CHANGELOG.de.md      # Release-Historie (English / Deutsch)
├── CONTRIBUTING.md / CONTRIBUTING.de.md# Entwicklungs- & Release-Leitfaden (EN / DE)
├── LICENSE                             # Open-Source MIT-Lizenz (Stefan Rohringer)
├── THIRD_PARTY_NOTICES.md              # Drittanbieter-Lizenzen & AGPL-3.0-Prozessgrenze
├── SECURITY.md / SECURITY.de.md        # Hardware- & Credential-Sicherheitsrichtlinie (EN / DE)
├── README.md / README.de.md            # Hauptdokumentation (English / Deutsch)
├── .agents/
│   └── plugins.json                    # Workspace-weite Auto-Erkennung des Plugins
├── plugins/
│   └── bambu-lab/                      # Eigenständiges Plugin-Paket (${PLUGIN_ROOT})
│       ├── VERSION                     # Plugin-Versionsnummer (1.1.0)
│       ├── plugin.json                 # Striktes Antigravity-v1-Manifest (MIT, v1.1.0)
│       ├── mcp_config.json             # MCP stdio-Launcher (bambu-lab_bambu)
│       ├── hooks.json                  # Relativer Root-PreToolUse-Hardware-Safety-Hook
│       ├── README.md / README.de.md    # Komplett-Handbuch (12 Prompts, English / Deutsch)
│       ├── THIRD_PARTY_NOTICES.md      # Paketierte Drittanbieter-Hinweise
│       ├── requirements.txt            # Fixierte CAD/OCCT/Mesh/Slicer/MCP-Abhängigkeiten
│       ├── LICENSE                     # MIT-Lizenz (Stefan Rohringer)
│       ├── assets/logo.svg             # 128x128 SVG-Icon (~10 % transparenter Rand)
│       ├── agents/
│       │   ├── bambu-print-engineer.md # Primär-/Subagent für 3D-CAD & Bambu-Slicing
│       │   └── bambu-safety-auditor.md # Read-only 3MF- & Druckbarkeits-Sicherheitsprüfer
│       ├── rules/
│       │   ├── AGENTS.md               # Always-on Sicherheits- & 3-Stufen-Freigaberegeln
│       │   └── bambu-3d-files.md       # Glob-Regel (*.scad, *.step, *.stl, *.3mf, *.blend)
│       ├── scripts/
│       │   ├── validate_plugin.py      # Strikter Offline-Plugin-Validator (0755)
│       │   ├── install_global.sh       # Linux/macOS-Installer (--bootstrap, --verify, --version)
│       │   ├── pre_print_safety_hook.py# Reiner Stdlib PreToolUse-Hook (deny / force_ask / allow)
│       │   ├── bambu_mcp_server.py     # Reiner Stdlib-Kaltstart MCP stdio + --cli Server (14 Tools)
│       │   └── bambu_runtime/          # CAD, Visual-QA, Profil-Flattener, Forensik, Transporte, EN/DE-UI
│       └── skills/
│           ├── bambu-design-to-print/  # Idee -> CAD/Blender -> QA -> Slice -> Freigabe -> Druck
│           ├── bambu-dfm-and-slicing/  # 56 Clean-Room-Profile + lokale Bambu-Studio-Profil-Erkennung
│           └── bambu-printer-connect/  # WLAN FTPS/MQTT, Code-Rotation, Air-Gap & bambu_local_bridge.py
├── pyproject.toml                      # Projekt-Metadaten (v1.1.0, MIT) & pytest-Konfiguration
└── tests/
    ├── unit/                           # Unit-, Plugin-Schema-, Security- & Portabilitätstests
    ├── integration/                    # MCP-stdio-, SEP-1865-UI- (EN/DE) & Installer-Integrationstests
    └── e2e/                            # 4-stufige 204-Tests-E2E-Suite & Loopback-P2S-Harness
```

---

## Validierung, Tests & Versionsprüfung ausführen

```bash
# Striktes Antigravity-v1-Plugin-Schema & Marketplace-Checkliste offline prüfen
python3 -B plugins/bambu-lab/scripts/validate_plugin.py --strict plugins/bambu-lab

# Versionsnummern von Installer & MCP-Server prüfen
bash plugins/bambu-lab/scripts/install_global.sh --version
python3 -B plugins/bambu-lab/scripts/bambu_mcp_server.py --version

# Unit-, Sicherheits-, Portabilitäts- & Integrationstests (ohne Bytecode)
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration

# Vollständige 4-stufige Opaque-Box-E2E-Suite (204 Tests) prüfen & starten
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py
```

## Lizenz & Sicherheit

- **Lizenz:** Open Source unter der **[MIT License](LICENSE)** — **Copyright (c) 2026 Stefan Rohringer** (siehe auch [`plugins/bambu-lab/LICENSE`](plugins/bambu-lab/LICENSE)).
- **Drittanbieter- & Bambu-Studio-Lizenzabgrenzung (`AGPL-3.0`-Prozessgrenze):** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Hardware- & Credential-Sicherheitsrichtlinie (EN / DE):** [`SECURITY.md`](SECURITY.md).
