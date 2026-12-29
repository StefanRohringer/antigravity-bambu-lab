# Sicherheits- & Hardware-Safety-Richtlinie (Security Policy)

**Sprache:** **[🇬🇧 English](../../SECURITY.md)** | **🇩🇪 Deutsch**

| Version | Unterstützt |
| :--- | :--- |
| `1.0.x` | Ja |
| `< 1.0.0` | Bitte auf `1.0.0` aktualisieren |

---

## 1. Mehrstufige Hardware-Sicherheit für 3D-Drucker (Human-in-the-Loop)

Da 3D-Drucker mit bis zu `320 °C` Düsen- und `120 °C` Betttemperatur sowie motorisierten Achsen arbeiten, erzwingt `bambu-lab` vier unabhängige Sicherheitsschichten:

1. **Stufe 1 — Grafische 3D-Design-Freigabe**: Neu erzeugte CAD-/Blender-Modelle stoppen vor dem Slicen zur visuellen Kontrolle im interaktiven Offline-3D-Viewer (`EN / DE`).
2. **Stufe 2 — Grafische Slicer-, Stützen- & Sicherheits-Freigabe**: Geslicete `.gcode.3mf`-Dateien durchlaufen ein 10-Punkte-Forensik- & Temperatur-Audit (`ForensicSliceReceipt`, `slice_sha256`) und stoppen zur Freigabe von 3D-G-Code-Schichten, Stützen, Brim, AMS-Filamentzuordnung, Temperaturen, Gewicht/Dauer und freiem Druckbett.
3. **Stufe 3 — Unumgehbarer App-Systemdialog (`PreToolUse` → `force_ask`)**: `hooks.json` (`plugins/bambu-lab/scripts/pre_print_safety_hook.py`) prüft vor jedem `bambu_start_print`-Aufruf kryptografisch den SHA-256-Hash auf der Festplatte (`deny` bei Manipulation oder Rohbefehlen; `force_ask`-Systemdialog bei gültigem Zertifikat).
4. **Verzögerungsfreier Not-Stopp**: `pause` und `stop` werden ohne Rückfrage sofort ausgeführt (`allow`).

## 2. Schutz des 8-stelligen Zugangscodes & jederzeitiger Wechsel am Drucker

- **Kein Klartext im Chat oder in Dateien**: 8-stellige LAN Access Codes (`BAMBU_LAN_ACCESS_CODE`), Bridge-Tokens (`BAMBU_BRIDGE_TOKEN`) und vollständige Seriennummern werden über maskierte lokale System-Passwortfenster (`bambu_configure_printer(..., prompt_access_code_gui=True)` / `--set-access-code` auf dem Desktop bzw. `<credential-card kind="raw_secret">` in Remote-/Headless-Umgebungen) erfasst und niemals im Klartext in `printers.json`, Logs, Receipts oder HTML-Vorschauen geschrieben (`[REDACTED]`, `01P***456`).
- **Verschlüsselter lokaler Tresor (`0600` Fernet)**: Zugangsdaten liegen ausschließlich unter `${PLUGIN_DATA}/secrets/` (`0700`-Ordner, `0600` `AES-128-CBC + HMAC-SHA256` Fernet-Chiffretexte) außerhalb von `${PLUGIN_ROOT}` und Git.
- **Jederzeit am Drucker änderbar**: Wird am Bambu-Touchscreen ein neuer 8-stelliger Zugangscode erzeugt, sind alte Sitzungen sofort gesperrt; `bambu_configure_printer(rotate_access_code=True, prompt_access_code_gui=True)` und die automatische Hot-Rotation löschen den alten Tresor-Eintrag und verschlüsseln nahtlos den neuen Code ohne App-Neustart.

## 3. Sicherheitslücken melden

Bitte Sicherheits- oder Hardware-Probleme vertraulich über **GitHub Security Advisories** ("Report a vulnerability"-Tab im Repository) melden — niemals echte Seriennummern, LAN Access Codes oder private Netzwerkmitschnitte anhängen.
