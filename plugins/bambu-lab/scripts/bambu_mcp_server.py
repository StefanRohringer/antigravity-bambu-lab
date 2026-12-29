#!/usr/bin/env python3
"""Antigravity MCP JSON-RPC 2.0 `stdio` & `--cli` Server for the Bambu Lab 3D Printer Plugin."""

from __future__ import annotations

import argparse
import base64
import contextlib
import importlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import types
from typing import Any
import urllib.parse

# Enforce zero-bytecode immutability inside ${PLUGIN_ROOT} before any local package import.
sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_BOOT_UNEXPANDED_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_CORE_RUNTIME_MODULES: tuple[str, ...] = (
    "pydantic",
    "cryptography",
    "trimesh",
    "PIL",
    "shapely",
    "build123d",
    "OCP",
)


def _clean_boot_path(val: str | Path | None) -> str | None:
    if val is None:
        return None
    s = os.fspath(val).strip()
    if not s or "${" in s or _BOOT_UNEXPANDED_VAR_RE.search(s):
        return None
    return s


def _is_exec_file(path: Path) -> bool:
    try:
        return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))
    except OSError:
        return False


def _canonical_exe_no_leaf_deref(path: str | Path) -> str:
    """Resolve parent directory symlinks (e.g. macOS /var -> /private/var, Ubuntu /bin -> /usr/bin)
    WITHOUT dereferencing the leaf python3 symlink inside a venv."""
    p = Path(path).expanduser()
    try:
        parent_res = p.parent.resolve(strict=False)
    except OSError:
        parent_res = Path(os.path.abspath(str(p.parent)))
    return str(parent_res / p.name)


def _preparse_bootstrap_data_dir(argv: list[str]) -> Path:
    cli_val: str | None = None
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--data-dir" and i + 1 < n:
            cli_val = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--data-dir="):
            cli_val = tok.split("=", 1)[1]
        i += 1

    chosen = (
        _clean_boot_path(cli_val)
        or _clean_boot_path(os.environ.get("PLUGIN_DATA"))
        or _clean_boot_path(os.environ.get("ANTIGRAVITY_PLUGIN_DATA"))
    )
    if chosen is not None:
        return Path(chosen).expanduser()
    home = Path.home()
    agy_parent = home / ".gemini" / "antigravity" / "plugin_data"
    agy_dir = agy_parent / "bambu-lab"
    if agy_dir.is_dir() or agy_parent.is_dir():
        return agy_dir
    return home / ".local" / "share" / "antigravity-bambu-lab"


def _find_venv_python(venv_dir: Path) -> Path | None:
    if os.name == "nt":
        cands = (venv_dir / "Scripts" / "python.exe", venv_dir / "Scripts" / "python3.exe")
    else:
        cands = (venv_dir / "bin" / "python3", venv_dir / "bin" / "python")
    for c in cands:
        if _is_exec_file(c):
            return c
    return None


def _is_already_running_venv(venv_dir: Path, venv_py: Path) -> bool:
    try:
        if Path(sys.prefix).resolve(strict=False) == venv_dir.resolve(strict=False):
            return True
    except OSError:
        pass
    return _canonical_exe_no_leaf_deref(venv_py) == _canonical_exe_no_leaf_deref(sys.executable)


def _missing_core_runtime_modules() -> list[str]:
    missing: list[str] = []
    for mod_name in _CORE_RUNTIME_MODULES:
        try:
            if importlib.util.find_spec(mod_name) is None:
                missing.append(mod_name)
        except Exception:
            missing.append(mod_name)
    return missing


def _reexec_into_python(target_py: Path) -> None:
    re_env = dict(os.environ)
    re_env["_BAMBU_MCP_REEXEC"] = "1"
    re_env["PYTHONDONTWRITEBYTECODE"] = "1"
    os.execve(str(target_py), [str(target_py), "-B", *sys.argv], re_env)


def _probe_host_python_has_core_modules(cand_py: Path) -> bool:
    probe_code = (
        "import importlib.util, sys\n"
        f"mods = {_CORE_RUNTIME_MODULES!r}\n"
        "def _has(m):\n"
        "    try:\n"
        "        return importlib.util.find_spec(m) is not None\n"
        "    except Exception:\n"
        "        return False\n"
        "sys.exit(0 if all(_has(m) for m in mods) else 1)\n"
    )
    sub_env = dict(os.environ)
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [str(cand_py), "-B", "-c", probe_code],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5.0,
            check=False,
            env=sub_env,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _maybe_bootstrap_reexec() -> None:
    if os.environ.get("_BAMBU_MCP_REEXEC") == "1":
        return

    # 1. Explicit BAMBU_PYTHON override
    raw_bambu_py = _clean_boot_path(os.environ.get("BAMBU_PYTHON"))
    if raw_bambu_py is not None:
        bambu_py = Path(raw_bambu_py).expanduser()
        if _is_exec_file(bambu_py):
            maybe_venv = bambu_py.parent.parent
            try:
                is_venv = (maybe_venv / "pyvenv.cfg").is_file()
            except OSError:
                is_venv = False
            already = (
                _is_already_running_venv(maybe_venv, bambu_py)
                if is_venv
                else (_canonical_exe_no_leaf_deref(bambu_py) == _canonical_exe_no_leaf_deref(sys.executable))
            )
            if not already:
                _reexec_into_python(bambu_py)
            return

    # 2. Unconditional re-exec into <resolved_data_dir>/venv when it exists
    try:
        boot_data_dir = _preparse_bootstrap_data_dir(sys.argv[1:])
        venv_dir = boot_data_dir / "venv"
        venv_py = _find_venv_python(venv_dir)
    except OSError:
        venv_dir = None
        venv_py = None

    if venv_dir is not None and venv_py is not None:
        if not _is_already_running_venv(venv_dir, venv_py):
            _reexec_into_python(venv_py)
        return

    # If venv_dir already exists (even if incomplete), host fallback is disabled, or current python already has deps, stay here
    try:
        venv_dir_exists = venv_dir.exists() if venv_dir is not None else False
    except OSError:
        venv_dir_exists = False
    if (
        venv_dir_exists
        or os.environ.get("BAMBU_DISABLE_HOST_PYTHON_FALLBACK") == "1"
        or not _missing_core_runtime_modules()
    ):
        return

    # 3. Portable host Python fallback (PATH, /opt/homebrew/bin, /usr/local/bin, $PYENV_ROOT/shims, ~/.pyenv/shims)
    search_dirs: list[Path] = []
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if raw_dir.strip():
            search_dirs.append(Path(raw_dir.strip()).expanduser())
    search_dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    pyenv_root = _clean_boot_path(os.environ.get("PYENV_ROOT"))
    if pyenv_root is not None:
        search_dirs.append(Path(pyenv_root).expanduser() / "shims")
    with contextlib.suppress(OSError, RuntimeError):
        search_dirs.append(Path.home() / ".pyenv" / "shims")

    seen_keys: set[str] = {_canonical_exe_no_leaf_deref(sys.executable)}
    probed = 0
    py_names = ("python3.12", "python3.13", "python3.11", "python3.10", "python3", "python")
    for sdir in search_dirs:
        for name in py_names:
            cand = sdir / name
            if not _is_exec_file(cand):
                continue
            ckey = _canonical_exe_no_leaf_deref(cand)
            if ckey in seen_keys:
                continue
            seen_keys.add(ckey)
            probed += 1
            if _probe_host_python_has_core_modules(cand):
                _reexec_into_python(cand)
            if probed >= 8:
                return


if __name__ == "__main__":
    _maybe_bootstrap_reexec()

_THIS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = _THIS_DIR
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from bambu_runtime.env_bootstrap import (  # noqa: E402
    discover_binaries,
    ensure_runtime_venv,
    probe_python_modules,
    resolve_plugin_paths,
)
from bambu_runtime.models import (  # noqa: E402
    DEFAULT_PRINTER_ID,
    DEFAULT_PRINTER_MODEL,
    REDACTED_PLACEHOLDER,
    ValidationError as ModelsValidationError,
    infer_printer_model_id,
    is_sensitive_secret_key,
)

UI_STUDIO_VIEWER_URI = "ui://bambu-lab/studio-viewer"
UI_SAFETY_CARD_URI = "ui://bambu-lab/safety-card"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def _resolve_server_version() -> str:
    manifest_path = _THIS_DIR.parent / "plugin.json"
    with contextlib.suppress(Exception):
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        ver = raw.get("version")
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    return "1.0.0"


def _scan_bambu_runtime_max_mtime_ns(runtime_dir: Path | None = None) -> int:
    target_dir = (SCRIPTS_DIR / "bambu_runtime") if runtime_dir is None else runtime_dir
    max_ns = 0
    with contextlib.suppress(OSError):
        if target_dir.is_dir():
            for py_file in target_dir.rglob("*.py"):
                with contextlib.suppress(OSError):
                    st_ns = py_file.stat().st_mtime_ns
                    if st_ns > max_ns:
                        max_ns = st_ns
    return max_ns


SERVER_VERSION: str = _resolve_server_version()
_FLEET_REGISTRY_MOD: Any = None
_LAST_RUNTIME_MTIME_NS: int = _scan_bambu_runtime_max_mtime_ns()


def _maybe_hot_reload_bambu_runtime() -> bool:
    """Hot-reload `bambu_runtime.*` in-place when on-disk `.py` mtime increases (zero App restart on upgrade)."""
    global _LAST_RUNTIME_MTIME_NS, _FLEET_REGISTRY_MOD, SERVER_VERSION
    global discover_binaries, ensure_runtime_venv, probe_python_modules, resolve_plugin_paths
    global DEFAULT_PRINTER_ID, DEFAULT_PRINTER_MODEL, REDACTED_PLACEHOLDER
    global ModelsValidationError, infer_printer_model_id, is_sensitive_secret_key

    cur_mtime_ns = _scan_bambu_runtime_max_mtime_ns()
    if cur_mtime_ns <= 0:
        return False
    if _LAST_RUNTIME_MTIME_NS == 0:
        _LAST_RUNTIME_MTIME_NS = cur_mtime_ns
        return False
    if cur_mtime_ns <= _LAST_RUNTIME_MTIME_NS:
        return False

    _LAST_RUNTIME_MTIME_NS = cur_mtime_ns
    sys.dont_write_bytecode = True
    importlib.invalidate_caches()
    for mod_key in list(sys.modules):
        if mod_key == "bambu_runtime" or mod_key.startswith("bambu_runtime."):
            sys.modules.pop(mod_key, None)
    _FLEET_REGISTRY_MOD = None
    SERVER_VERSION = _resolve_server_version()

    with contextlib.suppress(Exception):
        from bambu_runtime import env_bootstrap as _eb
        from bambu_runtime import models as _md

        discover_binaries = _eb.discover_binaries
        ensure_runtime_venv = _eb.ensure_runtime_venv
        probe_python_modules = _eb.probe_python_modules
        resolve_plugin_paths = _eb.resolve_plugin_paths
        DEFAULT_PRINTER_ID = _md.DEFAULT_PRINTER_ID
        DEFAULT_PRINTER_MODEL = _md.DEFAULT_PRINTER_MODEL
        REDACTED_PLACEHOLDER = _md.REDACTED_PLACEHOLDER
        ModelsValidationError = _md.ValidationError
        infer_printer_model_id = _md.infer_printer_model_id
        is_sensitive_secret_key = _md.is_sensitive_secret_key
    return True


def _load_fleet_registry() -> Any:
    """Import `fleet_registry` normally, or load directly from file when 3rd-party wheels are not yet installed."""
    global _FLEET_REGISTRY_MOD
    if _FLEET_REGISTRY_MOD is not None:
        return _FLEET_REGISTRY_MOD
    try:
        from bambu_runtime.slicer_pipeline import fleet_registry as mod

        _FLEET_REGISTRY_MOD = mod
        return mod
    except ModuleNotFoundError:
        import bambu_runtime  # noqa: F401 - ensure parent package is registered

        fleet_path = _THIS_DIR / "bambu_runtime" / "slicer_pipeline" / "fleet_registry.py"
        pkg_name = "bambu_runtime.slicer_pipeline"
        mod_name = "bambu_runtime.slicer_pipeline.fleet_registry"
        pkg_stub: types.ModuleType | None = None
        if pkg_name not in sys.modules:
            pkg_stub = types.ModuleType(pkg_name)
            pkg_stub.__path__ = [str(fleet_path.parent)]  # type: ignore[attr-defined]
            pkg_stub.__package__ = pkg_name
            sys.modules[pkg_name] = pkg_stub
        try:
            spec = importlib.util.spec_from_file_location(mod_name, fleet_path)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Cannot load fleet_registry from {fleet_path}")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            if pkg_stub is not None and sys.modules.get(pkg_name) is pkg_stub:
                sys.modules.pop(pkg_name, None)
        _FLEET_REGISTRY_MOD = mod
        return mod


class ToolInputError(RuntimeError):
    """Structured tool argument validation error."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def _require_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise ToolInputError("INVALID_ARGUMENT_TYPE", f"`{name}` must be a boolean (`true` or `false`).")
    return val


def _require_optional_port(val: Any, name: str) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 1 or val > 65535:
        raise ToolInputError("INVALID_PORT", f"`{name}` must be an integer port in 1..65535 (got {val!r}).")
    return val


def _reject_unknown_kwargs(tool_name: str, args: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise ToolInputError(
            "UNKNOWN_TOOL_ARGUMENTS",
            f"Unknown argument(s) for {tool_name}: {', '.join(extra)}.",
        )


def _parse_nozzle_mm_value(raw_val: Any, source_label: str) -> float:
    val = raw_val
    if isinstance(val, (list, tuple)):
        if not val:
            raise ToolInputError("INVALID_NOZZLE_DIAMETER", f"`{source_label}` list must not be empty.")
        val = val[0]
    if isinstance(val, str):
        first_tok = val.split(";")[0].split(",")[0].strip().lower()
        if first_tok.endswith("mm"):
            first_tok = first_tok[:-2].strip()
        val = first_tok
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise ToolInputError(
            "INVALID_NOZZLE_DIAMETER",
            f"`{source_label}` must be a positive nozzle diameter in mm (got {raw_val!r}).",
        )
    try:
        parsed = float(val)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ToolInputError(
            "INVALID_NOZZLE_DIAMETER",
            f"`{source_label}` must be a finite number in mm (got {raw_val!r}).",
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ToolInputError(
            "INVALID_NOZZLE_DIAMETER",
            f"`{source_label}` must be a positive finite diameter in mm (got {raw_val!r}).",
        )
    return round(parsed, 3)


def _resolve_slice_nozzle_diameter_mm(arguments: dict[str, Any], *, data_dir: str | Path | None) -> float:
    """Resolve `nozzle_diameter_mm` across 4 tiers: explicit arg -> overrides['nozzle_diameter'] -> printer config -> 0.4."""
    if arguments.get("nozzle_diameter_mm") is not None:
        return _parse_nozzle_mm_value(arguments["nozzle_diameter_mm"], "nozzle_diameter_mm")

    overrides = arguments.get("overrides")
    if isinstance(overrides, dict) and overrides.get("nozzle_diameter") is not None:
        return _parse_nozzle_mm_value(overrides["nozzle_diameter"], "overrides.nozzle_diameter")

    with contextlib.suppress(Exception):
        from bambu_runtime.secret_store import list_printer_configs

        target_mid = infer_printer_model_id(
            str(arguments.get("printer_model") or DEFAULT_PRINTER_MODEL),
            fallback="",
        )
        for cfg in list_printer_configs(data_dir=data_dir):
            cfg_mid = infer_printer_model_id(
                str(cfg.get("model_id") or cfg.get("printer_model") or ""),
                fallback="",
            )
            if target_mid and cfg_mid == target_mid and cfg.get("nozzle_diameter_mm") is not None:
                return _parse_nozzle_mm_value(cfg["nozzle_diameter_mm"], "configured_printer.nozzle_diameter_mm")

    return 0.4


# ---------------------------------------------------------------------------
# Canonical 14 MCP Tool Definitions (Schemas + SEP-1865 UI Metadata)
# ---------------------------------------------------------------------------

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "bambu_setup_environment",
        "description": "Initialize ${PLUGIN_DATA} runtime directories, verify CAD/mesh/slicer Python libraries & CLI binaries, and list supported Bambu Lab fleet models.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "install_missing_python_deps": {
                    "type": "boolean",
                    "default": False,
                    "description": "Install missing runtime Python packages into ${PLUGIN_DATA}/venv if needed.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_configure_printer",
        "description": "Save a redacted Bambu Lab printer profile (lan_direct, local_bridge, offline_3mf, cloud_readonly) and encrypt secrets from environment variables into ${PLUGIN_DATA}/secrets/ (0600).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "printer_id": {"type": "string", "default": "default"},
                "printer_model": {"type": "string", "default": "Bambu Lab P2S"},
                "transport_mode": {
                    "type": "string",
                    "enum": ["lan_direct", "local_bridge", "offline_3mf", "cloud_readonly"],
                    "default": "offline_3mf",
                },
                "printer_ip": {"type": ["string", "null"], "default": None},
                "serial": {"type": ["string", "null"], "default": None},
                "access_code_env": {"type": "string", "default": "BAMBU_LAN_ACCESS_CODE"},
                "bridge_url": {"type": ["string", "null"], "default": None},
                "bridge_token_env": {"type": "string", "default": "BAMBU_BRIDGE_TOKEN"},
                "export_dir": {"type": ["string", "null"], "default": None},
                "ams_enabled": {"type": "boolean", "default": True},
                "nozzle_diameter_mm": {"type": "number", "default": 0.4},
                "ftps_port": {"type": ["integer", "null"], "default": None},
                "mqtt_port": {"type": ["integer", "null"], "default": None},
                "camera_port": {"type": ["integer", "null"], "default": None},
                "rotate_access_code": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Purge any previously vaulted LAN Access Code for this printer_id (preserving existing IP/model/mode "
                        "when omitted) before storing a new code."
                    ),
                },
                "prompt_access_code_gui": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Open a native local OS masked password dialog (zenity / kdialog / macOS osascript / tkinter / 127.0.0.1 pairing form) "
                        "to encrypt the 8-character Bambu LAN Access Code directly into ${PLUGIN_DATA}/secrets/ (0600) with ZERO chat plaintext, "
                        "ZERO <credential-card> key collisions, and ZERO Antigravity App restart."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_discover_printers",
        "description": "Auto-discover Bambu Lab 3D printers on the local network via UDP SSDP (urn:bambulab-com:device:3dprinter:1).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_seconds": {"type": "number", "default": 2.0},
                "ssdp_port": {"type": ["integer", "null"], "default": 2021},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_get_printer_state",
        "description": "Query live Bambu Lab printer status, temperatures, AMS / external spool trays, HMS fault codes, and LAN Developer Mode readiness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "printer_id": {"type": "string", "default": "default"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_capture_camera_snapshot",
        "description": "Capture a live chamber/build-plate JPEG snapshot via RTSPS (:322 on P2S/X1/H2) or TLS binary stream (:6000 on P1/A1).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "printer_id": {"type": "string", "default": "default"},
                "output_path": {"type": ["string", "null"], "default": None},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_generate_parametric_cad",
        "description": "Generate mechanical parametric 3D geometry in millimeters using build123d, cadquery, openscad, or freecad, exporting .stl, .3mf, and .step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "enum": ["build123d", "cadquery", "openscad", "freecad"]},
                "code": {"type": "string"},
                "part_name": {"type": "string"},
                "parameters": {"type": ["object", "null"], "default": None},
                "output_dir": {"type": ["string", "null"], "default": None},
            },
            "required": ["engine", "code", "part_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_blender_headless_build",
        "description": "Run headless Blender (blender -b --factory-startup) with automatic millimeter scaling and bmesh 2-manifold cleanup.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "python_code": {"type": "string"},
                "part_name": {"type": "string"},
                "blend_file": {"type": ["string", "null"], "default": None},
                "target_mm_extents": {
                    "type": ["array", "null"],
                    "items": {"type": "number"},
                    "default": None,
                },
                "output_dir": {"type": ["string", "null"], "default": None},
            },
            "required": ["python_code", "part_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_ingest_and_verify_model",
        "description": "Normalize any 3D file (.step/.stp/.3mf/.stl/.obj/.glb/.gltf/.ply/.blend/.scad/.FCStd), run 10-point printability & bed-fit QA, and render a 6-panel visual contact sheet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string"},
                "printer_model": {"type": "string", "default": "Bambu Lab P2S"},
                "quantity": {"type": "integer", "default": 1},
                "auto_orient": {"type": "boolean", "default": True},
                "auto_repair": {"type": "boolean", "default": True},
                "output_dir": {"type": ["string", "null"], "default": None},
            },
            "required": ["input_path"],
            "additionalProperties": False,
        },
        "_meta": {
            "ui": {
                "resourceUri": UI_STUDIO_VIEWER_URI,
                "visibility": ["model", "app"],
            },
            "ui/resourceUri": UI_STUDIO_VIEWER_URI,
            "fileEntrypoint": {"extensions": [".3mf", ".stl", ".step"]},
            "extensions": [".3mf", ".stl", ".step"],
        },
    },
    {
        "name": "bambu_auto_slice_and_audit",
        "description": "Flatten 3-layer BBL JSON presets, apply 8-intent slicing heuristics, slice to .gcode.3mf, run 10-point 3MF forensic checks, and seal a cryptographic ForensicSliceReceipt (slice_sha256).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string"},
                "printer_model": {"type": "string", "default": "Bambu Lab P2S"},
                "part_intent": {
                    "type": "string",
                    "enum": [
                        "draft",
                        "standard",
                        "structural",
                        "fine_detail",
                        "flexible_tpu",
                        "high_temp_engineering",
                        "watertight_container",
                        "multi_color_batch",
                    ],
                    "default": "standard",
                },
                "filament_preset": {"type": ["string", "null"], "default": None},
                "filament_colors": {"type": ["array", "null"], "items": {"type": "string"}, "default": None},
                "quantity": {"type": "integer", "default": 1},
                "overrides": {"type": ["object", "null"], "default": None},
                "output_dir": {"type": ["string", "null"], "default": None},
                "nozzle_diameter_mm": {
                    "type": ["number", "null"],
                    "default": None,
                    "description": "Optional nozzle diameter in mm (0.2, 0.4, 0.6, 0.8); falls back to overrides['nozzle_diameter'], configured printer nozzle_diameter_mm, or 0.4.",
                },
            },
            "required": ["model_path"],
            "additionalProperties": False,
        },
        "_meta": {
            "ui": {
                "resourceUri": UI_SAFETY_CARD_URI,
                "visibility": ["model", "app"],
            },
            "ui/resourceUri": UI_SAFETY_CARD_URI,
            "fileEntrypoint": {"extensions": [".3mf"]},
            "extensions": [".3mf"],
        },
    },
    {
        "name": "bambu_render_ui_preview",
        "description": "Render zero-CDN CSP-compliant interactive HTML (plate_viewer_3d or safety_approval_card) with interactive EN/DE language toggle fitting <= 420px inline <agent-embed> height budget.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["plate_viewer_3d", "safety_approval_card"]},
                "slice_sha256": {"type": ["string", "null"], "default": None},
                "model_artifact_json": {"type": ["object", "null"], "default": None},
                "printer_id": {"type": "string", "default": "default"},
                "output_html_path": {"type": ["string", "null"], "default": None},
                "language": {
                    "type": "string",
                    "enum": ["en", "de"],
                    "default": "en",
                    "description": "Initial display language ('en' English or 'de' Deutsch); users can also toggle EN/DE live inside the widget.",
                },
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
        "_meta": {
            "ui": {
                "resourceUri": UI_STUDIO_VIEWER_URI,
                "visibility": ["model", "app"],
            },
            "ui/resourceUri": UI_STUDIO_VIEWER_URI,
        },
    },
    {
        "name": "bambu_start_print",
        "description": "Dispatch a forensically verified .gcode.3mf (slice_sha256) to a Bambu Lab printer after mandatory human_confirmed=True safety confirmation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slice_sha256": {"type": "string"},
                "printer_id": {"type": "string", "default": "default"},
                "use_ams": {"type": "boolean", "default": True},
                "ams_slot_mapping": {"type": ["array", "null"], "items": {"type": "integer"}, "default": None},
                "bed_leveling": {"type": "boolean", "default": True},
                "flow_cali": {"type": "boolean", "default": True},
                "timelapse": {"type": "boolean", "default": False},
                "human_confirmed": {"type": "boolean", "default": False},
            },
            "required": ["slice_sha256"],
            "additionalProperties": False,
        },
        "_meta": {
            "ui": {
                "resourceUri": UI_SAFETY_CARD_URI,
                "visibility": ["model", "app"],
            },
            "ui/resourceUri": UI_SAFETY_CARD_URI,
        },
    },
    {
        "name": "bambu_control_print",
        "description": "Send QoS-1 print control commands: pause, resume, stop, set_speed (1..4), light_on, light_off, or skip_objects.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["pause", "resume", "stop", "set_speed", "light_on", "light_off", "skip_objects"],
                },
                "printer_id": {"type": "string", "default": "default"},
                "value": {
                    "type": ["string", "integer", "array", "null"],
                    "default": None,
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_export_offline_3mf",
        "description": "Export a verified .gcode.3mf (+ .stl) into druckdateien/<part_id>_v<version>.gcode.3mf for Air-Gap / local Bambu Studio handoff (optionally opening it directly in Bambu Studio) with optional Google Drive upload.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slice_sha256": {"type": "string"},
                "part_id": {"type": "string"},
                "version": {"type": "integer", "default": 1},
                "export_dir": {"type": ["string", "null"], "default": None},
                "upload_gdrive_folder_id": {"type": ["string", "null"], "default": None},
                "open_in_bambu_studio": {
                    "type": "boolean",
                    "default": False,
                    "description": "Launch local Bambu Studio (or OrcaSlicer) detached with the verified .gcode.3mf loaded (ideal for stick-less P2S eMMC or Cloud Mode printing on Linux & macOS).",
                },
                "open_in_bambu_connect": {
                    "type": "boolean",
                    "default": False,
                    "description": "Open the official bambu-connect://import-file?path=...&name=...&version=1.0.0 URL scheme (supported on macOS 13+; Linux Bambu Connect is still in development by Bambu Lab).",
                },
            },
            "required": ["slice_sha256", "part_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bambu_record_print_outcome",
        "description": "Record empirical post-print metrics (gedruckt ok/fehl, actual weight in grams, actual duration e.g. '1h50', dimensional delta) to calibrate estimates and advise fixes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string"},
                "actual_weight_g": {"type": ["number", "string", "null"], "default": None},
                "actual_duration_str": {"type": ["string", "null"], "default": None},
                "failure_mode": {"type": ["string", "null"], "default": None},
                "dimensional_delta_mm": {"type": ["number", "null"], "default": None},
                "slice_sha256": {"type": ["string", "null"], "default": None},
            },
            "required": ["job_id", "status"],
            "additionalProperties": False,
        },
    },
]

TOOL_SCHEMA_MAP: dict[str, dict[str, Any]] = {t["name"]: t for t in TOOL_DEFINITIONS}


# ---------------------------------------------------------------------------
# Same-Session Bare-Stdlib -> `${PLUGIN_DATA}/venv` Delegation Helpers
# ---------------------------------------------------------------------------


def _ensure_or_resolve_venv_for_delegation(
    data_dir: str | Path | None,
) -> tuple[Path | None, Path, str | None]:
    """Locate `<data_dir>/venv` (e.g. provisioned earlier in the same live `stdio` session)
    or auto-bootstrap it if `BAMBU_AUTO_BOOTSTRAP_VENV == '1'`."""
    paths = resolve_plugin_paths(data_dir, initialize=False)
    if os.environ.get("_BAMBU_VENV_DELEGATED") == "1":
        return None, paths.venv_dir, None

    venv_py = _find_venv_python(paths.venv_dir)
    if venv_py is not None and not _is_already_running_venv(paths.venv_dir, venv_py):
        return venv_py, paths.venv_dir, None

    if os.environ.get("BAMBU_AUTO_BOOTSTRAP_VENV") == "1":
        with contextlib.redirect_stdout(sys.stderr):
            report = ensure_runtime_venv(paths.data_dir, install_missing=True)
        venv_py = _find_venv_python(paths.venv_dir)
        if report.get("ready") and venv_py is not None and not _is_already_running_venv(paths.venv_dir, venv_py):
            return venv_py, paths.venv_dir, None
        return None, paths.venv_dir, str(report.get("error") or "Auto-bootstrap did not complete.")

    return None, paths.venv_dir, None


def _delegate_tool_via_venv_cli(
    venv_py: Path,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    data_dir: str | Path | None,
) -> dict[str, Any]:
    """Delegate a tool call to `<venv_py> -B bambu_mcp_server.py --cli ...` inside a live `stdio` session."""
    cmd = [str(venv_py), "-B", str(Path(__file__).resolve())]
    if data_dir is not None:
        cmd.extend(["--data-dir", str(data_dir)])
    cmd.extend(["--cli", tool_name, "--args-json", json.dumps(arguments)])

    sub_env = dict(os.environ)
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["_BAMBU_MCP_REEXEC"] = "1"
    sub_env["_BAMBU_VENV_DELEGATED"] = "1"

    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=580.0,
        check=False,
        env=sub_env,
    )
    if proc.stderr:
        sys.stderr.write(proc.stderr)
        sys.stderr.flush()

    stdout_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not stdout_lines:
        raise ToolInputError(
            "DELEGATED_TOOL_ERROR",
            f"Delegated tool `{tool_name}` returned empty response (exit {proc.returncode}).",
        )
    try:
        envelope = json.loads(stdout_lines[-1])
    except json.JSONDecodeError as exc:
        raise ToolInputError(
            "DELEGATED_TOOL_ERROR",
            f"Delegated tool `{tool_name}` emitted non-JSON response: {exc}",
        ) from exc

    if isinstance(envelope, dict) and envelope.get("ok") is True and isinstance(envelope.get("result"), dict):
        return envelope["result"]
    if isinstance(envelope, dict):
        raise ToolInputError(
            str(envelope.get("error_code") or "DELEGATED_TOOL_ERROR"),
            str(envelope.get("message") or f"Delegated tool `{tool_name}` failed."),
        )
    raise ToolInputError("DELEGATED_TOOL_ERROR", f"Unexpected delegated response for `{tool_name}`.")


def _delegate_resource_read_via_venv(
    venv_py: Path,
    uri: str,
    *,
    data_dir: str | Path | None,
) -> str:
    """Delegate SEP-1865 `ui://` HTML resource rendering to `<venv_py> -B` inside a live `stdio` session."""
    helper_code = (
        "import contextlib, io, json, sys\n"
        "sys.dont_write_bytecode = True\n"
        "scripts_dir, uri, raw_dd = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "sys.path.insert(0, scripts_dir)\n"
        "dd = raw_dd if raw_dd else None\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    if uri == 'ui://bambu-lab/studio-viewer':\n"
        "        from bambu_runtime.ui_templates.plate_viewer import render_sep1865_studio_viewer_resource\n"
        "        html_txt = render_sep1865_studio_viewer_resource(dd)\n"
        "    else:\n"
        "        from bambu_runtime.ui_templates.safety_card import render_sep1865_safety_card_resource\n"
        "        html_txt = render_sep1865_safety_card_resource(dd)\n"
        "sys.stdout.write(json.dumps({'html': html_txt}) + '\\n')\n"
    )
    sub_env = dict(os.environ)
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["_BAMBU_MCP_REEXEC"] = "1"
    sub_env["_BAMBU_VENV_DELEGATED"] = "1"

    proc = subprocess.run(
        [
            str(venv_py),
            "-B",
            "-c",
            helper_code,
            str(_THIS_DIR),
            uri,
            str(data_dir) if data_dir is not None else "",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
        env=sub_env,
    )
    if proc.stderr:
        sys.stderr.write(proc.stderr)
        sys.stderr.flush()
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if proc.returncode != 0 or not lines:
        raise RuntimeError(f"Delegated resource read failed for {uri} (exit {proc.returncode}).")
    doc = json.loads(lines[-1])
    return str(doc["html"])


# ---------------------------------------------------------------------------
# Unified 14-Tool Execution Dispatcher
# ---------------------------------------------------------------------------


def dispatch_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Execute one of the 14 canonical `bambu_*` tools and return a JSON-serializable redacted dict."""
    if not isinstance(tool_name, str) or tool_name not in TOOL_SCHEMA_MAP:
        raise ToolInputError(
            "UNKNOWN_TOOL",
            f"Unknown tool {tool_name!r}. Valid tools: {', '.join(TOOL_SCHEMA_MAP.keys())}.",
        )
    if not isinstance(arguments, dict):
        raise ToolInputError("INVALID_ARGUMENTS_OBJECT", "Tool `arguments` must be a JSON object.")

    schema_props = set(TOOL_SCHEMA_MAP[tool_name]["inputSchema"]["properties"].keys())
    _reject_unknown_kwargs(tool_name, arguments, schema_props)
    required_keys = TOOL_SCHEMA_MAP[tool_name]["inputSchema"].get("required", [])
    for rk in required_keys:
        if rk not in arguments or arguments[rk] is None:
            raise ToolInputError("MISSING_REQUIRED_ARGUMENT", f"Missing required argument `{rk}` for {tool_name}.")

    if tool_name == "bambu_setup_environment":
        install_deps = _require_bool(arguments.get("install_missing_python_deps", False), "install_missing_python_deps")
        paths = resolve_plugin_paths(data_dir, initialize=True)
        venv_report = ensure_runtime_venv(paths.data_dir, install_missing=install_deps)
        modules = venv_report.get("modules") or probe_python_modules(None)
        binaries = discover_binaries(paths.data_dir)
        fleet = [s.to_dict() for s in _load_fleet_registry().list_fleet_specs()]
        return {
            "plugin_version": SERVER_VERSION,
            "data_dir": str(paths.data_dir),
            "plugin_root": str(paths.plugin_root),
            "paths": paths.to_dict(),
            "modules": modules,
            "python_modules": modules,
            "binaries": binaries,
            "builtin_planar_slicer": True,
            "supported_printers": fleet,
            "default_printer_model": DEFAULT_PRINTER_MODEL,
            "ready": bool(venv_report.get("ready", True)),
            "venv": venv_report,
        }

    # For all 13 non-setup tools: if current interpreter is bare stdlib Python, transparently delegate to
    # `${PLUGIN_DATA}/venv` if it now exists (e.g. provisioned earlier in the same live `stdio` session)!
    missing_mods = _missing_core_runtime_modules()
    if missing_mods:
        venv_py, venv_dir, boot_err = _ensure_or_resolve_venv_for_delegation(data_dir)
        if venv_py is not None:
            return _delegate_tool_via_venv_cli(venv_py, tool_name, arguments, data_dir=data_dir)
        extra_note = f" Auto-bootstrap error: {boot_err}" if boot_err else ""
        raise ToolInputError(
            "MISSING_RUNTIME_DEPENDENCIES",
            f"Tool `{tool_name}` requires Bambu runtime Python packages missing from `{sys.executable}` "
            f"({', '.join(missing_mods)}). Run `bambu_setup_environment` with "
            f"`{{\"install_missing_python_deps\": true}}` (or `install_global.sh --bootstrap`) to provision `{venv_dir}`.{extra_note}",
        )

    if tool_name == "bambu_configure_printer":
        from bambu_runtime.secret_store import load_printer_config
        from bambu_runtime.transports import configure_printer_profile

        rot_ac = _require_bool(arguments.get("rotate_access_code", False), "rotate_access_code")
        prompt_gui = _require_bool(arguments.get("prompt_access_code_gui", False), "prompt_access_code_gui")
        keep_prior = rot_ac or prompt_gui
        pid_arg = arguments.get("printer_id", DEFAULT_PRINTER_ID)
        prior_cfg: dict[str, Any] = {}
        if keep_prior and isinstance(pid_arg, str) and pid_arg.strip():
            with contextlib.suppress(Exception):
                prior_cfg = load_printer_config(pid_arg, data_dir=data_dir, include_serial=True) or {}

        def _pick(key: str, default_val: Any = None) -> Any:
            if key in arguments:
                return arguments[key]
            if keep_prior and key in prior_cfg and prior_cfg[key] is not None:
                return prior_cfg[key]
            return default_val

        ams_en = _require_bool(_pick("ams_enabled", True), "ams_enabled")
        fp = _require_optional_port(_pick("ftps_port"), "ftps_port")
        mp = _require_optional_port(_pick("mqtt_port"), "mqtt_port")
        cp = _require_optional_port(_pick("camera_port"), "camera_port")
        ac_env_val = arguments["access_code_env"] if "access_code_env" in arguments else (
            "BAMBU_LAN_ACCESS_CODE" if prompt_gui else _pick("access_code_env", "BAMBU_LAN_ACCESS_CODE")
        )
        default_mode = "lan_direct" if (prompt_gui and (_pick("printer_ip") is not None)) else "offline_3mf"
        return configure_printer_profile(
            printer_id=pid_arg,
            printer_model=_pick("printer_model", DEFAULT_PRINTER_MODEL),
            transport_mode=_pick("transport_mode", default_mode),
            printer_ip=_pick("printer_ip"),
            serial=_pick("serial"),
            access_code_env=ac_env_val,
            bridge_url=_pick("bridge_url"),
            bridge_token_env=_pick("bridge_token_env", "BAMBU_BRIDGE_TOKEN"),
            export_dir=_pick("export_dir"),
            ams_enabled=ams_en,
            nozzle_diameter_mm=_pick("nozzle_diameter_mm", 0.4),
            ftps_port=fp,
            mqtt_port=mp,
            camera_port=cp,
            rotate_access_code=rot_ac,
            prompt_access_code_gui=prompt_gui,
            data_dir=data_dir,
        )

    if tool_name == "bambu_discover_printers":
        from bambu_runtime.transports import discover_bambu_printers

        timeout_s = arguments.get("timeout_seconds", 2.0)
        ssdp_p = arguments.get("ssdp_port", None)
        found = discover_bambu_printers(timeout_seconds=timeout_s, ssdp_port=ssdp_p)
        return {
            "printers": [p.to_dict() for p in found],
            "count": len(found),
        }

    if tool_name == "bambu_get_printer_state":
        from bambu_runtime.transports import get_printer_live_state

        pid = arguments.get("printer_id", DEFAULT_PRINTER_ID)
        if not isinstance(pid, str) or not pid.strip():
            raise ToolInputError("INVALID_PRINTER_ID", "`printer_id` must be a non-empty string.")
        return get_printer_live_state(printer_id=pid, data_dir=data_dir).to_dict()

    if tool_name == "bambu_capture_camera_snapshot":
        from bambu_runtime.transports import capture_camera_snapshot_for_printer

        pid = arguments.get("printer_id", DEFAULT_PRINTER_ID)
        if not isinstance(pid, str) or not pid.strip():
            raise ToolInputError("INVALID_PRINTER_ID", "`printer_id` must be a non-empty string.")
        return capture_camera_snapshot_for_printer(
            printer_id=pid,
            output_path=arguments.get("output_path"),
            data_dir=data_dir,
        )

    if tool_name == "bambu_generate_parametric_cad":
        from bambu_runtime.cad_pipeline.parametric_driver import generate_parametric_cad

        return generate_parametric_cad(
            engine=arguments["engine"],
            code=arguments["code"],
            part_name=arguments["part_name"],
            parameters=arguments.get("parameters"),
            output_dir=arguments.get("output_dir"),
            data_dir=data_dir,
        )

    if tool_name == "bambu_blender_headless_build":
        from bambu_runtime.cad_pipeline.blender_driver import run_blender_headless_build

        return run_blender_headless_build(
            python_code=arguments["python_code"],
            part_name=arguments["part_name"],
            blend_file=arguments.get("blend_file"),
            target_mm_extents=arguments.get("target_mm_extents"),
            output_dir=arguments.get("output_dir"),
            data_dir=data_dir,
        )

    if tool_name == "bambu_ingest_and_verify_model":
        from bambu_runtime.cad_pipeline.normalizer import ingest_and_verify_model

        ao = _require_bool(arguments.get("auto_orient", True), "auto_orient")
        ar = _require_bool(arguments.get("auto_repair", True), "auto_repair")
        qty = arguments.get("quantity", 1)
        if isinstance(qty, bool) or not isinstance(qty, int):
            raise ToolInputError("INVALID_QUANTITY", "`quantity` must be an integer >= 1.")
        art = ingest_and_verify_model(
            input_path=arguments["input_path"],
            printer_model=arguments.get("printer_model", DEFAULT_PRINTER_MODEL),
            quantity=qty,
            auto_orient=ao,
            auto_repair=ar,
            output_dir=arguments.get("output_dir"),
            data_dir=data_dir,
        )
        return art.to_dict()

    if tool_name == "bambu_auto_slice_and_audit":
        from bambu_runtime.slicer_pipeline.forensic_3mf import auto_slice_and_audit

        qty = arguments.get("quantity", 1)
        if isinstance(qty, bool) or not isinstance(qty, int):
            raise ToolInputError("INVALID_QUANTITY", "`quantity` must be an integer >= 1.")
        fil_cols = arguments.get("filament_colors")
        if fil_cols is not None and (not isinstance(fil_cols, list) or not all(isinstance(c, str) for c in fil_cols)):
            raise ToolInputError("INVALID_FILAMENT_COLORS", "`filament_colors` must be a list of hex color strings.")
        resolved_nozzle_mm = _resolve_slice_nozzle_diameter_mm(arguments, data_dir=data_dir)
        res = auto_slice_and_audit(
            model_path=arguments["model_path"],
            printer_model=arguments.get("printer_model", DEFAULT_PRINTER_MODEL),
            part_intent=arguments.get("part_intent", "standard"),
            filament_preset=arguments.get("filament_preset"),
            filament_colors=fil_cols,
            quantity=qty,
            overrides=arguments.get("overrides"),
            output_dir=arguments.get("output_dir"),
            data_dir=data_dir,
            nozzle_diameter_mm=resolved_nozzle_mm,
        )
        return {**res.receipt.to_dict(), **res.to_dict()}

    if tool_name == "bambu_render_ui_preview":
        from bambu_runtime.ui_templates.safety_card import render_ui_preview

        return render_ui_preview(
            mode=arguments["mode"],
            slice_sha256=arguments.get("slice_sha256"),
            model_artifact_json=arguments.get("model_artifact_json"),
            printer_id=arguments.get("printer_id", DEFAULT_PRINTER_ID),
            output_html_path=arguments.get("output_html_path"),
            language=arguments.get("language", "en"),
            data_dir=data_dir,
        )

    if tool_name == "bambu_start_print":
        from bambu_runtime.models import PrintDispatchOptions
        from bambu_runtime.transports import start_verified_print

        hc = _require_bool(arguments.get("human_confirmed", False), "human_confirmed")
        use_ams = _require_bool(arguments.get("use_ams", True), "use_ams")
        bed_lvl = _require_bool(arguments.get("bed_leveling", True), "bed_leveling")
        flow_c = _require_bool(arguments.get("flow_cali", True), "flow_cali")
        tl = _require_bool(arguments.get("timelapse", False), "timelapse")
        opts = PrintDispatchOptions(
            slice_sha256=arguments["slice_sha256"],
            printer_id=arguments.get("printer_id", DEFAULT_PRINTER_ID),
            use_ams=use_ams,
            ams_slot_mapping=arguments.get("ams_slot_mapping"),
            bed_leveling=bed_lvl,
            flow_cali=flow_c,
            timelapse=tl,
            human_confirmed=hc,
        )
        return start_verified_print(opts, data_dir=data_dir).to_dict()

    if tool_name == "bambu_control_print":
        from bambu_runtime.transports import control_active_print

        return control_active_print(
            action=arguments["action"],
            printer_id=arguments.get("printer_id", DEFAULT_PRINTER_ID),
            value=arguments.get("value"),
            data_dir=data_dir,
        )

    if tool_name == "bambu_export_offline_3mf":
        from bambu_runtime.transports import export_offline_3mf_bundle

        open_bs = _require_bool(arguments.get("open_in_bambu_studio", False), "open_in_bambu_studio")
        open_bc = _require_bool(arguments.get("open_in_bambu_connect", False), "open_in_bambu_connect")
        return export_offline_3mf_bundle(
            slice_sha256=arguments["slice_sha256"],
            part_id=arguments["part_id"],
            version=arguments.get("version", 1),
            export_dir=arguments.get("export_dir"),
            upload_gdrive_folder_id=arguments.get("upload_gdrive_folder_id"),
            open_in_bambu_studio=open_bs,
            open_in_bambu_connect=open_bc,
            data_dir=data_dir,
        )

    if tool_name == "bambu_record_print_outcome":
        from bambu_runtime.transports import record_empirical_print_outcome

        return record_empirical_print_outcome(
            job_id=arguments["job_id"],
            status=arguments["status"],
            actual_weight_g=arguments.get("actual_weight_g"),
            actual_duration_str=arguments.get("actual_duration_str"),
            failure_mode=arguments.get("failure_mode"),
            dimensional_delta_mm=arguments.get("dimensional_delta_mm"),
            slice_sha256=arguments.get("slice_sha256"),
            data_dir=data_dir,
        )

    raise ToolInputError("UNKNOWN_TOOL", f"Unhandled tool {tool_name!r}.")


def _stdlib_redact_fallback(payload: Any, data_dir: str | Path | None) -> Any:
    """Pure-stdlib env & dict-key secret scrubber when `cryptography` is not installed."""
    tokens: set[str] = set()
    env_names = {"BAMBU_LAN_ACCESS_CODE", "BAMBU_BRIDGE_TOKEN", "BAMBU_CLOUD_TOKEN"}
    with contextlib.suppress(Exception):
        paths = resolve_plugin_paths(data_dir, initialize=False)
        if (
            paths.data_dir.is_dir()
            and not os.path.islink(paths.data_dir)
            and paths.printer_config_file.is_file()
            and not os.path.islink(paths.printer_config_file)
        ):
            raw_doc = json.loads(paths.printer_config_file.read_text(encoding="utf-8"))
            printers = raw_doc.get("printers", {}) if isinstance(raw_doc, dict) else {}
            if isinstance(printers, dict):
                for p_cfg in printers.values():
                    if isinstance(p_cfg, dict):
                        for ef in ("access_code_env", "bridge_token_env", "cloud_token_env"):
                            ev = p_cfg.get(ef)
                            if isinstance(ev, str) and ev.strip():
                                env_names.add(ev.strip())

    for ev_name in env_names:
        raw_sec = os.environ.get(ev_name, "")
        if not raw_sec:
            continue
        stripped = raw_sec.strip()
        if len(stripped) >= 4 and stripped != REDACTED_PLACEHOLDER:
            tokens.add(stripped)
            if len(stripped) >= 6:
                tokens.add(urllib.parse.quote(stripped, safe=""))
                tokens.add(base64.b64encode(stripped.encode("utf-8")).decode("ascii"))
                tokens.add(base64.b64encode(f"bblp:{stripped}".encode("utf-8")).decode("ascii"))

    sorted_toks = sorted(tokens, key=len, reverse=True)
    pat = (
        re.compile("|".join([re.escape(REDACTED_PLACEHOLDER), *(re.escape(t) for t in sorted_toks)]))
        if sorted_toks
        else None
    )

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return pat.sub(REDACTED_PLACEHOLDER, node) if (pat and node) else node
        if isinstance(node, dict):
            out: dict[Any, Any] = {}
            for k, v in node.items():
                ck = _walk(k) if isinstance(k, str) else k
                if isinstance(k, str) and is_sensitive_secret_key(k):
                    out[ck] = REDACTED_PLACEHOLDER if v not in (None, "") else v
                else:
                    out[ck] = _walk(v)
            return out
        if isinstance(node, list):
            return [_walk(x) for x in node]
        if isinstance(node, tuple):
            return tuple(_walk(x) for x in node)
        return node

    return _walk(payload)


def _safe_redact(payload: Any, data_dir: str | Path | None) -> Any:
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        payload = dict(payload)
        payload["message"] = payload["message"].replace(
            "Traceback (most recent call last):",
            "[Subprocess Error Detail]:",
        )
    try:
        from bambu_runtime.secret_store import redact_secrets
    except ModuleNotFoundError:
        return _stdlib_redact_fallback(payload, data_dir)

    try:
        return redact_secrets(payload, data_dir=data_dir)
    except Exception:
        # Even if `data_dir` itself is an invalid regular file (T2-F02-01), still redact env secrets!
        try:
            return redact_secrets(payload, data_dir=None)
        except Exception:
            return _stdlib_redact_fallback(payload, None)


def execute_tool_safely(
    tool_name: str,
    arguments: Any,
    *,
    data_dir: str | Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Run `dispatch_tool_call` with stdout capture, structured error mapping, and guaranteed secret redaction."""
    captured_out = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured_out):
            _maybe_hot_reload_bambu_runtime()
            result = dispatch_tool_call(tool_name, arguments, data_dir=data_dir)
        envelope = {
            "ok": True,
            "tool": tool_name,
            "result": result,
        }
        return True, _safe_redact(envelope, data_dir)
    except Exception as exc:
        err_code = getattr(exc, "error_code", None)
        err_msg = getattr(exc, "message", None)
        if isinstance(exc, ToolInputError) or (isinstance(err_code, str) and isinstance(err_msg, str)):
            envelope = {
                "ok": False,
                "tool": tool_name,
                "error_code": str(err_code),
                "message": str(err_msg),
            }
            return False, _safe_redact(envelope, data_dir)

        exc_cls_name = type(exc).__name__
        if exc_cls_name == "SecretStoreError":
            envelope = {
                "ok": False,
                "tool": tool_name,
                "error_code": "SECRET_STORE_ERROR",
                "message": str(exc),
            }
            return False, _safe_redact(envelope, data_dir)

        if isinstance(exc, ModelsValidationError) or exc_cls_name == "ValidationError":
            envelope = {
                "ok": False,
                "tool": tool_name,
                "error_code": "VALIDATION_ERROR",
                "message": str(exc),
            }
            return False, _safe_redact(envelope, data_dir)

        if isinstance(exc, (NotADirectoryError, FileExistsError, PermissionError, OSError)):
            envelope = {
                "ok": False,
                "tool": tool_name,
                "error_code": "FILESYSTEM_ERROR",
                "message": str(exc),
            }
            return False, _safe_redact(envelope, data_dir)

        if isinstance(exc, ValueError):
            envelope = {
                "ok": False,
                "tool": tool_name,
                "error_code": "VALUE_ERROR",
                "message": str(exc),
            }
            return False, _safe_redact(envelope, data_dir)

        envelope = {
            "ok": False,
            "tool": tool_name,
            "error_code": "INTERNAL_TOOL_ERROR",
            "message": f"{exc_cls_name}: {exc}",
        }
        return False, _safe_redact(envelope, data_dir)


# ---------------------------------------------------------------------------
# MCP JSON-RPC 2.0 `stdio` Server Loop (Line-Delimited & Content-Length)
# ---------------------------------------------------------------------------


def _list_mcp_resources() -> list[dict[str, Any]]:
    return [
        {
            "uri": UI_STUDIO_VIEWER_URI,
            "name": "Bambu Lab 3D Build-Plate Studio Viewer",
            "description": "Interactive zero-CDN 3D build-plate mesh, bed-grid, and >45-degree overhang inspector (<=420px).",
            "mimeType": MCP_APP_MIME_TYPE,
        },
        {
            "uri": UI_SAFETY_CARD_URI,
            "name": "Bambu Lab Pre-Flight Safety Approval Card",
            "description": "Zero-CDN pre-flight thermal, AMS slot, weight/duration, and build-plate clearance confirmation card.",
            "mimeType": MCP_APP_MIME_TYPE,
        },
    ]


def _handle_jsonrpc_request(req: dict[str, Any], data_dir: str | Path | None) -> dict[str, Any] | None:
    if not isinstance(req, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object."},
        }

    method = req.get("method")
    has_id = "id" in req and req["id"] is not None
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    # Notifications (e.g. `notifications/initialized`, `notifications/cancelled`) emit no response
    if not has_id:
        return None

    if not isinstance(method, str):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request: missing string method."},
        }

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "2025-03-26")
        negotiated = client_ver if client_ver in {"2024-11-05", "2025-03-26", "2025-06-18"} else "2025-03-26"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {
                    "name": "bambu-lab",
                    "version": SERVER_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": TOOL_DEFINITIONS},
        }

    if method == "tools/call":
        t_name = params.get("name")
        t_args = params.get("arguments") if params.get("arguments") is not None else {}
        if not isinstance(t_name, str) or t_name not in TOOL_SCHEMA_MAP:
            err_env = _safe_redact(
                {
                    "ok": False,
                    "tool": str(t_name),
                    "error_code": "UNKNOWN_TOOL",
                    "message": f"Unknown tool {t_name!r}.",
                },
                data_dir,
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_env)}],
                    "isError": True,
                },
            }

        ok, envelope = execute_tool_safely(t_name, t_args, data_dir=data_dir)
        res_obj: dict[str, Any] = {
            "content": [{"type": "text", "text": json.dumps(envelope)}],
            "isError": not ok,
        }
        if ok and isinstance(envelope.get("result"), dict):
            res_obj["structuredContent"] = envelope["result"]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": res_obj,
        }

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resources": _list_mcp_resources()},
        }

    if method == "resources/templates/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resourceTemplates": []},
        }

    if method == "resources/read":
        uri = str(params.get("uri") or "").strip()
        if uri not in {UI_STUDIO_VIEWER_URI, UI_SAFETY_CARD_URI}:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32002,
                    "message": f"Resource not found: {uri!r}",
                },
            }

        missing_mods = _missing_core_runtime_modules()
        if missing_mods:
            try:
                venv_py, venv_dir, _ = _ensure_or_resolve_venv_for_delegation(data_dir)
                if venv_py is not None:
                    html_txt = _delegate_resource_read_via_venv(venv_py, uri, data_dir=data_dir)
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "contents": [
                                {
                                    "uri": uri,
                                    "mimeType": MCP_APP_MIME_TYPE,
                                    "text": html_txt,
                                }
                            ]
                        },
                    }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32000,
                        "message": f"DELEGATED_RESOURCE_ERROR: {exc}",
                    },
                }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32000,
                    "message": (
                        f"MISSING_RUNTIME_DEPENDENCIES: Reading {uri} requires Bambu runtime packages "
                        f"({', '.join(missing_mods)}). Run bambu_setup_environment(install_missing_python_deps=True)."
                    ),
                    "data": {
                        "error_code": "MISSING_RUNTIME_DEPENDENCIES",
                        "missing_modules": missing_mods,
                        "venv_dir": str(venv_dir),
                    },
                },
            }

        with contextlib.redirect_stdout(io.StringIO()):
            if uri == UI_STUDIO_VIEWER_URI:
                from bambu_runtime.ui_templates.plate_viewer import render_sep1865_studio_viewer_resource

                html_txt = render_sep1865_studio_viewer_resource(data_dir)
            else:
                from bambu_runtime.ui_templates.safety_card import render_sep1865_safety_card_resource

                html_txt = render_sep1865_safety_card_resource(data_dir)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": MCP_APP_MIME_TYPE,
                        "text": html_txt,
                    }
                ]
            },
        }

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method!r}"},
    }


def run_mcp_stdio_loop(data_dir: str | Path | None) -> int:
    """Serve MCP JSON-RPC 2.0 over `stdin`/`stdout` until EOF without ever emitting non-JSON lines."""
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        raw_line = stdin_buf.readline()
        if not raw_line:
            break
        stripped = raw_line.strip()
        if not stripped:
            continue

        use_content_length = False
        if stripped.lower().startswith(b"content-length:"):
            use_content_length = True
            try:
                c_len = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            # Consume remaining header lines until blank CRLF
            while True:
                hdr_ln = stdin_buf.readline()
                if not hdr_ln or hdr_ln in (b"\r\n", b"\n"):
                    break
            body_bytes = stdin_buf.read(c_len)
            if not body_bytes:
                break
        else:
            body_bytes = stripped

        try:
            frame = json.loads(body_bytes.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error: invalid JSON."},
            }
            out_bytes = (json.dumps(err_resp, separators=(",", ":")) + "\n").encode("utf-8")
            stdout_buf.write(out_bytes)
            stdout_buf.flush()
            continue

        resp = _handle_jsonrpc_request(frame, data_dir=data_dir)
        if resp is not None:
            resp_json = json.dumps(resp, separators=(",", ":"), ensure_ascii=False)
            if use_content_length:
                payload_b = resp_json.encode("utf-8")
                hdr_b = f"Content-Length: {len(payload_b)}\r\n\r\n".encode("ascii")
                stdout_buf.write(hdr_b + payload_b)
            else:
                stdout_buf.write((resp_json + "\n").encode("utf-8"))
            stdout_buf.flush()

    return 0


# ---------------------------------------------------------------------------
# CLI Entrypoint (`--data-dir`, `--cli <tool>`, `--args-json '<json>'`)
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bambu_mcp_server.py",
        description="Bambu Lab Antigravity Plugin MCP stdio server and deterministic --cli tool runner.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Mutable ${PLUGIN_DATA} directory (falls back to PLUGIN_DATA env var or ~/.local/share/antigravity-bambu-lab).",
    )
    parser.add_argument(
        "--cli",
        dest="cli_tool",
        default=None,
        help="Execute a single tool deterministically in CLI mode and print JSON output.",
    )
    parser.add_argument(
        "--args-json",
        default="{}",
        help="JSON object string of tool arguments when using --cli (default: '{}').",
    )
    parser.add_argument(
        "--set-access-code",
        action="store_true",
        help="Prompt invisibly in terminal (echo off) for the 8-char Bambu LAN Access Code and vault 0600 immediately (zero App restart).",
    )
    parser.add_argument(
        "--sync-env-secrets",
        action="store_true",
        help="Sync active BAMBU_*_ACCESS_CODE / BAMBU_BRIDGE_TOKEN env vars into the 0600 Fernet vault so a running MCP stdio server picks them up immediately.",
    )
    parser.add_argument(
        "--printer-id",
        default="default",
        help="Target printer_id for --set-access-code or --sync-env-secrets (default: 'default').",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"bambu-lab {SERVER_VERSION}",
        help="Print plugin version and exit.",
    )
    return parser


def _handle_cli_vault_helpers(args: argparse.Namespace) -> int:
    data_dir: str | None = args.data_dir
    missing_mods = _missing_core_runtime_modules()
    if missing_mods:
        venv_py, venv_dir, _ = _ensure_or_resolve_venv_for_delegation(data_dir)
        if venv_py is not None:
            re_cmd = [str(venv_py), "-B", str(Path(__file__).resolve())] + sys.argv[1:]
            p = subprocess.run(re_cmd, check=False)
            return p.returncode
        sys.stderr.write(f"ERROR: Runtime venv not provisioned yet ({venv_dir}); run install_global.sh --bootstrap first.\n")
        return 2

    from bambu_runtime.env_bootstrap import resolve_plugin_paths
    from bambu_runtime.secret_store import load_printer_config, normalize_secret_key, save_printer_config, store_secret
    from bambu_runtime.transports.local_pairing import sync_env_secrets_to_vault

    norm_pid = normalize_secret_key(args.printer_id)
    if args.sync_env_secrets:
        rep = sync_env_secrets_to_vault(printer_id=norm_pid, data_dir=data_dir)
        rep["restart_required"] = False
        sys.stdout.write(json.dumps({"ok": True, "action": "sync_env_secrets", "result": rep}) + "\n")
        sys.stdout.flush()
        return 0

    import getpass

    paths = resolve_plugin_paths(data_dir, initialize=True)
    if sys.stdin is not None and sys.stdin.isatty():
        entered = getpass.getpass(f"Enter 8-character Bambu LAN Access Code for printer '{norm_pid}' (input hidden): ").strip()
    else:
        entered = (sys.stdin.readline() if sys.stdin is not None else "").strip()
    if not entered:
        sys.stderr.write("ERROR: Empty access code aborted.\n")
        return 2

    store_secret(f"{norm_pid}.access_code", entered, data_dir=paths.data_dir)
    prior = load_printer_config(norm_pid, data_dir=paths.data_dir, include_serial=True)
    if prior is not None:
        prior["access_code_env"] = "BAMBU_LAN_ACCESS_CODE"
        save_printer_config(prior, printer_id=norm_pid, data_dir=paths.data_dir)

    out = {
        "ok": True,
        "action": "set_access_code",
        "result": {
            "printer_id": norm_pid,
            "data_dir": str(paths.data_dir),
            "has_vaulted_access_code": True,
            "restart_required": False,
        },
    }
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    if getattr(args, "set_access_code", False) or getattr(args, "sync_env_secrets", False):
        return _handle_cli_vault_helpers(args)

    data_dir: str | None = args.data_dir

    if args.cli_tool is not None:
        tool_name = str(args.cli_tool).strip()
        try:
            parsed_args = json.loads(args.args_json)
        except json.JSONDecodeError as exc:
            err_env = _safe_redact(
                {
                    "ok": False,
                    "tool": tool_name,
                    "error_code": "INVALID_ARGS_JSON",
                    "message": f"Malformed --args-json payload: {exc.msg} (pos {exc.pos}).",
                },
                data_dir,
            )
            sys.stdout.write(json.dumps(err_env) + "\n")
            sys.stdout.flush()
            return 2

        if not isinstance(parsed_args, dict):
            err_env = _safe_redact(
                {
                    "ok": False,
                    "tool": tool_name,
                    "error_code": "INVALID_ARGS_JSON",
                    "message": "--args-json must decode to a JSON object/dict.",
                },
                data_dir,
            )
            sys.stdout.write(json.dumps(err_env) + "\n")
            sys.stdout.flush()
            return 2

        ok, envelope = execute_tool_safely(tool_name, parsed_args, data_dir=data_dir)
        sys.stdout.write(json.dumps(envelope) + "\n")
        sys.stdout.flush()
        return 0 if ok else 2

    return run_mcp_stdio_loop(data_dir=data_dir)


if __name__ == "__main__":
    sys.exit(main())
