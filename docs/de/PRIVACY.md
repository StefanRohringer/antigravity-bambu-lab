# Datenschutzerklärung (Privacy Policy) — 3D Print Studio for Bambu Lab (`bambu-lab`)

**Sprache:** **[🇬🇧 English](../../PRIVACY.md)** | **🇩🇪 Deutsch**  
**Stand:** 29. Dezember 2026 · **Autor:** Stefan Rohringer · **Lizenz:** [MIT](../../LICENSE)

`bambu-lab` ist ein quelloffenes **Local-First**-Hardware-Plugin für Google Antigravity. Der Plugin-Autor betreibt **keine eigenen Server, erhebt keinerlei Telemetrie- oder Analysedaten und erhält zu keinem Zeitpunkt Zugriff auf Nutzerdaten**.

---

## 1. Daten, die ausschließlich lokal auf deinem Gerät bleiben (`0 % Telemetrie`)

Alle Laufzeitdaten liegen ausschließlich lokal auf deinem Rechner unter `${PLUGIN_DATA}` (`~/.gemini/antigravity/plugin_data/bambu-lab` bzw. `~/.local/share/antigravity-bambu-lab`):

- **Drucker-Zugangscodes (`0600` verschlüsselt)**: Dein 8-stelliger Bambu LAN Access Code (sowie optionale Bridge-Tokens) wird über das lokale maskierte System-Passwortfenster (`prompt_access_code_gui=True`) oder unsichtbar im Terminal (`--set-access-code`) eingegeben und lokal per **Fernet (`AES-128-CBC + HMAC-SHA256`)** mit Dateirechten `0600` unter `${PLUGIN_DATA}/secrets/` gespeichert. Zugangscodes werden **niemals** an das KI-Modell gesendet und in allen Ausgaben automatisch zu `[REDACTED]` geschwärzt.
- **Seriennummern**: Vollständige 15-stellige Seriennummern bleiben im lokalen Tresor und werden in Tool-Antworten maskiert (`01P***123`).
- **3D-Modelle, Slices & Druckhistorie**: Erzeugte CAD-/Blender-Modelle, `.gcode.3mf`-Druckdateien, `ForensicSliceReceipt`-Prüfzertifikate und Kalibrierwerte (`print_history.jsonl`) verbleiben lokal auf deiner Festplatte.

## 2. Direkte lokale WLAN-/LAN-Kommunikation mit dem Drucker

Im `lan_direct`- und `local_bridge`-Modus kommuniziert dein Computer direkt im lokalen Heim-/Büronetzwerk mit deinem Bambu Lab 3D-Drucker (`TLS MQTT :8883`, `Implicit FTPS :990`, `RTSPS :322` / `TLS :6000`, `UDP SSDP :2021`/`:1990`), ohne Umweg über fremde Cloud-Server.

*(Nur wenn du optional `cloud_readonly` aktivierst, wird `api.bambulab.com` gemäß den Datenschutzbestimmungen von Bambu Lab kontaktiert.)*

## 3. Datenverarbeitung in Google Antigravity während einer Chat-Sitzung

Wenn du das Plugin im Chat von Google Antigravity nutzt, erhält das KI-Modell diejenigen Tool-Ergebnisse, die für deine Anfrage nötig sind — darunter Bauteilmaße, geschwärzte Drucker-Statuswerte (Temperaturen, Fortschritt, AMS-Filamenttypen, lokale IP, maskierte Seriennummer), 6-Ansichten-CAD-Vorschaubilder sowie **auf deine Anforderung hin aufgenommene Bauraum-Kamerabilder (`bambu_capture_camera_snapshot`)**.

> **Kamera-Hinweis:** Achte bei Druckern mit weitwinkliger Kamera darauf, dass sich beim Abruf eines Live-Kamerabilds keine unbeteiligten Personen oder vertraulichen Unterlagen im Sichtfeld hinter dem Druckbett befinden.

Für die Verarbeitung von Chat-Eingaben, Tool-Ausgaben und Bildern innerhalb von Google Antigravity und den Gemini-Modellen gelten die **[Google-Datenschutzerklärung](https://policies.google.com/privacy)** sowie die Bedingungen deines jeweiligen Antigravity-Tarifs.

## 4. Vollständige Löschung aller lokalen Plugin-Daten

Du kannst sämtliche lokal gespeicherten Zugangscodes, Druckerprofile, Zertifikate und Arbeitsdateien jederzeit rückstandslos löschen:

```bash
rm -rf ~/.gemini/antigravity/plugin_data/bambu-lab ~/.local/share/antigravity-bambu-lab
```
