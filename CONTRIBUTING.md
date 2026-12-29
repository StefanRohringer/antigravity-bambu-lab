# Contributing & Release Guide

**Language:** **🇬🇧 English** | **[🇩🇪 Deutsch](docs/de/CONTRIBUTING.md)**

---

## 1. Core Architectural Invariants

1. **Immutable, Zero-Bytecode `${PLUGIN_ROOT}` (`plugins/bambu-lab/`)**: Never create `__pycache__/`, `*.pyc`, virtual environments, secrets, receipts, or scratch files inside `plugins/bambu-lab/`. Always invoke Python and pytest with `PYTHONDONTWRITEBYTECODE=1` and `-B`.
2. **Pure-Stdlib Cold Start**: `bambu_mcp_server.py`, `pre_print_safety_hook.py`, and `bambu_local_bridge.py` must boot cleanly on bare Python 3.10–3.13 stdlib without third-party wheels pre-installed.
3. **Zero Private Data & Zero Plaintext Secrets**: Never commit real printer IPs, serial numbers, LAN Access Codes, personal email addresses, or machine-specific `/home/<user>/` paths. Always commit using GitHub's privacy noreply address (`<id>+<handle>@users.noreply.github.com`).
4. **MIT License Cleanliness**: Never copy `AGPL-3.0` source files or profile JSONs from Bambu Studio / OrcaSlicer into this repository; interact with external slicers strictly across OS process and `.3mf` file boundaries.
5. **English Primary Codebase + Bilingual (`docs/de/`) Docs**: Keep all source code, schemas, rules, skills, and default `*.md` files in clean English, and maintain synchronized German editions in `README.de.md`, `docs/USER_GUIDE.de.md`, and `docs/de/*.md`.
6. **`AGENTS.md` Budget**: Keep `plugins/bambu-lab/rules/AGENTS.md` strictly under `24,000` bytes.

## 2. Semantic Versioning (`MAJOR.MINOR.PATCH`)

When bumping the release version (e.g. `1.0.0` → `1.1.0`), update all three files in lockstep (enforced automatically by `tests/unit/test_m1_manifests_and_rules.py`):
- `VERSION`
- `plugins/bambu-lab/plugin.json` (`"version"`)
- `pyproject.toml` (`version`)
- Document changes in `CHANGELOG.md` and `docs/de/CHANGELOG.md`, then tag the release commit as `vX.Y.Z`.

## 3. Pre-Commit Verification

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest tests/unit tests/integration
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/e2e/run_e2e.py --validate-suite
bash plugins/bambu-lab/scripts/install_global.sh --dry-run --verify
```
