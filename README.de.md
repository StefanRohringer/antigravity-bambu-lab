# 3D Print Studio for Bambu Lab (`bambu-lab`)

**Version `1.0.0`** · **Lizenz: [MIT](LICENSE)** · **Autor: Stefan Rohringer** · **Plattform: Linux & macOS**  
**Sprache / Language:** **[🇬🇧 English](README.md)** | **🇩🇪 Deutsch**

![3D Print Studio for Bambu Lab](docs/assets/social-preview.jpg)

**3D Print Studio for Bambu Lab** (`bambu-lab`, `v1.0.0`) ist ein eigenständiges All-in-One-**Antigravity-Plugin** (App, CLI & IDE unter Linux & macOS), das Text-Ideen im Chat durchgängig von CAD/Blender (integriertes `build123d` & `CadQuery` sowie lokales `OpenSCAD`, `FreeCAD` oder `Blender`) über 10-Punkte-Geometrie- & 6-Panel-QA, automatisches Slicing mit lokalen **Bambu Studio / OrcaSlicer** 1:1-Werksprofilen (Stützen, Brim, Infill → `.gcode.3mf` + `slice_sha256`), interaktive 3D-G-Code-Schichtvorschau (`EN / DE`) & Live-WLAN-Kamera bis zur Druckübergabe an **Bambu Lab 3D-Drucker** führt (`lan_direct` direkt über Heim-WLAN, `offline_3mf` für Bambu Studio / Bambu Connect oder `local_bridge` für Remote-Chats).

- **Vollständiges Benutzerhandbuch (12 kopierfertige Beispiel-Prompts):** **[`docs/USER_GUIDE.de.md`](docs/USER_GUIDE.de.md)** ([English](docs/USER_GUIDE.md))
- **Versionshistorie & Changelog:** **[`docs/de/CHANGELOG.md`](docs/de/CHANGELOG.md)** ([English](CHANGELOG.md)) · **[`VERSION`](VERSION)**
- **Sicherheit, Datenschutz & Entwicklung:** **[`docs/de/SECURITY.md`](docs/de/SECURITY.md)** ([English](SECURITY.md)) · **[`docs/de/PRIVACY.md`](docs/de/PRIVACY.md)** ([English](PRIVACY.md)) · **[`docs/de/CONTRIBUTING.md`](docs/de/CONTRIBUTING.md)** ([English](CONTRIBUTING.md))

---

## Zwingende Menschliche Freigabe (Grafischer 3-Stufen-Workflow in der Antigravity App)

> [!CAUTION]
> **Kein Druck und kein Aufheizen startet jemals ohne mehrstufige menschliche Freigabe:**
> 1. **Freigabe 1 — Grafisches 3D-Design-Gate (VOR dem Slicen):** Nach dem Konstruieren per CAD oder Blender stoppt der Agent und zeigt dir den **interaktiven 3D-Viewer (`STUFE 1 · 3D-DESIGN-FREIGABE`, live umschaltbar `EN / DE`)** zum Drehen/Zoomen (inkl. `>45°`-Überhang-Anzeige & Stützen-Empfehlung) + 6-Ansichten-QA. Erst wenn du Form & Maße freigibst, wird geslicet!
> 2. **Freigabe 2 — Grafisches Slicer-, Stützen- & Safety-Cockpit (VOR dem Druck):** Nach dem Slicen stoppt der Agent erneut und zeigt sowohl den **3D-G-Code-Layer-Viewer (`STUFE 2 · GESLICETE PLATTE` in Bambu-Studio-Farben für Wände, grüne Stützen, türkisen Brim, Infill & `Schicht 1..N`-Regler)** als auch das **Safety-Cockpit (`STUFE 2 · SLICER- & SICHERHEITS-FREIGABE`, `EN / DE`)** mit **Stützen (`EIN/AUS`), Brim (`EIN/AUS`), Profil, Maßen, Filament/AMS-Slot, Temperaturen, Gewicht, Druckzeit, Platten-Thumbnail und Live-Kamerabild**.
> 3. **Freigabe 3 — Unumgehbarer App-Dialog (`hooks.json` `PreToolUse` → `force_ask`):** [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) prüft vor jedem `bambu_start_print` kryptografisch das `slice_sha256`-Zertifikat und die `.gcode.3mf` — manipuliert/ungeprüft wird hart blockiert (`deny`), gültig erzwingt selbst im Auto-/Turbo-Modus einen nicht cachebaren **Erlauben / Ablehnen**-Dialog in der Antigravity App (`force_ask`). Not-Stopp (`stop`, `pause`, `light_on`, `light_off`) läuft immer verzögerungsfrei (`allow`).

---

## 60-Sekunden-Schnellstart (Linux & macOS)

1. **Plugin in die Antigravity Desktop App installieren (`~/.gemini/config/plugins/bambu-lab`)**:
   ```bash
   bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
   ```
   *(Optional mit installierter `antigravity-cli`: `agy plugin validate --strict ./plugins/bambu-lab && agy plugin install ./plugins/bambu-lab`.)*
2. **Plugin in der Antigravity App öffnen & Drucker per WLAN koppeln**:
   - **Settings → General → Interface Layout → Software Engineering** → **Plugins → Installed → 3D Print Studio for Bambu Lab (`1.0.0`)**.
   - Für drahtlosen Direktdruck & Live-Kamera über dein Heim-WLAN am Drucker-Touchscreen aktivieren *(kein Netzwerkkabel nötig — läuft komplett über WLAN!)*:
     - **Bambu Lab P2S / H2 / X1:** **Zahnrad (`Einstellungen`) → `Nur LAN` (`LAN Only`) → `Nur-LAN-Modus`: EIN** (+ **`LAN-Modus-Liveansicht`: EIN** unter `Nur LAN` oder `Allgemein`) → **`Entwicklermodus`: EIN** + Speichermedium (**FAT32-USB-Stick** im P2S/H2-USB-Port — in 5 Sek. formatieren unter **`Einstellungen → USB-Speicher → Externen Speicher formatieren`**; **MicroSD-Karte** beim X1; live geprüft via `sdcard_present: true`). *Ohne USB-Stick oder im Cloud-Modus einfach auf Deutsch im Chat schreiben: „Öffne mir die fertig geslicete Datei jetzt direkt in Bambu Studio!“ (kein Code nötig — der Agent setzt intern `open_in_bambu_studio=True` bzw. `bambu-connect://import-file`).*
     - **A1 / A1 Mini:** **`Einstellungen` → Seite 3 → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN** · **P1S / P1P:** **`Einstellungen` → `WLAN` → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN**.
   - **Geschützter 8-stelliger Zugangscode OHNE App-Neustart & ohne Karten-Kollision:** `bambu_configure_printer(..., prompt_access_code_gui=True)` öffnet ein maskiertes System-Passwortfenster (`zenity` / `kdialog` / `osascript` / `tkinter` / `127.0.0.1`-Tresor) und verschlüsselt direkt nach `~/.gemini/antigravity/plugin_data/bambu-lab/secrets/` (`0600` Fernet) — **sofort im laufenden Chat aktiv, ohne Antigravity-Neustart und beliebig oft rotierbar** (Terminal-Alternative: `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`).
   - **Antigravity Mobile (Android & iOS) über Remote Control:** Kopple deine lokale Antigravity Desktop App oder `agy --hub` per **Remote Control**, um vom Smartphone aus Bauteile zu entwerfen, die interaktive 3D-G-Code-Schichtvorschau + 1080p-Live-Kamera zu prüfen und Stufe-3-Druckstarts (`force_ask`) bequem per Push-Benachrichtigung (*Needs you*) freizugeben.

---

## Schnellstart-Beispiel-Prompts (alle 12 in [`docs/USER_GUIDE.de.md`](docs/USER_GUIDE.de.md))

- **WLAN-Drucker finden:** *"Finde meinen Bambu Lab Drucker im WLAN, prüfe seinen Status (Developer Mode, AMS-Filamentslots, Temperaturen) und verbinde ihn sicher!"*
- **CAD-Idee → Slicer (inkl. Stützen) → Freigabe:** *"Konstruiere eine Wandhalterung für Studio-Kopfhörer (48 mm Bügelbreite, zwei 4,5 mm Senklöcher), aktiviere automatisch Stützstrukturen bei Überhängen, zeige mir 3D-Vorschau und Sicherheitskarte und warte auf meine Freigabe vor dem Druck."*
- **Live-WLAN-Kamera im Chat:** *"Schalte die Bauraum-Beleuchtung ein, zeig mir ein aktuelles Live-Kamerabild vom Druckbett im Chat und nenne Schicht, Restzeit und Temperaturen."*
- **TPU-Dichtung (< 10 Min.):** *"Konstruiere eine kleine Flachdichtung aus TPU (24 mm außen, 16 mm innen, 2,4 mm dick), stoppe bei Stufe 1 für meine Design-Freigabe und slice danach mit `flexible_tpu` für die externe Spule."*
- **Direkt in Bambu Studio auf dem Desktop öffnen (2 Wege im Chat, ganz ohne Code):**
  - *Spontan bei Stufe 2 (nach dem Slicen statt „Druck starten“):* *"Öffne mir die fertig geslicete Datei jetzt direkt in Bambu Studio!"*
  - *Oder direkt von Anfang an im Prompt:* *"Konstruiere … , slice es für meinen Bambu Lab P2S und öffne die fertige Druckplatte danach in Bambu Studio!"*

---

## Kompatibilität & Grenzen (v1.0.0)

`v1.0.0` unterstützt **10 Bambu Lab Modelle** (`P2S` live auf echter Hardware verifiziert; `X1C`, `X1`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S` und `H2D` / `H2D Pro` gegen den Loopback-Protokoll-Harness geprüft). Vollständige Übersicht in **[`docs/USER_GUIDE.de.md` §5](docs/USER_GUIDE.de.md#5-unterstützte-bambu-lab-flotte-grenzen--8-slicer-archetypen)**:

- **Ganz neue 2026er Multi-Nozzle-/Toolchanger-Modelle (`X2D`, `H2C`, `H3C`, `P3C`):** Aktuell noch nicht in `fleet_registry.py` für direkten `lan_direct`-Druck eingetragen (insbesondere nutzt der `X2D` kein klassisches FTPS mehr, sondern Bambus eigenes Netzwerk-Plugin). CAD / Blender → 10-Punkte-QA → *„Direkt in Bambu Studio öffnen“* (`offline_3mf`) funktioniert aber für jeden Drucker. Gemischte Düsendurchmesser links/rechts beim Dual-Nozzle-`H2D` sind noch nicht spezialisiert.
- **Firmware- & Speicher-Voraussetzungen für `lan_direct`:** Alle 10 unterstützten Modelle benötigen aktivierten **Nur-LAN-Modus + Entwicklermodus** (plus **MicroSD** bei `X1`/`P1`/`A1` bzw. **FAT32-USB-Stick** bei `P2S`/`H2`). Ohne Entwicklermodus funktioniert bei jedem Drucker jederzeit *„Öffne die fertige Datei direkt in Bambu Studio“* (`offline_3mf`).
- **Betriebssystem:** `v1.0.0` unterstützt **Linux und macOS** (noch kein Windows-Installer).

---

## Repository-Struktur

```text
.
├── VERSION                              # Kanonische SemVer-Versionsnummer (1.0.0)
├── README.md / README.de.md             # Projekt-Übersicht (English / Deutsch)
├── CHANGELOG.md                         # Release-Historie (English)
├── CONTRIBUTING.md                      # Entwicklungs- & Release-Leitfaden (English)
├── SECURITY.md                          # Hardware- & Credential-Sicherheitsrichtlinie (English)
├── PRIVACY.md                           # Local-First-Datenschutzerklärung ohne Telemetrie (English)
├── LICENSE / THIRD_PARTY_NOTICES.md     # MIT-Lizenz (Stefan Rohringer) & SPDX-Hinweise
├── pyproject.toml                       # Projekt-Metadaten (v1.0.0, MIT) & pytest-Konfiguration
├── .agents/plugins.json                 # Workspace-Auto-Erkennung
├── docs/
│   ├── assets/social-preview.jpg        # Projekt-Banner & Social-Preview-Grafik
│   ├── USER_GUIDE.md                    # Komplett-Handbuch auf Englisch (12 Prompts)
│   ├── USER_GUIDE.de.md                 # Komplett-Handbuch auf Deutsch (12 Prompts)
│   └── de/                              # Deutsche Begleitdokumente (CHANGELOG, CONTRIBUTING, SECURITY, PRIVACY)
├── examples/
│   └── druckdateien/                    # Clean-Room-Beispiel-Export (.gcode.3mf & .stl)
├── scripts/
│   └── validate_plugin.py               # Strikter Offline-Plugin-Validator (Repo-Tool)
├── plugins/
│   └── bambu-lab/                       # Installierbares Antigravity-Plugin (${PLUGIN_ROOT})
│       ├── plugin.json                  # Striktes Antigravity-v1-Manifest (MIT, v1.0.0)
│       ├── README.md                    # Kompakte App-Overview-Karte (~4,0 KB)
│       ├── LICENSE                      # MIT-Lizenz (Stefan Rohringer)
│       ├── mcp_config.json              # Zero-Bytecode MCP stdio-Launcher (bambu-lab_bambu)
│       ├── hooks.json                   # Relativer Root-PreToolUse-Hardware-Safety-Hook
│       ├── assets/logo.svg              # 128x128 SVG-Icon (~10 % transparenter Rand)
│       ├── agents/bambu-print-engineer.md # Fokussierter 3D-CAD- & Bambu-Slicer-Agent
│       ├── rules/AGENTS.md              # Schlanke (~2,7 KB) Sicherheits- & Credential-Regeln
│       ├── scripts/                     # MCP-Server, Safety-Hook, Installer & bambu_runtime/
│       └── skills/                      # 3 On-Demand-Skills (design-to-print, dfm-slicing, connect)
└── tests/                               # Unit-, Integrations- & 204-Tests-E2E-Suite
```

---

## Validierung, Tests & Versionsprüfung ausführen

```bash
# Striktes Antigravity-v1-Plugin-Schema & sauberes Root-Layout offline prüfen
python3 -B scripts/validate_plugin.py --strict plugins/bambu-lab

# Versionsnummern von Installer & MCP-Server prüfen
bash plugins/bambu-lab/scripts/install_global.sh --version
python3 -B plugins/bambu-lab/scripts/bambu_mcp_server.py --version

# Unit-, Sicherheits-, Portabilitäts- & Integrationstests (ohne Bytecode)
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration

# Vollständige 4-stufige Opaque-Box-E2E-Suite (204 Tests) prüfen & starten
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py
```

## Lizenz, Datenschutz & Markenhinweis

- **Lizenz:** Open Source unter der **[MIT License](LICENSE)** — **Copyright (c) 2026 Stefan Rohringer** (siehe auch [`plugins/bambu-lab/LICENSE`](plugins/bambu-lab/LICENSE)).
- **Drittanbieter- & Bambu-Studio-Lizenzabgrenzung (`AGPL-3.0`-Prozessgrenze):** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Hardware-Sicherheit & Zero-Telemetry-Datenschutz (EN / DE):** [`docs/de/SECURITY.md`](docs/de/SECURITY.md) ([EN](SECURITY.md)) · [`docs/de/PRIVACY.md`](docs/de/PRIVACY.md) ([EN](PRIVACY.md)).
- **Markenhinweis (§ 23 MarkenG):** *Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *Bambu Connect*, *AMS* sowie die Druckermodellbezeichnungen (*P2S*, *X1C*, *P1S*, *A1*, *H2D* usw.) sind Marken der **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**. *3D Print Studio for Bambu Lab* ist ein unabhängiges Open-Source-Projekt und steht in keiner geschäftlichen Verbindung zu Bambu Lab.
