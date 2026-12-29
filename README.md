# Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)

Dieses Repository entwickelt, paketiert und testet **`bambu-lab`** (`v0.1.0`) — ein eigenständiges natives **Antigravity-Hardware-Plugin** (Linux & macOS), das Text-Ideen im Chat durchgängig von CAD/Blender (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`, `Blender`) über 10-Punkte-Geometrie- & 6-Panel-QA, automatisches Slicing inkl. Stützen (`.gcode.3mf` + `slice_sha256`), interaktive 3D-Druckplattenvorschau & Live-WLAN-Kamera bis zum Direktdruck auf **Bambu Lab 3D-Druckern** führt (`lan_direct` über Heim-WLAN, `offline_3mf` für Bambu Studio, `local_bridge` für Remote-Chats, `cloud_readonly`).

Das vollständige Benutzerhandbuch mit **allen 12 kopierfertigen Beispiel-Prompts**, Flottenmatrix (`P2S`, `X1C`, `X1E`, `P1S`, `P1P`, `A1`, `A1 Mini`, `H2S`, `H2D`), Slicer-Archetypen und Fehlerbehebung findest du in **[`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md)**.

---

## Zwingende Menschliche Freigabe (Grafischer 3-Stufen-Workflow in der Antigravity App)

> [!CAUTION]
> **Kein Druck und kein Aufheizen startet jemals ohne mehrstufige menschliche Freigabe:**
> 1. **Freigabe 1 — Grafisches 3D-Design-Gate (VOR dem Slicen):** Nach dem Konstruieren per CAD oder Blender stoppt der Agent und zeigt dir den **interaktiven 3D-Viewer (`STAGE 1 · 3D DESIGN GATE`)** zum Drehen/Zoomen (inkl. `>45°`-Überhang-Anzeige & Stützen-Empfehlung) + 6-Ansichten-QA. Erst wenn du Form & Maße freigibst, wird geslict!
> 2. **Freigabe 2 — Grafisches Slicer-, Stützen- & Safety-Cockpit (VOR dem Druck):** Nach dem Slicen stoppt der Agent erneut und zeigt sowohl den **3D-G-Code-Layer-Viewer (`STAGE 2 · SLICED PLATE` mit Bambu-Studio-Farben für Außen-/Innenwand, grüne Stützen, türkisen Brim, Infill & interaktivem `Layer`-Schieberegler)** als auch das **Safety-Cockpit (`STAGE 2 · SLICER & SAFETY GATE`)** mit **Stützen (`ON/OFF`), Brim (`ON/OFF`), Profil, Maßen, Filament/AMS-Slot, Temperaturen, Gewicht, Druckzeit, Platten-Thumbnail und Live-Kamerabild**. Du kannst jederzeit Änderungen an Stützen/Infill verlangen — erst nach deiner Freigabe geht es zum Druckstart.
> 3. **Freigabe 3 — Unumgehbarer App-Dialog (`hooks.json` `PreToolUse` → `force_ask`):** [`pre_print_safety_hook.py`](plugins/bambu-lab/scripts/pre_print_safety_hook.py) prüft vor jedem `bambu_start_print` kryptografisch das `slice_sha256`-Zertifikat und die `.gcode.3mf` — manipuliert/ungeprüft wird hart blockiert (`deny`), gültig erzwingt selbst im Auto-/Turbo-Modus einen nicht cachebaren **Erlauben/Ablehnen**-Dialog in der Antigravity App (`force_ask`). Not-Stopp (`stop`, `pause`, `light_on`, `light_off`) läuft immer verzögerungsfrei (`allow`).

---

## 60-Sekunden-Schnellstart (Lokale Antigravity Desktop App — Linux & macOS)

1. **Plugin global installieren (`~/.gemini/config/plugins/bambu-lab`)**:
   ```bash
   # Schnelle Installation (Python-Pakete werden beim ersten Chat-Aufruf automatisch ohne App-Neustart eingerichtet):
   bash plugins/bambu-lab/scripts/install_global.sh --verify

   # Oder sofort inklusive Python-3D/CAD-Umgebung (~/.local/share/antigravity-bambu-lab/venv):
   bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
   ```
2. **Plugin in der Antigravity App freigeben & Drucker per WLAN koppeln**:
   - **Settings → General → Interface Layout → Software Engineering** → unter **Plugins → Installed** das Plugin **`bambu-lab`** prüfen/aktivieren.
   - Für drahtlosen Direktdruck & Live-Kamera über dein Heim-WLAN am Drucker-Touchscreen aktivieren *(kein Netzwerkkabel nötig — läuft komplett über WLAN!)*:
     - **Bambu Lab P2S / H2 / X1:** **Zahnrad (`Einstellungen`) → `Nur LAN` (`LAN Only`) → `Nur-LAN-Modus`: EIN** (+ **`Live-Ansicht`: EIN**) → darunter **`Entwicklermodus`: EIN**.
     - **A1 / A1 Mini:** **`Einstellungen` → Seite 3 → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN** · **P1S / P1P:** **`Einstellungen` → `WLAN` → `Nur LAN-Modus`: EIN → `Entwicklermodus`: EIN**.
   - Oder ohne Touchscreen-Umstellung im `offline_3mf`-Modus `.gcode.3mf` nach `druckdateien/` exportieren und lokal in **Bambu Studio** öffnen.

---

## Schnellstart-Beispiel-Prompts (alle 12 in [`plugins/bambu-lab/README.md`](plugins/bambu-lab/README.md))

- **WLAN-Drucker finden:** *"Finde meinen Bambu Lab Drucker im WLAN, prüfe seinen Status (Developer Mode, AMS-Filamentslots, Temperaturen) und verbinde ihn sicher!"*
- **CAD-Idee → Slicer (inkl. Stützen) → Freigabe:** *"Konstruiere eine Wandhalterung für Studio-Kopfhörer (48 mm Bügelbreite, zwei 4,5 mm Senklöcher), aktiviere automatisch Stützstrukturen bei Überhängen, zeige mir 3D-Vorschau und Sicherheitskarte und warte auf meine Freigabe vor dem Druck."*
- **Live-WLAN-Kamera im Chat:** *"Schalte die Bauraum-Beleuchtung ein, zeig mir ein aktuelles Live-Kamerabild vom Druckbett im Chat und nenne Schicht, Restzeit und Temperaturen."*
- **TPU-Testdruck (< 10 Min.):** *"Erstelle einen kleinen flexiblen TPU-Kabelring (< 10 Min.), slice ihn mit `flexible_tpu` über die externe Spule (nicht AMS!) und zeige mir erst Vorschau und Dauer zur Freigabe."*

---

## Repository-Struktur

```text
.
├── LICENSE                             # Open-Source MIT-Lizenz (Stefan Rohringer)
├── THIRD_PARTY_NOTICES.md              # Drittanbieter-Lizenzen & AGPL-3.0-Prozessgrenze
├── SECURITY.md                         # Hardware- & Credential-Sicherheitsrichtlinie
├── .agents/
│   └── plugins.json                    # Workspace-weite Auto-Erkennung des Plugins
├── plugins/
│   └── bambu-lab/                      # Eigenständiges Plugin-Paket (${PLUGIN_ROOT})
│       ├── plugin.json                 # Antigravity-v1-Manifest (hardware, MIT, Stefan Rohringer)
│       ├── mcp_config.json             # MCP stdio-Launcher (PYTHONDONTWRITEBYTECODE=1)
│       ├── hooks.json                  # Fail-closed Root-PreToolUse-Hardware-Safety-Hook
│       ├── README.md                   # Komplett-Handbuch mit 12 Beispiel-Prompts (DE/EN)
│       ├── THIRD_PARTY_NOTICES.md      # Paketierte Drittanbieter-Hinweise
│       ├── requirements.txt            # Fixierte CAD/OCCT/Mesh/Slicer/MCP-Abhängigkeiten
│       ├── LICENSE                     # MIT-Lizenz (Stefan Rohringer)
│       ├── assets/logo.svg             # Selbstständiges Vektor-Icon
│       ├── rules/AGENTS.md             # Sicherheits- & 3-Stufen-Freigaberegeln (< 24 KB)
│       ├── scripts/
│       │   ├── install_global.sh       # Linux/macOS-Installer (~/.gemini/config/plugins/bambu-lab)
│       │   ├── pre_print_safety_hook.py# Reiner Stdlib PreToolUse-Hook (deny / force_ask / allow)
│       │   ├── bambu_mcp_server.py     # Reiner Stdlib-Kaltstart MCP stdio + --cli Server (14 Tools)
│       │   └── bambu_runtime/          # CAD, Visual-QA, Profil-Flattener, Forensik, Transporte, UI
│       └── skills/
│           ├── bambu-design-to-print/  # Idee -> CAD/Blender -> QA -> Slice -> Freigabe -> Druck
│           ├── bambu-dfm-and-slicing/  # 56 Clean-Room-Profile + lokale Bambu-Studio-Profil-Erkennung
│           └── bambu-printer-connect/  # WLAN FTPS/MQTT, Air-Gap & bambu_local_bridge.py
├── pyproject.toml                      # Python-Abhängigkeits- & pytest-Konfiguration (MIT)
└── tests/
    ├── unit/                           # Unit-, Security- & Portabilitätstests (M1–M8)
    ├── integration/                    # MCP-stdio-, SEP-1865-UI- & Installer-Integrationstests
    └── e2e/                            # 4-stufige Opaque-Box-E2E-Suite & Loopback-P2S-Harness
```

### Architektur-Invarianten

1. **Unveränderliches, Bytecode-freies `${PLUGIN_ROOT}`:** Keine `__pycache__`, `.pyc`, Secrets oder Laufzeitdateien in `plugins/bambu-lab/` — alle veränderlichen Daten liegen in `${PLUGIN_DATA}` (`~/.local/share/antigravity-bambu-lab`).
2. **Reiner Stdlib-Kaltstart:** `bambu_mcp_server.py`, `pre_print_safety_hook.py` und `bambu_local_bridge.py` starten ohne vorinstallierte Wheels und delegieren automatisch an `${PLUGIN_DATA}/venv`.
3. **Zero-Leak-Secret-Vault:** Zugangsdaten werden über `<credential-card kind="raw_secret">` erfasst, `0600` Fernet-verschlüsselt abgelegt und in allen Ausgaben maskiert (`[REDACTED]`).
4. **Fail-Closed-Hardware-Gate:** Root-`hooks.json` blockiert ungeprüfte/manipulierte `.gcode.3mf`-Dateien (`deny`), erzwingt `force_ask` vor Heiz-/Bewegungsbefehlen und lässt Not-Befehle (`pause`, `stop`) sofort durch.

---

## Tests ausführen

```bash
# Unit-, Sicherheits-, Portabilitäts- & Integrationstests (ohne Bytecode)
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration

# Vollständige 4-stufige Opaque-Box-E2E-Suite
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py
```

## Lizenz & Sicherheit

- **Lizenz:** Open Source unter der **[MIT License](LICENSE)** — **Copyright (c) 2026 Stefan Rohringer** (siehe auch [`plugins/bambu-lab/LICENSE`](plugins/bambu-lab/LICENSE)).
- **Drittanbieter- & Bambu-Studio-Lizenzabgrenzung:** [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Hardware- & Credential-Sicherheitsrichtlinie:** [`SECURITY.md`](SECURITY.md).
