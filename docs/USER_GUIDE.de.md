# 3D Print Studio for Bambu Lab — Natives Antigravity Plugin (`bambu-lab`)

**Version `1.0.0`** · **Lizenz: [MIT](../LICENSE)** · **Autor: Stefan Rohringer** · **Plattform: Linux & macOS**  
**Sprache:** **[🇬🇧 English](./USER_GUIDE.md)** | **🇩🇪 Deutsch**

`bambu-lab` (`v1.0.0`) ist ein eigenständiges All-in-One-Hardware-Plugin für **Google Antigravity** (App, CLI & IDE unter Linux & macOS). Du beschreibst per Text im Chat einfach deine Idee — das Plugin erstellt das 3D-Modell (parametrisches CAD oder Blender), prüft Geometrie und Überhänge, slicet vollautomatisch (inklusive Stützen, Brim, Infill und Druckprofilen) in eine forensisch geprüfte `.gcode.3mf`, zeigt dir die interaktive 3D-G-Code-Schichtvorschau (`EN / DE`) sowie ein Live-WLAN-Kamerabild im Chat und **sendet den Druck nach zwingender mehrstufiger menschlicher Freigabe direkt über dein WLAN an deinen Bambu Lab 3D-Drucker**.

> [!CAUTION]
> **Zwingende Menschliche Freigabe (Human-in-the-Loop Hardware-Sicherheit):**
> Ein 3D-Drucker bewegt Achsen und heizt Düse sowie Druckbett auf bis zu **320 °C / 120 °C**. Dieses Plugin startet **niemals** eigenständig einen Druck, heizt niemals ohne Bestätigung auf und speichert keine Klartext-Passwörter. Vor jedem physischen Druckstart greifen **vier unabhängige Sicherheitsschichten** — inklusive eines unumgehbaren nativen **Erlauben / Ablehnen**-Dialogs in der Antigravity App (`PreToolUse` → `force_ask`).

---

## Inhaltsverzeichnis

1. [Zwingende Menschliche Freigabe (Grafischer 3-Gate-Workflow)](#1-zwingende-menschliche-freigabe-grafischer-3-gate-workflow)
2. [Installation & WLAN-Einrichtung in 60 Sekunden (Linux & macOS)](#2-installation--wlan-einrichtung-in-60-sekunden-linux--macos)
3. [So funktioniert der Workflow: CAD → QA → Slicer (inkl. Stützen) → Drucker](#3-so-funktioniert-der-workflow-cad--qa--slicer-inkl-stützen--drucker)
4. [12 kopierfertige Beispiel-Prompts für den Chat](#4-12-kopierfertige-beispiel-prompts-für-den-chat)
5. [Unterstützte Bambu Lab Flotte, Grenzen & 8 Slicer-Archetypen](#5-unterstützte-bambu-lab-flotte-grenzen--8-slicer-archetypen)
6. [Verbindungsmodi, `${PLUGIN_DATA}`-Struktur & 14 MCP-Tools](#6-verbindungsmodi-plugin_data-struktur--14-mcp-tools)
7. [Fehlerbehebung, Saubere Deinstallation & Lizenz](#7-fehlerbehebung-saubere-deinstallation--lizenz)

---

## 1. Zwingende Menschliche Freigabe (Grafischer 3-Gate-Workflow)

Selbst wenn du in deinem ersten Prompt schreibst *„Konstruiere X, slice es und drucke es direkt!“*, erzwingt `bambu-lab` eine **mehrstufige grafische Freigabe durch den Menschen** in der Antigravity App:

```mermaid
flowchart LR
    A["1. CAD / Blender Modell\n+ Grafischer 3D-Viewer\n(STUFE 1 · 3D-DESIGN-FREIGABE)"] -->|"1. Freigabe Mensch\n(Form & Maße OK)"| B["2. Automatisches Slicen\n(Bambu Studio / Planar\n+ 10-Pkt .gcode.3mf Audit)"]
    B --> C["3. Grafisches Slicer-Cockpit\n(STUFE 2: 3D-G-Code-Schichten, Stützen,\nBrim, Temps, Zeit & Live-Cam)"]
    C -->|"2. Freigabe Mensch\n(Stützen & Settings OK)"| D["4. Antigravity Systemdialog\n(PreToolUse Hook: force_ask)"]
    D -->|"3. Klick auf Erlauben"| E["WLAN-Druckstart\n(FTPS :990 + MQTT :8883)"]
```

| Schutz- & Freigabestufe | Was du grafisch in der Antigravity App siehst & bestätigst | Durchgesetzt durch |
| :--- | :--- | :--- |
| **Vorbereitung: Plugin- & Secret-Hoheit** | **Du** aktivierst das Plugin in der Antigravity App (*Settings → Plugins*) und gibst deinen 8-stelligen **LAN Access Code** im maskierten System-Passwortfenster ein (`bambu_configure_printer(..., prompt_access_code_gui=True)` / `--set-access-code` lokal ohne App-Neustart bzw. `<credential-card kind="raw_secret">` in Remote-/Headless-Umgebungen — `0600` Fernet-verschlüsselt in `${PLUGIN_DATA}/secrets/`, niemals im Klartext). | [`plugin.json`](../plugins/bambu-lab/plugin.json), [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md), [`secret_store.py`](../plugins/bambu-lab/scripts/bambu_runtime/secret_store.py) |
| **Freigabe 1: Grafisches 3D-Design-Gate (VOR dem Slicen)** | Nach dem Konstruieren in CAD (`build123d` / `OpenSCAD` / `FreeCAD`) oder `Blender` stoppt der Agent und zeigt dir den **interaktiven 3D-Viewer (`STUFE 1 · 3D-DESIGN-FREIGABE`, live umschaltbar `EN / DE`)** zum Drehen/Zoomen (inkl. roter `>45°`-Überhang-Anzeige und `Stützen / Brim`-Empfehlung) sowie das 6-Ansichten-QA-Blatt. Erst nach deiner Design-Freigabe wird geslicet! | [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md) §3, [`plate_viewer.py`](../plugins/bambu-lab/scripts/bambu_runtime/ui_templates/plate_viewer.py) |
| **Freigabe 2: Grafisches Slicer-, Stützen- & Safety-Gate (VOR dem Druck)** | Nach dem Slicen stoppt der Agent erneut und zeigt den **Bambu-Studio-farbigen 3D-G-Code-Layer-Viewer (`STUFE 2 · GESLICETE PLATTE` mit Wänden, grünen Stützen, türkisem Brim, rotem Infill & `Schicht 1..N`-Regler)** sowie das **Safety-Cockpit (`STUFE 2 · SLICER- & SICHERHEITS-FREIGABE`, `EN / DE`)**: **Stützen (`EIN/AUS`)**, **Brim (`EIN/AUS`)**, **Profil**, **Maße**, **Filament/AMS-Slot**, **Temperaturen**, **Gewicht & Druckzeit**, **Platten-Thumbnail** und **Live-Kamerabild**. | [`rules/AGENTS.md`](../plugins/bambu-lab/rules/AGENTS.md) §3, [`safety_card.py`](../plugins/bambu-lab/scripts/bambu_runtime/ui_templates/safety_card.py) |
| **Freigabe 3: Unumgehbarer App-Dialog (`force_ask`)** | Erst nach deiner ausdrücklichen Freigabe von Stufe 2 ruft der Agent `bambu_start_print(..., human_confirmed=True)` auf. Der Root-`PreToolUse`-Hook prüft kryptografisch `${PLUGIN_DATA}/receipts/<slice_sha256>.json` + `.gcode.3mf`: **manipuliert / ungeprüft → `deny`**; **gültig → `force_ask` (nativer Erlauben/Ablehnen-Systemdialog in der Antigravity App — selbst im Auto-/Turbo-Modus!)**. | [`hooks.json`](../plugins/bambu-lab/hooks.json), [`pre_print_safety_hook.py`](../plugins/bambu-lab/scripts/pre_print_safety_hook.py) |
| **Not-Stopp jederzeit sofort (`allow`)** | Sicherheits- und Lichtbefehle ohne Heiz-/Bewegungsrisiko (`stop`, `pause`, `light_on`, `light_off`) werden sofort ohne Rückfrage-Verzögerung ausgeführt. | [`pre_print_safety_hook.py`](../plugins/bambu-lab/scripts/pre_print_safety_hook.py) |

---

## 2. Installation & WLAN-Einrichtung in 60 Sekunden (Linux & macOS)

### Voraussetzungen

- **Python**: `3.10–3.13` (`3.12` empfohlen). Alle drei Einstiegspunkte (`bambu_mcp_server.py`, `pre_print_safety_hook.py`, `bambu_local_bridge.py`) starten **ohne vorinstallierte Drittanbieter-Pakete** auf reinem Standard-Python.
  - **macOS (Apple CLT Python 3.9)**: Wenn `uv` installiert ist (`/opt/homebrew/bin/uv`, `/usr/local/bin/uv`, `~/.local/bin/uv`), legt `bambu_setup_environment(install_missing_python_deps=True)` automatisch eine Python-`3.12`-Venv in `${PLUGIN_DATA}/venv` an.
- **Optionale Zusatzprogramme** *(automatisch erkannt in `PATH`, `${PLUGIN_DATA}/bin/`, macOS `/Applications/*.app` & `~/Applications/*.app`, Homebrew, Linux Flatpak, Snap & `~/Applications/*.AppImage`)*:
  - **Slicer & Übergabe**: **Bambu Studio** `02.08+` / `02.09+` oder **OrcaSlicer** (sowie optional **Bambu Connect** ab macOS 13+; ohne externen Slicer übernimmt der eingebaute planare FFF-Slicer direkt).
  - **CAD & 3D**: `build123d` & `cadquery` (automatisch in `${PLUGIN_DATA}/venv`), optional `openscad`, `freecadcmd` / `FreeCAD.app` und `blender` (`4.x` / `5.x`).
  - **Kamera-H.264-Dekodierung (`RTSPS :322`)**: Optional `ffmpeg` (`brew install ffmpeg` / `sudo apt install ffmpeg`, aufgerufen als netzwerkfreie `stdin`/`stdout`-Pipe; optional Host-`PyAV`-Fallback) für 1080p-H.264-RTSPS-Streams auf P2S/X1/H2 (RFC-2435-JPEG-RTSPS und TLS `:6000` benötigen keine Zusatztools).

### Schritt 1 — Plugin validieren & global installieren (~15 Sekunden)

```bash
# Option A — Offizielle Antigravity CLI:
agy plugin validate --strict ./plugins/bambu-lab
agy plugin install ./plugins/bambu-lab
agy plugin list
agy agents

# Option B — Standalone-Installer (kopiert nach ~/.gemini/config/plugins/bambu-lab inkl. optionaler Python-3D/CAD-Venv):
bash plugins/bambu-lab/scripts/install_global.sh --verify
bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
```

Unterstützte Installer-Flags: `--target-dir <ordner>` (Standard: `~/.gemini/config/plugins/bambu-lab`), `--data-dir <ordner>` (Standard: `~/.gemini/antigravity/plugin_data/bambu-lab` in der Antigravity Desktop App bzw. `~/.local/share/antigravity-bambu-lab` standalone), `--bootstrap` / `--bootstrap-venv`, `--verify` (inkl. striktem `v1`-Schema-Validator [`scripts/validate_plugin.py`](../scripts/validate_plugin.py)), `--dry-run`, `-V` / `--version` (`bambu-lab 1.0.0`).

### Schritt 2 — Plugin in der Antigravity App oder CLI nutzen

1. Öffne **Settings → General → Interface Layout** und wähle **Software Engineering**.
2. Öffne **Plugins → Installed → 3D Print Studio for Bambu Lab** (`bambu-lab` `v1.0.0`) — dort sind alle 5 Reiter vollständig ausgestattet:
   - **Overview**: 3 anklickbare Starter-Prompt-Chips und die Marketplace-`README.md`.
   - **Skills**: `/bambu-design-to-print`, `/bambu-dfm-and-slicing` und `/bambu-printer-connect` (automatisch aus natürlicher Sprache oder direkt per `/<skill-name>`).
   - **MCP**: `bambu-lab_bambu` (`14` Tools + `2` interaktive `EN / DE` SEP-1865 UI-Ressourcen).
   - **Agents**: `bambu-print-engineer` (direkt wählbarer Hauptagent oder via `agy --agent bambu-print-engineer` sowie Subagent).
   - **Rules**: `AGENTS.md` (schlanke `~2,7 KB` Always-on Hardware- & Credential-Schutzregeln).

### Schritt 3 — Bambu Lab Drucker für drahtlosen WLAN-Zugriff vorbereiten

> [!NOTE]
> **Kein Netzwerkkabel nötig!** Bambus *„Nur LAN“ / „LAN Only Mode“* läuft komplett über dein **Heim-WLAN** (direkt zwischen PC und Drucker ohne Umweg über die Bambu-Cloud).

- **Für vollautomatischen Direktdruck + 1080p-Live-Kamera über WLAN (`lan_direct`):**
  1. **Touchscreen-Einstellungen:**
     - **Bambu Lab P2S / H2-Serie / X1-Serie:** **Zahnrad (`Einstellungen`) → `Nur LAN` (`LAN Only`)** → **`Nur-LAN-Modus`: EIN** (+ **`Live-Ansicht`: EIN** für die `:322`-RTSPS-Live-Kamera) → darunter **`Entwicklermodus`: EIN**.
     - **A1 / A1 Mini:** **`Einstellungen` → Seite 3 → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN**.
     - **P1S / P1P:** **`Einstellungen` → `WLAN` → `Nur-LAN-Modus`: EIN → nach unten scrollen → `Entwicklermodus`: EIN**.
  2. **USB-Stick & `FAT32`-Formatierung am Bambu Lab P2S / H2 (`:990` FTPS):**
     - Am **P2S / H2** schreibt FTPS `:990` ausschließlich auf einen eingesteckten **`FAT32`-USB-Stick** im USB-Port des Druckers (MicroSD bei X1/P1/A1). `bambu_get_printer_state` prüft live `sdcard_present: true/false`.
     - Jeden USB-Stick (`< 2 TB`) kannst du direkt am P2S-Touchscreen in 5 Sekunden passend formatieren: **`Einstellungen → USB-Speicher → Externen Speicher formatieren`**.
- **Wie dein 8-stelliger Zugangscode ohne App-Neustart geschützt wird & jederzeit geändert werden kann:**
  1. **Kein Klartext im Chat & kein App-Neustart (`prompt_access_code_gui=True`):** Du tippst den Code **niemals** in den Chat. `bambu_configure_printer(..., prompt_access_code_gui=True)` öffnet ein maskiertes System-Passwortfenster (`zenity` / `kdialog` / `tkinter` unter Linux, `osascript` unter macOS oder `127.0.0.1`-Tresor) — alternativ im Terminal: `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`.
  2. **Verschlüsselter lokaler Tresor (`0600` Fernet):** Lokal verschlüsselt unter `~/.gemini/antigravity/plugin_data/bambu-lab/secrets/` (`[REDACTED]` in allen Ausgaben) und **sofort im laufenden Chat wirksam**.
  3. **Code jederzeit am Bambu-Drucker ändern / sperren:** Tippe am Touchscreen neben dem Zugangscode auf **Aktualisieren (`Refresh`)** — `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` aktualisiert den Tresor sofort ohne Neustart.
- **Alternativ ohne USB-Stick oder im Cloud-Modus (`offline_3mf` — Direkt aus dem Chat in Bambu Studio / Bambu Connect öffnen):**
  Du musst nirgendwo Code oder `open_in_bambu_studio=True` eintippen — schreib einfach auf Deutsch im Chat *„Öffne mir die fertig geslicete Datei jetzt direkt in Bambu Studio!“* (spontan bei Stufe 2 oder gleich im ersten Prompt). Der Agent exportiert die geprüfte `.gcode.3mf` (+ `.stl`) nach `${PLUGIN_DATA}/druckdateien/` und öffnet automatisch dein Bambu-Studio-Fenster auf dem Desktop (`open_in_bambu_studio=True` unter Linux & macOS bzw. `bambu-connect://import-file?path=...&name=...&version=1.0.0` ab macOS 13+).
- **Antigravity Mobile (Android & iOS) über Remote Control:**
  Kopple deine lokale Antigravity Desktop App oder `agy --hub` per **Remote Control**, um vom Smartphone aus Teile zu konstruieren, 3D-G-Code-Schichten + 1080p-Live-Kamerabild mobil zu prüfen und Stufe-3-Druckstarts (`force_ask`) per Push-Meldung (*Needs you*) freizugeben.

---

## 3. So funktioniert der Workflow: CAD → QA → Slicer (inkl. Stützen) → Drucker

1. **Zwei Wege zum 3D-Modell:** Direkt per Text im Chat konstruieren & iterativ anpassen (`build123d`, `CadQuery`, `OpenSCAD`, `FreeCAD`, `Blender`) **oder** vorhandene `.step`/`.stp`/`.stl`/`.3mf`/`.obj`/`.glb`/`.gltf`/`.ply`/`.blend`/`.scad`/`.FCStd`-Dateien übergeben (inkl. automatischer `mm`-Skalierung, `Z_min = 0` & Manifold-Reparatur).
2. **10-Punkte-Geometrie-Gate & 6-Panel-Diagnosebild (`bambu_ingest_and_verify_model`):** Prüft Wasserdichtigkeit, Volumen, Bauraum & Sperrzonen, Mindestwandstärke, Auflagefläche (`>= 25 mm²`), Überhänge, Mehrteil-Abstände und Mehrfarb-Extruder.
3. **Vollautomatisches Slicing inkl. Original-Werksroutinen & Stützen (`bambu_auto_slice_and_audit`):** Übernimmt beim CLI-Slicing vorrangig deine lokal installierten Bambu-Studio-/OrcaSlicer-Werksprofile (`~/.config/BambuStudio/system/BBL`, ausschließlich lokal zur Laufzeit von deiner eigenen Festplatte in temporäre Arbeitsdateien gelesen — im MIT-Repository werden keinerlei `AGPL-3.0`-Werksprofile oder Werks-G-Codes mitgeliefert; enthalten sind lediglich 65 minimale Clean-Room-MIT-Fallback-Profile; erhält so **1:1 deinen lokalen Original-`machine_start_gcode` für Filament-Abpumpen/Spülen, Silikon-Düsenabstreifer, komplette `G29`-Druckbettvermessung, Flusskalibrierung & `machine_end_gcode`**), aktiviert Stützen (`normal(auto)` / `tree(auto)`) bei Überhängen `> 45°`, prüft 10 Forensik-Kriterien und versiegelt `${PLUGIN_DATA}/receipts/<slice_sha256>.json`.
4. **Druckstart erst nach menschlicher Freigabe (`bambu_start_print`):** Überträgt per **Implicit FTPS (`:990`, `TLSv1.2` + `close_notify`)** und startet per **TLS MQTT (`:8883`)** inkl. exakter AMS-Slot-Zuordnung (`ams_mapping2` bzw. externer Spulenhalter `ams_id: 255` / `254`), `bed_leveling=True` (*Tisch vermessen*), `flow_cali=True` (*Flusskalibrierung*), `layer_inspect=True` und MD5-Prüfung.

---

## 4. 12 kopierfertige Beispiel-Prompts für den Chat

Alle Druck-Workflows pausieren automatisch bei **Stufe 1 (3D-Design-Viewer)** und **Stufe 2 (3D-G-Code-Layer-Viewer + Safety-Cockpit)** für deine ausdrückliche Freigabe!

### 1. Drucker im WLAN automatisch finden & sicher koppeln
```text
Finde meinen Bambu Lab Drucker im WLAN, prüfe seinen Status (Developer Mode, AMS-Filamentslots, Düsen- und Betttemperatur) und verbinde ihn sicher!
```
*Was passiert:* Führt `bambu_setup_environment` und `bambu_discover_printers` (WLAN-UDP-SSDP + TLS-`:8883`-Fallback) aus, maskiert Seriennummern (`01P***456`) und speichert deinen 8-stelligen LAN Access Code über `bambu_configure_printer(..., prompt_access_code_gui=True)` (maskiertes System-Passwortfenster ohne App-Neustart bzw. `<credential-card>` in Remote-Cloud-Umgebungen).

### 2. Mechanisches Alltags-Produkt per Text entwerfen & druckfertig machen
```text
Erstelle mir 4 stabile Kabelhalter für eine 28 mm Tischplatte mit je zwei 6 mm Kabelführungen. Prüfe die Druckbarkeit, zeige mir erst die 3D-Vorschau zur Freigabe, slice danach für meinen Bambu Lab P2S in Bambu PLA Basic (Profil structural) und zeige die Sicherheitskarte.
```

### 3. Iteratives CAD-Design im Dialog (erst entwerfen, später drucken)
```text
Entwirf mir eine kompakte Visitenkartenbox (90 × 58 × 18 mm, 2 mm Wandstärke, Fingergriff-Aussparung vorne) und zeige mir erst nur die 3D-Vorschau und das QA-Bild — noch NICHT slicen oder drucken!
```
*Folge-Prompt:*
```text
Mach alle Außenkanten mit 3 mm Radius runder, reduziere die Höhe auf 15 mm und slice die finale Version jetzt für meinen Bambu Lab P2S in Standard-PLA.
```

### 4. Bauteil mit Überhängen, automatischen Stützen & 3D-G-Code-Schichtprüfung
```text
Konstruiere eine Wandhalterung für Studio-Kopfhörer (48 mm Bügelbreite, geschwungene Auflage, 60 mm Ausladung, zwei 4,5 mm Senklöcher). Erkenne automatisch alle Überhänge, aktiviere passende Stützstrukturen, zeige mir den 3D-G-Code-Layer-Viewer mit grünen Stützen sowie die Sicherheitskarte und warte auf meine Freigabe.
```

### 5. Organisches Design / Skulptur mit Blender & Feindetail-Slicing
```text
Erstelle mit Blender headless eine dekorative, leicht gedrehte Mini-Vase (65 mm hoch, 2,5 mm Wandstärke) in Millimetern, repariere das Mesh wasserdicht, slice es mit fine_detail (0.12 mm Schichthöhe und Baumstützen falls nötig) für meinen Bambu Lab P2S und zeige mir die Vorschau.
```

### 6. Vorhandene CAD-Datei (`.step` / `.stl` / `.3mf`) laden, reparieren & drucken
```text
Importiere die Datei ./meine_halterung.step, richte sie automatisch auf die stabilste Druckfläche aus, repariere offene Mesh-Kanten, prüfe alle 10 Druckbarkeitskriterien für meinen Bambu Lab A1 Mini (180×180 mm Bett) und slice sie mit automatischen Stützen.
```

### 7. Schneller < 10-Minuten-Flex-Testdruck in TPU 95A (externe Spule)
```text
Erstelle einen winzigen flexiblen TPU-Kabelring (ca. 20 × 10 × 2,4 mm mit kleiner Grifflasche), der in unter 10 Minuten fertig ist. Slice ihn mit flexible_tpu für meinen Bambu Lab P2S über die externe Spule (nicht AMS!) und zeige mir zuerst Vorschau, Temperatur und Dauer zur Freigabe.
```

### 8. Mehrfarb-Druck mit AMS / AMS 2 Pro
```text
Lade ./logo_schild.3mf (2 Farben: Schwarz #202020 und Grün #00AE42), gleiche die Farben mit den tatsächlich eingelegten Spulen in meinem AMS / AMS 2 Pro ab, slice mit multi_color_batch inkl. Prime Tower und zeige mir die Slot-Zuordnung auf der Sicherheitskarte zur Freigabe.
```

### 9. Hitzebeständiges Outdoor-Gehäuse in ASA / ABS
```text
Baue ein wetterfestes Sensorgehäuse (50 × 40 × 22 mm, 2,4 mm Wandstärke, Deckel-Schraubdome) für den Außeneinsatz, slice es mit high_temp_engineering in Bambu ASA inklusive 8 mm Auto-Brim und prüfe, ob mein aktueller Drucker ein geschlossenes Gehäuse hat.
```

### 10. Live-WLAN-Kamera & Druckstatus direkt im Chat prüfen
```text
Schalte die Bauraum-Beleuchtung meines Bambu Lab Druckers ein, hol mir ein aktuelles Live-Kamerabild vom Druckbett hier in den Chat und zeige mir Druckfortschritt, aktuelle Schicht, Restzeit, Temperaturen und eventuelle HMS-Warnungen.
```

### 11. Laufenden Druck steuern, einzelnes Teil überspringen oder Not-Stopp
```text
Auf der Druckplatte hat sich Teil #202 gelöst — pausiere den Druck sofort und überspringe Objekt 202, damit die restlichen Teile sauber weiterlaufen!
```
*Oder Notfall:*
```text
STOPP! Druck sofort abbrechen!
```

### 12. Direkt aus dem Chat in Bambu Studio öffnen (2 Möglichkeiten — ganz ohne Code!) & Messwert-Feedback (`gedruckt`)

Du musst nirgendwo `open_in_bambu_studio=True` eintippen — schreib es einfach auf Deutsch im Chat:

**Möglichkeit A — Spontan bei Stufe 2 (nach dem Slicen statt „Druck starten“):**
```text
Öffne mir die fertig geslicete Datei jetzt direkt in Bambu Studio!
```

**Möglichkeit B — Direkt von Anfang an in deinem Prompt:**
```text
Konstruiere eine kleine Kabeldurchführung (30 mm Durchmesser), slice sie für meinen Bambu Lab P2S in PLA und öffne die fertige Druckplatte danach direkt in Bambu Studio!
```
*(Praktisch, wenn du ein Modell von Hand mehrfarbig anmalen möchtest oder dein Drucker im normalen Cloud-Modus ohne Developer Mode / ohne USB-Stick läuft. Für den normalen WLAN-Direktdruck schreibst du bei Stufe 2 einfach wie gewohnt **„Druck starten“**.)*

*Optionales Messwert-Feedback nach dem echten Druck:*
```text
gedruckt P007 ok 41g 1h50
```

---

## 5. Unterstützte Bambu Lab Flotte, Grenzen & 8 Slicer-Archetypen

### Druckerflotten-Matrix (10 registrierte Modelle)

| Druckermodell | `model_id` | Bauraum (`X × Y × Z mm`) | Düsen (`mm`) | Standard-Platte | Protokoll & WLAN-Kamera |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`Bambu Lab P2S`** *(Standard, live getestet)* | `N7` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab X1 Carbon` (`X1C`) / `X1` | `BL-P001` / `BL-P002` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab X1E` | `C13` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab P1S` | `C12` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab P1P` | `C11` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1` | `N2S` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1 Mini` | `N1` | `180 × 180 × 180` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab H2S` | `O1S` | `340 × 320 × 340` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab H2D` / `H2D Pro` | `O1D` | `350 × 320 × 325` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |

*(Unterstützt **AMS / AMS 2 Pro / AMS Lite** Slots `0..15` sowie **externe Spule** `vt_tray = 254`. Die Live-Hardware-Prüfung in `v1.0.0` erfolgte am `Bambu Lab P2S`; die übrigen Modelle sind gegen das Loopback-FTPS/MQTT/Kamera-Protokolltestsystem geprüft.)*

### Aktuelle Grenzen & Voraussetzungen (`v1.0.0`)

- **Ganz neue 2026er Multi-Nozzle-/Toolchanger-Modelle (`X2D`, `H2C`, `H3C`, `P3C`):** Aktuell noch nicht in `fleet_registry.py` für den direkten `lan_direct`-Druck eingetragen (insbesondere nutzt der `X2D` für den Direktdruck kein klassisches FTPS mehr, sondern Bambus eigenes Netzwerk-Plugin). Gemischte linke/rechte Düsendurchmesser beim `H2D` (`O1D`) sind ebenfalls noch nicht spezialisiert. Für alle diese Drucker funktioniert natürlich weiterhin **CAD / Blender → 10-Punkte-QA → *„Direkt in Bambu Studio öffnen“* (`offline_3mf`)**.
- **Firmware- & Speichervoraussetzung für `lan_direct`:** Alle 10 unterstützten Modelle benötigen für den direkten WLAN-Druck aus dem Chat den aktivierten **Nur-LAN-Modus + Entwicklermodus** (plus **MicroSD-Karte** bei `X1`/`P1`/`A1` bzw. **FAT32-USB-Stick** bei `P2S`/`H2`). Ohne Entwicklermodus bzw. im Cloud-Modus funktioniert bei jedem Drucker jederzeit der Weg ***„Öffne die fertige Datei direkt in Bambu Studio“*** (`offline_3mf` / `bambu-connect://`).
- **Betriebssystem:** Aktuell unterstützt `v1.0.0` **Linux und macOS** (noch kein Windows-Installer).

### 8 Slicer-Archetypen (`part_intent`)

| `part_intent` | Schicht / Wände / Infill | Besondere Automatik |
| :--- | :--- | :--- |
| `draft` | `0.28 mm` · 2 Wände · 10 % Grid | Schnelle Passform-Prototypen |
| `standard` | `0.20 mm` · 3 Wände · 15 % Gyroid | Ausgewogener Alltag |
| `structural` | `0.20 mm` · 5 Wände · 38 % Gyroid | Hohe Festigkeit + `normal(auto)`-Stützen bei Überhängen |
| `fine_detail` | `0.12 mm` · 3 Wände · 18 % Gyroid | `Arachne`-Wände, langsame Außenwand, `tree(auto)`-Stützen |
| `flexible_tpu` | `0.20 mm` · 3 Wände · 15 % Gyroid | `Bambu TPU 95A`, `230 °C` / `40 °C`, `3,5 mm³/s`, AMS-Schutz (`use_ams=False`) |
| `high_temp_engineering` | `0.20 mm` · 4 Wände · 25 % Gyroid | `Bambu ASA`, `260 °C` / `95 °C`, `8 mm` Auto-Brim, Gehäuseschutz |
| `watertight_container` | `0.16 mm` · 4 Wände · 20 % Gyroid | 6 Top/Bottom-Schichten, `random` Seam für dichte Gefäße |
| `multi_color_batch` | `0.20 mm` · mehrere Extruder | Prime Tower aktiviert, automatische AMS-Farbslot-Prüfung |

---

## 6. Verbindungsmodi, `${PLUGIN_DATA}`-Struktur & 14 MCP-Tools

### Verbindungsmodi (`transport_mode`)

1. **`offline_3mf` (Standard — Air-Gap / Bambu Studio & Bambu Connect Übergabe)**: Kein Netzwerkverkehr zum Drucker; exportiert geprüfte `<part_id>_v<version>.gcode.3mf` + `.stl` nach `${PLUGIN_DATA}/druckdateien/` inkl. `open_in_bambu_studio=True`, `open_in_bambu_connect=True` (`bambu-connect://import-file`) und optionalem Google-Drive-Upload.
2. **`lan_direct` (Direkt über Heim-WLAN + Antigravity Mobile Remote Control)**: Implicit FTPS (`:990` mit `TLSv1.2`-Session-Reuse & `close_notify`), TLS MQTT (`:8883`), 1080p-Kamera (`RTSPS :322` Digest/H.264 / `TLS :6000`), UDP-SSDP + TLS-`:8883`-Auto-Discovery und Zugangscode-Tresor ohne Neustart.
3. **`local_bridge` (Eigenständige Cloud-VM → Heim-WLAN-Relay)**: Zero-Dependency-HTTP-Relay (`bambu_local_bridge.py`) auf einem Heimrechner / Raspberry Pi hinter Tailscale/Cloudflare/SSH:
   ```bash
   export BAMBU_BRIDGE_TOKEN="$(openssl rand -hex 24)"
   export BAMBU_LAN_ACCESS_CODE="<8-stelliger-Code-vom-Touchscreen>"
   python3 -B ~/.gemini/config/plugins/bambu-lab/skills/bambu-printer-connect/scripts/bambu_local_bridge.py \
     --host 127.0.0.1 --port 18880 \
     --printer-ip <DRUCKER_LAN_IP> \
     --serial <DRUCKER_SERIENNUMMER> \
     --printer-model "Bambu Lab P2S"
   ```
4. **`cloud_readonly`**: Reine Lese-Telemetrie ohne Heiz- oder Bewegungsbefehle.

### Unveränderliches `${PLUGIN_ROOT}` vs. beschreibbares `${PLUGIN_DATA}`

`${PLUGIN_ROOT}` (`~/.gemini/config/plugins/bambu-lab`) bleibt **100 % schreibgeschützt und frei von `__pycache__` / `.pyc`**. Alle veränderlichen Laufzeitdaten liegen ausschließlich unter `${PLUGIN_DATA}` (Standard: `~/.gemini/antigravity/plugin_data/bambu-lab` in der Antigravity Desktop App bzw. `~/.local/share/antigravity-bambu-lab` standalone):

```text
~/.gemini/antigravity/plugin_data/bambu-lab/  # ${PLUGIN_DATA} (bzw. ~/.local/share/antigravity-bambu-lab/)
├── venv/                                     # Isolierte Python-3.12-Laufzeitumgebung (build123d, cadquery, trimesh, ...)
├── bin/                                      # Optionale AppImages / CLI-Binaries
├── secrets/                                  # 0700-Ordner mit 0600 Fernet-verschlüsselten Zugangsdaten
├── receipts/                                 # Kryptografische <slice_sha256>.json ForensicSliceReceipts
├── work/                                     # Temporäre CAD-, Blender-, Slicer-, HTML- & Kamera-Arbeitsdateien
├── druckdateien/                             # Air-Gap- / Bambu-Studio-Exporte (<ID>_v<n>.gcode.3mf + .stl)
├── printers.json                             # 0600-Druckerprofile (keinerlei Klartext-Secrets)
└── print_history.jsonl                       # Empirisches gedruckt ok/fehl Kalibrierungsprotokoll
```

### Alle 14 kanonischen MCP-Tools (`stdio` + `--cli`)

| Tool | Zweck |
| :--- | :--- |
| `bambu_setup_environment` | `${PLUGIN_DATA}` & `${PLUGIN_DATA}/venv` einrichten, `plugin_version`, Binaries & 9 Flottenmodelle melden. |
| `bambu_configure_printer` | Reduziertes Druckerprofil speichern, Zugangscode ohne Neustart verschlüsseln (`prompt_access_code_gui=True`, `rotate_access_code=True`). |
| `bambu_discover_printers` | Bambu Lab Drucker automatisch im WLAN per UDP SSDP (`2021`/`1990`) + TLS-`:8883`-Zertifikat finden. |
| `bambu_get_printer_state` | Live-Temperaturen, Fortschritt, `sdcard_present`-USB/SD-Status, Developer-Mode-Status, AMS-/Spulen-Slots & HMS-Fehler abfragen. |
| `bambu_capture_camera_snapshot` | Aktuelles JPEG-Druckbettbild per WLAN (`RTSPS :322` RFC 2617 Digest + 1080p H.264 oder `TLS :6000`) aufnehmen. |
| `bambu_generate_parametric_cad` | Maßhaltige CAD-Teile in `mm` (`Z_min = 0`) per `build123d`, `cadquery`, `openscad` oder `freecad` erzeugen. |
| `bambu_blender_headless_build` | Headless `blender -b --factory-startup` mit `mm`-Skalierung & `bmesh`-Manifold-Reparatur ausführen. |
| `bambu_ingest_and_verify_model` | 11 Formate normalisieren, 10-Pkt-QA + Auto-Orient/Repair + Packing ausführen & 6-Panel-PNG rendern. |
| `bambu_auto_slice_and_audit` | 3-Schicht-BBL- + lokale Bambu-Studio-Profile abflachen, 8-Intent- & Support-Heuristik anwenden & `slice_sha256` versiegeln. |
| `bambu_render_ui_preview` | Zero-CDN CSP-konformes HTML (`plate_viewer_3d` oder `safety_approval_card`, `<= 420px`, `EN / DE`) erzeugen. |
| `bambu_start_print` | Nach menschlicher Freigabe (`human_confirmed=True` + Hook `force_ask`) prüfen, per FTPS (`TLSv1.2` + `close_notify`) hochladen & drucken. |
| `bambu_control_print` | QoS-1-Steuerung: `pause`, `resume`, `stop`, `set_speed` (`1..4`), `light_on`, `light_off`, `skip_objects`. |
| `bambu_export_offline_3mf` | `<part_id>_v<version>.gcode.3mf` + `.stl` nach `druckdateien/` exportieren, `bambu_connect_url` liefern & optional Bambu Studio (`open_in_bambu_studio=True`) oder Bambu Connect (`open_in_bambu_connect=True`) starten. |
| `bambu_record_print_outcome` | `gedruckt ok/fehl <gewicht> <zeit>` protokollieren, Schätzungen kalibrieren & Fehlerlösungen vorschlagen. |

---

## 7. Fehlerbehebung, Saubere Deinstallation & Lizenz

### Fehlerbehebung

- **`MISSING_RUNTIME_DEPENDENCIES`**: Im Chat `bambu_setup_environment(install_missing_python_deps=True)` oder im Terminal `bash plugins/bambu-lab/scripts/install_global.sh --bootstrap-venv --verify` ausführen.
- **FTPS `550` oder `DEVELOPER_MODE_REQUIRED` (P2S / H2 / neue Firmware)**: Beides prüfen: (1) am P2S/H2 einen **`FAT32`-USB-Stick** einstecken (`sdcard_present: true`; Formatierung direkt am Touchscreen unter **Einstellungen → USB-Speicher → Externen Speicher formatieren**), und (2) unter **Einstellungen → Nur LAN** (**Einstellungen → Seite 3** bei A1/A1 Mini; **Einstellungen → WLAN** bei P1S/P1P) **Nur-LAN-Modus** + **Entwicklermodus** einschalten. Ohne USB-Stick oder im Cloud-Modus `bambu_export_offline_3mf(..., open_in_bambu_studio=True)` (oder `open_in_bambu_connect=True` unter macOS 13+) nutzen.
- **`MQTT_AUTH_FAILED` / `FTPS_AUTH_FAILED` nach Code-Änderung am Drucker**: `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` aufrufen (maskiertes Systemfenster, kein Neustart nötig) oder im Terminal `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`.
- **Keine Kamera im Chat**: Am Drucker **Einstellungen → Nur LAN → Live-Ansicht: EIN** aktivieren und sicherstellen, dass `ffmpeg` (`brew install ffmpeg` unter macOS / `sudo apt install ffmpeg` unter Linux) für die RTSPS-`:322`-1080p-H.264-Dekodierung installiert ist.
- **TPU mit `use_ams=True`**: Weiches TPU (`95A`/`85A`) über den externen Spulenhalter (`use_ams=False`; sendet automatisch `ams_mapping: [-1]` + `ams_id: 255` auf P2S/H2) zuführen.

### Saubere Deinstallation

```bash
rm -rf ~/.gemini/config/plugins/bambu-lab
# Optional: Laufzeit-Venv, verschlüsselte Secrets, Prüfzertifikate und Exporte entfernen:
rm -rf ~/.gemini/antigravity/plugin_data/bambu-lab ~/.local/share/antigravity-bambu-lab
```

### Lizenz, Open-Source- & Markenhinweise

Veröffentlicht als Open Source unter der **[MIT License](../LICENSE)** — **Copyright (c) 2026 Stefan Rohringer**.  
Drittanbieter-Lizenzen, `AGPL-3.0`-Prozessgrenzen (Bambu Studio / OrcaSlicer) und Markenhinweise sind in [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) dokumentiert. *Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *Bambu Connect*, *AMS* sowie die Druckermodellbezeichnungen (*P2S*, *X1C*, *P1S*, *A1*, *H2D* usw.) sind Marken der **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**; *3D Print Studio for Bambu Lab* ist ein unabhängiges Open-Source-Projekt und steht in keiner geschäftlichen Verbindung zu Bambu Lab.
