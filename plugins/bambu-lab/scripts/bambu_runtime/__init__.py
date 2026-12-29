"""Bambu Lab 3D Print Studio runtime core package (shared models, environment bootstrap, and secret vault)."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any


def _resolve_runtime_version() -> str:
    plugin_root = Path(__file__).resolve().parents[2]
    ver_file = plugin_root / "VERSION"
    if ver_file.is_file():
        txt = ver_file.read_text(encoding="utf-8").strip()
        if txt:
            return txt
    manifest = plugin_root / "plugin.json"
    if manifest.is_file():
        try:
            ver = json.loads(manifest.read_text(encoding="utf-8")).get("version")
            if isinstance(ver, str) and ver.strip():
                return ver.strip()
        except Exception:
            pass
    return "1.0.0"


__version__: str = _resolve_runtime_version()

_ENV_BOOTSTRAP_EXPORTS: tuple[str, ...] = (
    "EXCLUDED_PIP_PACKAGES",
    "REQUIRED_MODULE_IMPORTS",
    "RUNTIME_PIP_PACKAGES",
    "build_headless_subprocess_env",
    "discover_binaries",
    "ensure_runtime_venv",
    "find_uv_binary",
    "get_preferred_python",
    "probe_python_modules",
    "resolve_plugin_paths",
)

_MODELS_EXPORTS: tuple[str, ...] = (
    "DEFAULT_PRINTER_ID",
    "DEFAULT_PRINTER_MODEL",
    "DEFAULT_PRINTER_MODEL_ID",
    "EXTERNAL_SPOOL_TRAY_ID",
    "FORBIDDEN_RAW_SECRET_KEYS",
    "FORENSIC_3MF_CHECK_IDS",
    "GCODE_STATES",
    "HAS_PYDANTIC",
    "MODEL_NAME_TO_ID",
    "PART_INTENT_ARCHETYPES",
    "PRINTABILITY_CHECK_IDS",
    "REDACTED_PLACEHOLDER",
    "SLICER_BACKENDS",
    "TRANSPORT_MODES",
    "AmsTrayState",
    "BambuBaseModel",
    "CameraProtocol",
    "CoercedInt",
    "CoercedStr",
    "DiscoveredPrinter",
    "FilamentSlotRequirement",
    "ForensicSliceReceipt",
    "HmsFault",
    "HmsSeverity",
    "NormalizedModelArtifact",
    "PluginPaths",
    "PrintabilityCheckItem",
    "PrintabilityReport",
    "PrintDispatchOptions",
    "PrinterConfig",
    "PrinterLiveState",
    "PrinterModelSpec",
    "PrintJobResult",
    "PrintOutcomeRecord",
    "ProjectFileUrlScheme",
    "SliceAuditResult",
    "StrPath",
    "TransportMode",
    "ValidationError",
    "format_duration_s",
    "infer_printer_model_id",
    "is_sensitive_secret_key",
    "mask_serial",
    "parse_duration_seconds",
    "parse_weight_grams",
    "utc_now_iso",
)

_SECRET_STORE_EXPORTS: tuple[str, ...] = (
    "RAW_SECRET_CONFIG_FIELDS",
    "SENSITIVE_REDACT_DICT_KEYS",
    "STANDARD_ENV_FALLBACKS",
    "SecretStoreError",
    "delete_secret",
    "get_printer_credentials",
    "get_secret",
    "list_printer_configs",
    "load_printer_config",
    "normalize_secret_key",
    "redact_secrets",
    "save_printer_config",
    "set_secret",
    "store_secret",
)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    **{name: (".env_bootstrap", name) for name in _ENV_BOOTSTRAP_EXPORTS},
    **{name: (".models", name) for name in _MODELS_EXPORTS},
    **{name: (".secret_store", name) for name in _SECRET_STORE_EXPORTS},
}

__all__ = sorted(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(target[0], __name__)
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(__all__))
