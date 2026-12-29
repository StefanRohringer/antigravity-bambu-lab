# Entwicklungs- & Release-Leitfaden (Contributing)

**Sprache:** **[🇬🇧 English](../../CONTRIBUTING.md)** | **🇩🇪 Deutsch**

---

## 1. Zentrale Architektur-Invarianten

1. **Unveränderliches, Bytecode-freies `${PLUGIN_ROOT}` (`plugins/bambu-lab/`)**: Niemals `__pycache__/`, `*.pyc`, virtuelle Umgebungen, Secrets, Receipts oder temporäre Dateien unter `plugins/bambu-lab/` anlegen. Python und pytest stets mit `PYTHONDONTWRITEBYTECODE=1` und `-B` ausführen.
2. **Reiner Stdlib-Kaltstart**: `bambu_mcp_server.py`, `pre_print_safety_hook.py` und `bambu_local_bridge.py` müssen auf reinem Standard-Python (`3.10–3.13`) ohne vorinstallierte Drittanbieter-Pakete starten.
3. **Null private Daten & Null Klartext-Secrets**: Niemals echte Drucker-IPs, Seriennummern, LAN Access Codes, private E-Mail-Adressen oder lokale `/home/<nutzer>/`-Pfade committen. Für Git-Commits ausschließlich die GitHub-Noreply-Adresse verwenden.
4. **MIT-Lizenzreinheit**: Keinen `AGPL-3.0`-Quellcode und keine Profildateien aus Bambu Studio / OrcaSlicer ins Repository kopieren; externe Slicer ausschließlich über saubere Prozess- und `.3mf`-Dateigrenzen aufrufen.
5. **Englischer Code-Standard + deutsche Dokumentation (`docs/de/`)**: Quellcode, Schemas, Skills, Regeln und Standard-`*.md`-Dateien sind durchgängig auf Englisch; die deutsche Dokumentation wird synchron in `README.de.md`, `docs/USER_GUIDE.de.md` und `docs/de/*.md` gepflegt.
6. **`AGENTS.md`-Größenbudget**: `plugins/bambu-lab/rules/AGENTS.md` muss strikt unter `24.000` Bytes bleiben.

## 2. Semantische Versionierung (`MAJOR.MINOR.PATCH`)

Bei jedem Versionssprung (z. B. `1.0.0` → `1.1.0`) müssen folgende drei Dateien synchron aktualisiert werden (automatisch geprüft durch `tests/unit/test_m1_manifests_and_rules.py`):
- `VERSION`
- `plugins/bambu-lab/plugin.json` (`"version"`)
- `pyproject.toml` (`version`)
- Änderungen in `CHANGELOG.md` und `docs/de/CHANGELOG.md` eintragen und den Release-Commit mit `vX.Y.Z` taggen.

## 3. Pflichtprüfungen vor jedem Commit

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
bash plugins/bambu-lab/scripts/install_global.sh --dry-run --verify
```
