# Bambu Lab 3D Print Studio — Natives Antigravity Plugin (`bambu-lab`)

`bambu-lab` (`v0.1.0`) ist ein eigenständiges All-in-One-Hardware-Plugin für die **Antigravity Desktop App** (Linux & macOS). Du beschreibst per Text im Chat einfach deine Idee — das Plugin erstellt das 3D-Modell (parametrisches CAD oder Blender), prüft Geometrie und Überhänge, slicet vollautomatisch (inklusive Stützen, Brim, Infill und Druckprofilen) in eine forensisch geprüfte `.gcode.3mf`, zeigt dir die interaktive 3D-Druckplatte sowie ein Live-WLAN-Kamerabild im Chat und **sendet den Druck nach zwingender menschlicher Freigabe direkt über dein WLAN an deinen Bambu Lab 3D-Drucker**.

> [!CAUTION]
> **Zwingende Menschliche Freigabe (Human-in-the-Loop Hardware-Sicherheit):**
> Ein 3D-Drucker bewegt Achsen und heizt Düse sowie Druckbett auf bis zu **300 °C / 110 °C**. Dieses Plugin startet **niemals** eigenständig einen Druck, heizt niemals ohne Bestätigung auf und speichert keine Klartext-Passwörter. Vor jedem physischen Druckstart greifen **vier unabhängige Sicherheitsschichten** — inklusive eines unumgehbaren nativen **Erlauben / Ablehnen**-Dialogs in der Antigravity App (`PreToolUse` → `force_ask`).

---

## Inhaltsverzeichnis

1. [Zwingende Menschliche Freigabe (4-Stufen-Sicherheitsarchitektur)](#1-zwingende-menschliche-freigabe-4-stufen-sicherheitsarchitektur)
2. [Installation & Einrichtung in 60 Sekunden (Linux & macOS)](#2-installation--einrichtung-in-60-sekunden-linux--macos)
3. [So funktioniert der Workflow: CAD → QA → Slicer (inkl. Stützen) → Drucker](#3-so-funktioniert-der-workflow-cad--qa--slicer-inkl-stützen--drucker)
4. [12 kopierfertige Beispiel-Prompts für den Chat](#4-12-kopierfertige-beispiel-prompts-für-den-chat)
5. [Unterstützte Bambu Lab Flotte (9 Modelle) & 8 Slicer-Archetypen](#5-unterstützte-bambu-lab-flotte-9-modelle--8-slicer-archetypen)
6. [Verbindungsmodi, `${PLUGIN_DATA}`-Struktur & 14 MCP-Tools](#6-verbindungsmodi-plugin_data-struktur--14-mcp-tools)
7. [English Quickstart & Safety Summary, Troubleshooting, Uninstall & License](#7-english-quickstart--safety-summary-troubleshooting-uninstall--license)

---

## 1. Zwingende Menschliche Freigabe (Grafischer 3-Gate-Workflow + Hardware-Hook)

Selbst wenn du in deinem ersten Prompt schreibst *„Konstruiere X, slice es und drucke es direkt!“*, erzwingt `bambu-lab` eine **mehrstufige grafische Freigabe durch den Menschen** in der Antigravity App:

```mermaid
flowchart LR
    A["1. CAD / Blender Modell\n+ Grafischer 3D-Viewer\n(STAGE 1 · 3D DESIGN GATE)"] -->|"1. Freigabe Mensch\n(Form & Maße OK)"| B["2. Automatisches Slicen\n(Bambu Studio / Planar\n+ 10-Pkt .gcode.3mf Audit)"]
    B --> C["3. Grafisches Slicer-Cockpit\n(STAGE 2: Stützen, Brim, Temps,\nZeit, Vorschau & Live-Cam)"]
    C -->|"2. Freigabe Mensch\n(Stützen & Settings OK)"| D["4. Antigravity Systemdialog\n(PreToolUse Hook: force_ask)"]
    D -->|"3. Klick auf Erlauben"| E["WLAN-Druckstart\n(FTPS :990 + MQTT :8883)"]
```

| Schutz- & Freigabestufe | Was du grafisch in der Antigravity App siehst & bestätigst | Durchgesetzt durch |
| :--- | :--- | :--- |
| **Vorbereitung: Plugin- & Secret-Hoheit** | **Du** aktivierst das Plugin in der Antigravity App (*Settings → Plugins*) und trägst deinen 8-stelligen **LAN Access Code** einmalig in der sicheren `<credential-card kind="raw_secret">` ein (`0600` Fernet-verschlüsselt in `${PLUGIN_DATA}/secrets/`, niemals im Klartext). | [`plugin.json`](./plugin.json), [`rules/AGENTS.md`](./rules/AGENTS.md), [`secret_store.py`](./scripts/bambu_runtime/secret_store.py) |
| **Freigabe 1: Grafisches 3D-Design-Gate (VOR dem Slicen)** | Nach dem Konstruieren in CAD (`build123d` / `OpenSCAD` / `FreeCAD`) oder `Blender` stoppt der Agent und zeigt dir den **interaktiven 3D-Viewer (`STAGE 1 · 3D DESIGN GATE`)** zum Drehen/Zoomen (inkl. roter `>45°`-Überhang-Anzeige und `Supports / Brim`-Empfehlung) sowie das 6-Ansichten-QA-Blatt. Du kannst Maße/Form beliebig anpassen lassen — erst nach deiner Design-Freigabe wird geslict! | [`rules/AGENTS.md`](./rules/AGENTS.md) §3, [`plate_viewer.py`](./scripts/bambu_runtime/ui_templates/plate_viewer.py) |
| **Freigabe 2: Grafisches Slicer-, Stützen- & Safety-Gate (VOR dem Druck)** | Nach dem Slicen stoppt der Agent erneut und zeigt das **grafische Slicer- & Safety-Cockpit (`STAGE 2 · SLICER & SAFETY GATE`)**: **Stützen (`ON/OFF`)**, **Brim (`ON/OFF`)**, **Profil (`part_intent`)**, **Bauteilmaße**, **Filament/AMS-Slot**, **Düsen- & Betttemperatur**, **Gewicht (`g`) & Druckzeit**, **Platten-Vorschaubild** und **Live-Kamerabild vom Druckbett**. Willst du andere Stützen oder mehr Infill, slict er sofort neu. | [`rules/AGENTS.md`](./rules/AGENTS.md) §5, [`safety_card.py`](./scripts/bambu_runtime/ui_templates/safety_card.py) |
| **Freigabe 3: Unumgehbarer App-Dialog (`force_ask`)** | Erst nach deiner ausdrücklichen Freigabe von Stufe 2 ruft der Agent `bambu_start_print(..., human_confirmed=True)` auf. Der Root-`PreToolUse`-Hook prüft kryptografisch `${PLUGIN_DATA}/receipts/<slice_sha256>.json` + `.gcode.3mf`: **manipuliert / ungeprüft → `deny`**; **gültig → `force_ask` (nativer Erlauben/Ablehnen-Systemdialog in der Antigravity App — selbst im Auto-/Turbo-Modus!)**. Rohe Befehle (`bambu_send_raw_command`) sind immer `deny`. | [`hooks.json`](./hooks.json), [`pre_print_safety_hook.py`](./scripts/pre_print_safety_hook.py) |
| **Not-Stopp jederzeit sofort (`allow`)** | Sicherheits- und Lichtbefehle ohne Heiz-/Bewegungsrisiko (`stop`, `pause`, `light_on`, `light_off`) werden sofort ohne Rückfrage-Verzögerung ausgeführt. | [`pre_print_safety_hook.py`](./scripts/pre_print_safety_hook.py) |

> [!IMPORTANT]
> **Kurz gesagt:** **1. CAD/Blender bauen → Mensch gibt 3D-Modell grafisch frei → 2. Slicen → Mensch gibt Stützen, Druckeinstellungen & freies Druckbett grafisch frei → 3. Klick auf „Erlauben“ im Antigravity-Systemdialog → Druck startet!**

---

## 2. Installation & Einrichtung in 60 Sekunden (Linux & macOS)

### Voraussetzungen

- **Python**: `3.10–3.13` (`3.12` empfohlen). Alle drei Einstiegspunkte (`bambu_mcp_server.py`, `pre_print_safety_hook.py`, `bambu_local_bridge.py`) starten **ohne vorinstallierte Drittanbieter-Pakete** auf reinem Standard-Python.
  - **macOS (Apple CLT Python 3.9)**: Wenn `uv` installiert ist (`/opt/homebrew/bin/uv`, `/usr/local/bin/uv`, `~/.local/bin/uv`), legt `bambu_setup_environment(install_missing_python_deps=True)` automatisch eine Python-`3.12`-Venv in `${PLUGIN_DATA}/venv` an, damit `build123d`, `cadquery` und `cadquery-ocp` sauber laufen.
- **Optionale Zusatzprogramme** *(werden automatisch in `PATH`, `${PLUGIN_DATA}/bin/`, macOS `/Applications/*.app` & `~/Applications/*.app`, Homebrew, Linux Flatpak, Snap & `~/Applications/*.AppImage` erkannt)*:
  - **Slicer**: **Bambu Studio** `02.08+` / `02.09+` oder **OrcaSlicer**. Falls keines installiert ist, slicet der eingebaute planare FFF-Slicer (`trimesh` + `shapely`) direkt in geprüfte `.gcode.3mf`-Dateien.
  - **CAD & 3D**: `build123d` & `cadquery` (automatisch in `${PLUGIN_DATA}/venv`), optional `openscad`, `freecadcmd` / `FreeCAD.app` und `blender` (`4.x` / `5.x`). Zudem nahtlos kompatibel mit verbundenen Plugins wie `cad`, `blender`, `robotics`, `tripo-3d` oder `meshy`.

### Schritt 1 — Plugin global installieren (~15 Sekunden)

```bash
# Schnelle Installation nach ~/.gemini/config/plugins/bambu-lab:
bash plugins/bambu-lab/scripts/install_global.sh --verify

# Oder direkt inklusive vollständiger Python-3D/CAD-Umgebung (~/.local/share/antigravity-bambu-lab/venv):
bash plugins/bambu-lab/scripts/install_global.sh --bootstrap --verify
```

Auch **ohne** `--bootstrap` ist das Plugin sofort nutzbar: Beim ersten Chat-Aufruf richtet `bambu_setup_environment(install_missing_python_deps=True)` die `${PLUGIN_DATA}/venv` automatisch ein und arbeitet direkt in **derselben laufenden Sitzung** weiter (**kein Neustart** der Antigravity App erforderlich).

Unterstützte Installer-Flags:
- `--target-dir <ordner>`: Benutzerdefiniertes Plugin-Verzeichnis (Standard: `~/.gemini/config/plugins/bambu-lab`)
- `--data-dir <ordner>`: Benutzerdefiniertes `${PLUGIN_DATA}`-Verzeichnis (Standard: `~/.local/share/antigravity-bambu-lab`)
- `--bootstrap`, `--bootstrap-venv`: Installiert alle 16 CAD-/Mesh-/Slicer-/MCP-Pakete aus [`requirements.txt`](./requirements.txt) sofort in `${PLUGIN_DATA}/venv`
- `--verify`: Führt Post-Install-Prüfungen für Manifeste, Safety-Hook, MCP `stdio`/`--cli`, Local-Bridge und Zero-`__pycache__` aus
- `--dry-run`: Vorschau aller Aktionen und Sicherheitsprüfungen ohne Schreibzugriff

*(Alternativ für ein einzelnes Projekt per `.agents/plugins.json`: `{"entries": [{"path": "plugins", "exclude": []}]}`.)*

### Schritt 2 — Plugin in der Antigravity App freigeben & prüfen

1. Öffne **Settings → General → Interface Layout** und wähle **Software Engineering** (damit die Plugin- und MCP-Ansicht eingeblendet wird).
2. Öffne **Plugins → Installed**, aktiviere bzw. prüfe **Bambu Lab 3D Print Studio** (`bambu-lab`) und vergewissere dich, dass die MCP-Tools und der Safety-Hook aktiv sind.

### Schritt 3 — Bambu Lab Drucker für drahtlosen WLAN-Zugriff vorbereiten

> [!NOTE]
> **Kein Netzwerkkabel nötig!** Bambus Bezeichnung *„Nur LAN“ / „LAN Only Mode“* bedeutet **lokales Heim-WLAN** (direkte Verbindung zwischen deinem Computer und deinem Drucker über dein WLAN zu Hause ohne Umweg über die Bambu-Cloud).

- **Für vollautomatischen Direktdruck + Live-Kamera über WLAN (`lan_direct`):**
  Aktiviere einmalig am Touchscreen deines Bambu Lab Druckers:
  - **Bambu Lab P2S / H2-Serie / X1-Serie:** **Zahnrad (`Einstellungen`) → `Nur LAN` (`LAN Only`)** → **`Nur-LAN-Modus`: EIN** (+ **`Live-Ansicht des LAN-Modus`: EIN**) → direkt darunter **`Entwicklermodus`: EIN** *(Hinweis bestätigen → aktivieren)*.
  - **A1 / A1 Mini:** **`Einstellungen` → Seite 3 → `Nur-LAN-Modus`: EIN → `Entwicklermodus`: EIN**.
  - **P1S / P1P:** **`Einstellungen` → `WLAN` → `Nur LAN-Modus`: EIN → nach unten scrollen → `Entwicklermodus`: EIN**.
  Auf derselben Seite stehen deine **WLAN-IP-Adresse** und der 8-stellige **Zugangscode (`Access Code`)** — den Code gibst du einmalig über Antigravitys sichere `<credential-card>` ein (die 15-stellige Seriennummer liest das Plugin automatisch aus dem TLS-Zertifikat des Druckers aus!).
- **Wie dein 8-stelliger Zugangscode geschützt wird & jederzeit geändert werden kann:**
  1. **Kein Klartext im Chat:** Du tippst den Code **niemals** als normale Chat-Nachricht ein. Der Agent blendet ein maskiertes Passwort-Feld (`<credential-card kind="raw_secret" env-var="BAMBU_LAN_ACCESS_CODE">`) ein.
  2. **Verschlüsselter lokaler Tresor (`0600` Fernet):** Auf deinem Rechner wird der Code ausschließlich lokal mit **Fernet (`AES-128-CBC + HMAC-SHA256`)** unter strikten Benutzerrechten (`0600`) in `~/.local/share/antigravity-bambu-lab/secrets/` verschlüsselt gespeichert — `printers.json`, Logs und HTML-Vorschauen enthalten **niemals** den Code (alle Ausgaben maskieren ihn zu `[REDACTED]`).
  3. **Code jederzeit am Bambu-Drucker neu würfeln / sperren:** Tippe am Drucker-Touchscreen neben dem Zugangscode einfach auf das **Aktualisieren-Symbol (`Refresh`)** — der alte Code ist sofort ungültig. Im Chat sagst du einfach *„Ich habe den Zugangscode am Drucker geändert“* (oder gibst den neuen Code direkt in die eingeblendete `<credential-card>` ein): `bambu_configure_printer(rotate_access_code=True)` bzw. die automatische Hot-Rotation löscht den alten Tresor-Eintrag sofort und verschlüsselt nahtlos den neuen Code, ohne deine IP- oder Druckereinstellungen zu verlieren.
- **Alternativ ohne Umstellung am Drucker (`offline_3mf` / lokales Bambu Studio):**
  Wenn dein Drucker im Bambu-Cloud-Modus bleiben soll (z. B. für die *Bambu Handy*-App), musst du am Touchscreen nichts ändern: Das Plugin erstellt und prüft die `.gcode.3mf` komplett fertig in `${PLUGIN_DATA}/druckdateien/`, sodass du sie lokal mit einem Klick in **Bambu Studio** öffnen und offiziell signiert drucken kannst.

---

## 3. So funktioniert der Workflow: CAD → QA → Slicer (inkl. Stützen) → Drucker

### Zwei Wege zum druckfertigen 3D-Modell

- **Weg A — Direkt per Text im Chat konstruieren & anpassen:** Du beschreibst Funktion, Maße und Stückzahl auf Deutsch oder Englisch. Der Agent wählt automatisch `build123d` / `CadQuery` / `OpenSCAD` / `FreeCAD` (präzise Mechanik in `mm`, B-Rep-Export nach `.step`, `.3mf`, `.stl`) oder `blender` (organische Formen, Reliefs, Skulpturen) und zeigt dir die 3D-Vorschau. Änderungen wie *„Mach die Wand 1 mm dicker und die Kanten runder“* setzt er sofort iterativ um.
- **Weg B — Vorhandene Datei oder externes CAD-/Blender-Plugin übergeben:** Gib einfach den Pfad zu einer `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.glb`, `.gltf`, `.ply`, `.blend`, `.scad` oder `.FCStd`-Datei an (auch Ergebnisse aus `cad`, `blender`, `robotics`, `tripo-3d` oder `meshy`). Der Normalizer skaliert Einheiten automatisch nach `mm` (fängt den `1000×`-Meter- und `25,4×`-Zoll-Fehler ab), setzt `Z_min = 0`, richtet das Teil auf die stabilste Fläche aus und repariert einfache offene Kanten.

### Automatische Prüfung, Slicing inkl. Stützen & Übergabe aller Einstellungen

1. **10-Punkte-Geometrie-Gate & 6-Panel-Diagnosebild (`bambu_ingest_and_verify_model`):** Prüft Wasserdichtigkeit (2-Manifold), Volumen, Einheiten, Bauraum & Sperrzonen, Mindestwandstärke, Auflagefläche (`>= 25 mm²`), Überhänge, Mehrteil-Abstände und Mehrfarb-Extruder und rendert ein `1600×1066`-Diagnoseblatt zur Sichtprüfung.
2. **Vollautomatisches Slicing inkl. Stützen (`bambu_auto_slice_and_audit`):**
   - Löst die 3-stufige BBL-JSON-Vererbung (`inherits` → `include` → Preset) aus 56 mitgelieferten Profilen auf — das umgeht den bekannten **Bambu-Studio-CLI-Bug** (`Dichte 0`, `200×200`-Fallback-Bett, fehlende Start-/End-G-Code-Templates und `#9699`-XML-Double-Quotes).
   - **Automatische Stützen & Haftung:** Erkennt die Geometrieprüfung Überhänge `> 45°`, aktiviert das Plugin automatisch `enable_support = "1"` (`normal(auto)` oder `tree(auto)` mit berechnetem Überhangwinkel `90° − θ_vert`), schaltet bei schlanken Bauteilen **Auto-Brim** zu und nutzt **Arachne** für feine Stege.
   - **Forensische 10-Punkte-`.gcode.3mf`-Prüfung:** Prüft ZIP-Struktur, `plate_1.gcode`-MD5, `02.08`-XML-Bereinigung, Gewichts-Fallback (`used_m × 2,40528 × Dichte`), Modell-ID & Düsendurchmesser, `outside == "false"` & X/Y/Z-Bauraumgrenzen, Massendurchsatz (`2–65 g/h`), sichere Düsen-/Betttemperaturen sowie das `512×512` `Metadata/plate_1.png`-Vorschaubild und versiegelt das Zertifikat unter `${PLUGIN_DATA}/receipts/<slice_sha256>.json`.
3. **Komplette Einstellungsübergabe & Druckstart (erst nach menschlicher Freigabe):** Nach Chat-Freigabe **und** Antigravity-App-`force_ask`-Klick lädt das Plugin die `.gcode.3mf` per **Implicit FTPS (`:990`, mit PASV-TLS-Session-Reuse)** hoch und übermittelt per **TLS MQTT (`:8883`)** sämtliche Laufzeitparameter: exakte AMS-Slot-Zuordnung (`ams_mapping2` bzw. externer Spulenhalter `254`), `bed_leveling`, `flow_cali`, `timelapse` und die MD5-Prüfsumme.

---

## 4. 12 kopierfertige Beispiel-Prompts für den Chat

Alle Druck-Prompts halten automatisch bei **3D-Vorschau + Pre-Flight Safety Card** an und warten auf deine menschliche Freigabe und deinen Klick im Antigravity-App-Dialog!

### 1. Drucker im WLAN automatisch finden & sicher koppeln
```text
Finde meinen Bambu Lab Drucker im WLAN, prüfe seinen Status (Developer Mode, AMS-Filamentslots, Düsen- und Betttemperatur) und verbinde ihn sicher!
```
*Was passiert:* Startet `bambu_setup_environment` und `bambu_discover_printers` (WLAN-SSDP), zeigt erkannte Drucker mit maskierter Seriennummer und öffnet bei Bedarf die sichere `<credential-card>` für deinen 8-stelligen LAN Access Code.

### 2. Mechanisches Alltags-Produkt per Text entwerfen & druckfertig machen
```text
Erstelle mir 4 stabile Kabelhalter für eine 28 mm Tischplatte mit je zwei 6 mm Kabelführungen. Prüfe die Druckbarkeit, slice sie für meinen Bambu Lab P2S in Bambu PLA Basic (Profil structural), zeige mir die 3D-Plattenvorschau sowie die Sicherheitskarte und bereite den Druck zur Freigabe vor.
```
*Was passiert:* Konstruiert das Teil maßhaltig in `build123d`, packt alle 4 Kopien kollisionsfrei aufs `256×256 mm`-Bett, slicet mit erhöhter Wandzahl & Gyroid-Infill, zeigt 6-Panel-QA, 3D-Viewer & Safety Card und fragt dich vor dem Start nach Freigabe.

### 3. Iteratives CAD-Design im Dialog (erst entwerfen, später drucken)
```text
Entwirf mir eine kompakte Visitenkartenbox (90 × 58 × 18 mm, 2 mm Wandstärke, Fingergriff-Aussparung vorne) und zeige mir erst nur die 3D-Vorschau und das QA-Bild — noch NICHT slicen oder drucken!
```
*Folge-Prompt nach Sichtung:*
```text
Mach alle Außenkanten mit 3 mm Radius runder, reduziere die Höhe auf 15 mm und slice die finale Version jetzt für meinen Bambu Lab P2S in Standard-PLA.
```
*Was passiert:* Du steuerst das CAD-Design Schritt für Schritt wie mit einem Konstrukteur, bevor überhaupt G-Code erzeugt oder der Drucker angesprochen wird.

### 4. Bauteil mit starken Überhängen & automatischen Stützen (Supports)
```text
Konstruiere eine Wandhalterung für Studio-Kopfhörer (48 mm Bügelbreite, geschwungene Auflage, 60 mm Ausladung, zwei 4,5 mm Senklöcher). Erkenne automatisch alle Überhänge, aktiviere passende Stützstrukturen (Supports), prüfe die 3D-Vorschau und warte auf meine Freigabe vor dem Druck.
```
*Was passiert:* Das QA-Gate misst den Überhangwinkel, aktiviert automatisch `enable_support = "1"` samt passendem Stützwinkel, slicet die Stützstruktur mit ein und weist dich in der Safety Card auf die aktivierten Stützen hin.

### 5. Organisches Design / Skulptur mit Blender & Feindetail-Slicing
```text
Erstelle mit Blender headless eine dekorative, leicht gedrehte Mini-Vase (65 mm hoch, 2,5 mm Wandstärke) in Millimetern, repariere das Mesh wasserdicht, slice es mit fine_detail (0.12 mm Schichthöhe und Baumstützen falls nötig) für meinen Bambu Lab P2S und zeige mir die Vorschau.
```
*Was passiert:* Nutzt `bambu_blender_headless_build` (`blender -b --factory-startup`), prüft Wasserdichtigkeit und druckt feine Konturen mit `0.12mm Fine @BBL P2S` und `Arachne`-Wandgenerator.

### 6. Vorhandene CAD-Datei (`.step` / `.stl` / `.3mf`) laden, reparieren & drucken
```text
Importiere die Datei ./meine_halterung.step, richte sie automatisch auf die stabilste Druckfläche aus, repariere offene Mesh-Kanten, prüfe alle 10 Druckbarkeitskriterien für meinen Bambu Lab A1 Mini (180×180 mm Bett) und slice sie mit automatischen Stützen.
```
*Was passiert:* Funktioniert genauso mit `.stl`, `.3mf`, `.obj`, `.glb`/`.gltf`, `.ply`, `.blend`, `.scad` und `.FCStd`. Erkennt automatisch falsche Meter-/Zoll-Skalierungen und prüft die exakten `180×180×180 mm`-Grenzen des A1 Mini.

### 7. Schneller < 10-Minuten-Flex-Testdruck in TPU 95A
```text
Erstelle einen winzigen flexiblen TPU-Kabelring (ca. 20 × 10 × 2,4 mm mit kleiner Grifflasche), der in unter 10 Minuten fertig ist. Slice ihn mit flexible_tpu für meinen Bambu Lab P2S über die externe Spule (nicht AMS!) und zeige mir zuerst Vorschau, Temperatur und Dauer zur Freigabe.
```
*Was passiert:* Wählt automatisch `Bambu TPU 95A @BBL P2S` (`230 °C` Düse, `40 °C` Bett, gedrosselter Volumenfluss `3,5 mm³/s`), warnt vor weichem TPU im AMS und mappt auf den externen Spulenhalter (`vt_tray = 254`, `use_ams = False`).

### 8. Mehrfarb-Druck mit AMS / AMS 2 Pro
```text
Lade ./logo_schild.3mf (2 Farben: Schwarz #202020 und Grün #00AE42), gleiche die Farben mit den tatsächlich eingelegten Spulen in meinem AMS / AMS 2 Pro ab, slice mit multi_color_batch inkl. Prime Tower und zeige mir die Slot-Zuordnung auf der Sicherheitskarte zur Freigabe.
```
*Was passiert:* Prüft vor dem Start per MQTT (`bambu_get_printer_state`), ob alle benötigten AMS-Slots befüllt und vom richtigen Materialtyp sind (blockiert sonst vorab, um Leerlauf-Hänger zu vermeiden) und sendet `ams_mapping2` korrekt an den Drucker.

### 9. Hitzebeständiges Outdoor-Gehäuse in ASA / ABS
```text
Baue ein wetterfestes Sensorgehäuse (50 × 40 × 22 mm, 2,4 mm Wandstärke, Deckel-Schraubdome) für den Außeneinsatz, slice es mit high_temp_engineering in Bambu ASA inklusive 8 mm Auto-Brim und prüfe, ob mein aktueller Drucker ein geschlossenes Gehäuse hat.
```
*Was passiert:* Aktiviert `Bambu ASA @BBL P2S` (`260 °C` / `95 °C`) und `8 mm` `outer_only`-Brim gegen Warping — und blockiert/warnt automatisch auf offenen Druckern wie `A1`, `A1 Mini` oder `P1P`, deren Bettlimit bzw. fehlende Einhausung ASA/ABS nicht erlaubt.

### 10. Live-WLAN-Kamera & Druckstatus direkt im Chat prüfen
```text
Schalte die Bauraum-Beleuchtung meines Bambu Lab Druckers ein, hol mir ein aktuelles Live-Kamerabild vom Druckbett hier in den Chat und zeige mir Druckfortschritt, aktuelle Schicht, Restzeit, Temperaturen und eventuelle HMS-Warnungen.
```
*Was passiert:* Ruft `bambu_control_print(action="light_on")` (sofort erlaubt), `bambu_capture_camera_snapshot` (`RTSPS :322` beim P2S/X1/H2 bzw. `TLS :6000` beim P1/A1) und `bambu_get_printer_state` auf.

### 11. Laufenden Druck steuern, einzelnes Teil überspringen oder Not-Stopp
```text
Auf der Druckplatte hat sich Teil #202 gelöst — pausiere den Druck sofort und überspringe Objekt 202, damit die restlichen Teile sauber weiterlaufen!
```
*Oder bei Notfall:*
```text
STOPP! Druck sofort abbrechen!
```
*Was passiert:* `pause` und `stop` laufen **ohne jede Verzögerung** (`allow`). Aktionen, die Bewegung/Geschwindigkeit wieder aufnehmen (`resume`, `set_speed`, `skip_objects`), verlangen weiterhin deine Bestätigung (`force_ask`).

### 12. Offline-Export für Bambu Studio (`druckdateien/`) & Messwert-Feedback (`gedruckt`)
```text
Prüfe und slice ./gehaeuse.stl für meinen Bambu Lab P2S in PLA, aber drucke noch nicht — exportiere die geprüfte .gcode.3mf samt .stl als P007_v1 in druckdateien/, damit ich sie in Bambu Studio öffnen kann.
```
*Nach dem echten Druck:*
```text
gedruckt P007 ok 41g 1h50
```
*(oder bei einem Fehldruck: `gedruckt P007 fehl 41g 1h50`)*
*Was passiert:* Legt `druckdateien/P007_v1.gcode.3mf` + `P007_v1.stl` ab (auf Wunsch auch direkter Upload nach Google Drive) und speichert die real gemessenen Werte in `${PLUGIN_DATA}/print_history.jsonl`, um künftige Gewichts- und Zeitschätzungen automatisch zu kalibrieren.

---

## 5. Unterstützte Bambu Lab Flotte (9 Modelle) & 8 Slicer-Archetypen

### Drucker-Flotte

| Druckermodell | `model_id` | Bauraum (`X × Y × Z mm`) | Düsen (`mm`) | Standard-Platte | Protokoll & WLAN-Kamera |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`Bambu Lab P2S`** *(Standard)* | `N7` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab X1 Carbon` (`X1C`) | `BL-P001` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab X1E` | `C13` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, RTSPS `:322` |
| `Bambu Lab P1S` | `C12` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab P1P` | `C11` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1` | `N2S` | `256 × 256 × 256` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab A1 Mini` | `N1` | `180 × 180 × 180` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `file:///sdcard/cache/` + `ams_mapping`, TLS `:6000` |
| `Bambu Lab H2S` | `O1S` | `340 × 320 × 340` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |
| `Bambu Lab H2D` | `O1D` | `350 × 320 × 325` | `0.2, 0.4, 0.6, 0.8` | `Textured PEI Plate` | `ftp:///cache/` + `ams_mapping2`, RTSPS `:322` |

*(Unterstützt **AMS / AMS 2 Pro / AMS Lite** mit Slots `0..15` sowie den **externen Spulenhalter** `vt_tray = 254`.)*

### 8 Slicer-Archetypen (`part_intent`)

| `part_intent` | Schicht / Wände / Infill | Besondere Automatik |
| :--- | :--- | :--- |
| `draft` | `0.28 mm` · 2 Wände · 10 % Grid | Schnelle Passform-Prototypen |
| `standard` | `0.20 mm` · 3 Wände · 15 % Gyroid | Ausgewogener Alltag |
| `structural` | `0.20 mm` · 5 Wände · 38 % Gyroid | Hohe Festigkeit + `normal(auto)`-Stützen bei Überhängen |
| `fine_detail` | `0.12 mm` · 3 Wände · 18 % Gyroid | `Arachne`-Wände, langsame Außenwand, `tree(auto)`-Stützen |
| `flexible_tpu` | `0.20 mm` · 3 Wände · 15 % Gyroid | `Bambu TPU 95A`, `230 °C` / `40 °C`, `3,5 mm³/s`, AMS-Warnung (`use_ams=False`) |
| `high_temp_engineering` | `0.20 mm` · 4 Wände · 25 % Gyroid | `Bambu ASA`, `260 °C` / `95 °C`, `8 mm` Auto-Brim, Gehäuseschutz |
| `watertight_container` | `0.16 mm` · 4 Wände · 20 % Gyroid | 6 Top/Bottom-Schichten, `random` Seam für dichte Gefäße |
| `multi_color_batch` | `0.20 mm` · mehrere Extruder | Prime Tower aktiviert, automatische Farbslot-Prüfung |

---

## 6. Verbindungsmodi, `${PLUGIN_DATA}`-Struktur & 14 MCP-Tools

### Verbindungsmodi (`transport_mode`)

1. **`offline_3mf` (Standard — Air-Gap / Bambu Studio Übergabe)**: Kein Netzwerkverkehr zum Drucker; exportiert geprüfte `<part_id>_v<version>.gcode.3mf` + `.stl` nach `${PLUGIN_DATA}/druckdateien/` (optional mit Google-Drive-Upload).
2. **`lan_direct` (Direkt über Heim-WLAN)**: Implicit FTPS (`:990`), TLS MQTT (`:8883`), Kamera (`RTSPS :322` / `TLS :6000`) und UDP-SSDP-Auto-Discovery (`2021`/`1900`).
3. **`local_bridge` (Remote-Cloud-Chat → Heim-WLAN-Relay)**: Zero-Dependency-Relay auf einem Rechner/Raspberry Pi im Heim-WLAN starten und über Tailscale/Cloudflare/SSH absichern:
   ```bash
   export BAMBU_BRIDGE_TOKEN="$(openssl rand -hex 24)"
   export BAMBU_LAN_ACCESS_CODE="<8-stelliger-Code-vom-Display>"
   python3 -B ~/.gemini/config/plugins/bambu-lab/skills/bambu-printer-connect/scripts/bambu_local_bridge.py \
     --host 127.0.0.1 --port 18880 \
     --printer-ip <PRINTER_LAN_IP> \
     --serial <PRINTER_SERIAL> \
     --printer-model "Bambu Lab P2S"
   ```
4. **`cloud_readonly`**: Reine Lese-Telemetrie ohne Heiz- oder Bewegungsbefehle.

### Unveränderliches `${PLUGIN_ROOT}` vs. beschreibbares `${PLUGIN_DATA}`

`${PLUGIN_ROOT}` (`~/.gemini/config/plugins/bambu-lab`) bleibt **zu 100 % schreibgeschützt und frei von `__pycache__` / `.pyc`**. Sämtliche Laufzeitdaten liegen ausschließlich unter `${PLUGIN_DATA}` (Standard: `~/.local/share/antigravity-bambu-lab`):

```text
~/.local/share/antigravity-bambu-lab/   # ${PLUGIN_DATA}
├── venv/                               # Isolierte Python-3.12-Umgebung (build123d, cadquery, trimesh, ...)
├── bin/                                # Optionale AppImages / CLI-Binaries
├── secrets/                            # 0700-Ordner mit 0600 Fernet-verschlüsselten Zugangsdaten
├── receipts/                           # Kryptografische <slice_sha256>.json ForensicSliceReceipts
├── work/                               # Temporäre CAD-, Blender-, Slicer- und Kamera-Dateien
├── druckdateien/                       # Air-Gap / Bambu-Studio <ID>_v<n>.gcode.3mf + .stl Exporte
├── printers.json                       # 0600 Druckerprofile (niemals Klartext-Secrets)
└── print_history.jsonl                 # Empirisches gedruckt ok/fehl Kalibrierungs-Log
```

### Alle 14 MCP-Tools (inkl. deterministischem `--cli`-Modus)

| Tool | Zweck |
| :--- | :--- |
| `bambu_setup_environment` | `${PLUGIN_DATA}` anlegen, optional `${PLUGIN_DATA}/venv` installieren, Binaries & 9 Flottenmodelle melden. |
| `bambu_configure_printer` | Reduziertes Druckerprofil speichern (`lan_direct`, `local_bridge`, `offline_3mf`, `cloud_readonly`) & Secrets verschlüsseln. |
| `bambu_discover_printers` | Bambu Lab Drucker automatisch im Heim-WLAN per UDP SSDP (`2021`/`1900`) finden. |
| `bambu_get_printer_state` | Live-Temperaturen, Fortschritt, Developer-Mode-Status, AMS-/Spulen-Slots & dekodierte 64-Bit-HMS-Fehler abfragen. |
| `bambu_capture_camera_snapshot` | Aktuelles JPEG-Druckbettbild per WLAN (`RTSPS :322` oder `TLS :6000`) aufnehmen. |
| `bambu_generate_parametric_cad` | Maßhaltige CAD-Teile in `mm` (`Z_min = 0`) per `build123d`, `cadquery`, `openscad` oder `freecad` erzeugen. |
| `bambu_blender_headless_build` | Headless `blender -b --factory-startup` mit `mm`-Skalierung & `bmesh`-Manifold-Reparatur ausführen. |
| `bambu_ingest_and_verify_model` | 11 Formate normalisieren, 10-Pkt-QA + Auto-Orient/Repair + Packing ausführen & 6-Panel-PNG rendern. |
| `bambu_auto_slice_and_audit` | 3-Schicht-BBL-Profile abflachen, 8-Intent- & Support-Heuristik anwenden, slicen & `slice_sha256` zertifizieren. |
| `bambu_render_ui_preview` | Zero-CDN CSP-konformes HTML (`plate_viewer_3d` oder `safety_approval_card`, `<= 420px`) erzeugen. |
| `bambu_start_print` | Nach menschlicher Freigabe (`human_confirmed=True` + Hook `force_ask`) prüfen, hochladen & drucken. |
| `bambu_control_print` | QoS-1-Steuerung: `pause`, `resume`, `stop`, `set_speed` (`1..4`), `light_on`, `light_off`, `skip_objects`. |
| `bambu_export_offline_3mf` | `<part_id>_v<version>.gcode.3mf` + `.stl` nach `druckdateien/` exportieren (optional nach Google Drive). |
| `bambu_record_print_outcome` | `gedruckt ok/fehl <gewicht> <zeit>` protokollieren, Schätzungen kalibrieren & Fehlerlösungen vorschlagen. |

```bash
# Beispiel für direkten Terminal-Aufruf (--cli):
python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py \
  --cli bambu_setup_environment \
  --args-json '{"install_missing_python_deps": false}'
```

---

## 7. English Quickstart & Safety Summary, Troubleshooting, Uninstall & License

### English Quickstart (Local Antigravity Desktop App)

1. **Install globally**: `bash plugins/bambu-lab/scripts/install_global.sh --verify` *(add `--bootstrap` to pre-install `${PLUGIN_DATA}/venv` immediately; without `--bootstrap`, the first chat call bootstraps it automatically with zero restart)*.
2. **Approve plugin & connect over Wi-Fi**: Under **Settings → General → Interface Layout → Software Engineering** enable **Bambu Lab 3D Print Studio** (`Plugins → Installed`). For direct Wi-Fi printing, enable **Settings → WLAN → LAN Only Mode: ON** and **Developer Mode: ON** (plus **LAN Mode Liveview: ON** for live camera snapshots) on the printer touchscreen, then ask in chat: *"Find my Bambu Lab printer on Wi-Fi and connect it!"* (`bambu_discover_printers` + zero-leak `<credential-card>`). Or keep `offline_3mf` to export verified `.gcode.3mf` files for local **Bambu Studio**.
3. **Mandatory Human Approval**: The agent always stops after slicing to display the **3D Build-Plate Viewer**, **Pre-Flight Safety Approval Card**, and optional **camera snapshot** in chat. Only after explicit human confirmation in chat does it invoke `bambu_start_print`, which is gated by `hooks.json` (`scripts/pre_print_safety_hook.py`) verifying the cryptographic `slice_sha256` receipt and forcing an uncacheable native Antigravity App **`force_ask`** confirmation dialog before heating or motion.

### Troubleshooting

- **`MISSING_RUNTIME_DEPENDENCIES`**: Im Chat `bambu_setup_environment(install_missing_python_deps=True)` ausführen oder im Terminal `bash plugins/bambu-lab/scripts/install_global.sh --bootstrap-venv --verify` starten.
- **FTPS `550` oder `DEVELOPER_MODE_REQUIRED` (P2S / neue Firmware)**: Am Drucker-Touchscreen unter **Settings → WLAN** sowohl **LAN Only Mode** als auch **Developer Mode** einschalten.
- **Keine Kamera im Chat**: Am Drucker **Settings → General → LAN Mode Liveview: ON** prüfen und sicherstellen, dass PC und Drucker im selben WLAN (oder über `local_bridge`) erreichbar sind.
- **TPU mit `use_ams=True`**: Weiches TPU (`95A`/`85A`) nicht ins Standard-AMS einlegen — Rolle an den externen Spulenhalter hängen (`vt_tray = 254`) und `use_ams=False` nutzen.
- **Druck startet nicht automatisch**: Das ist Absicht! Erst die Vorschau im Chat bestätigen und anschließend im nativen Antigravity-App-Dialog (`force_ask`) auf **Erlauben** klicken.

### Saubere Deinstallation

```bash
rm -rf ~/.gemini/config/plugins/bambu-lab
# Optional: gecachte venv, verschlüsselte Secrets, Receipts und Exporte entfernen:
rm -rf ~/.local/share/antigravity-bambu-lab
```

### Lizenz & Open-Source-Hinweise

Veröffentlicht als Open Source unter der **[MIT License](./LICENSE)** — **Copyright (c) 2026 Stefan Rohringer**.
Drittanbieter-Lizenzen, AGPL-3.0-Prozessgrenzen (Bambu Studio / OrcaSlicer) und Markenhinweise sind in [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md) dokumentiert.
