"""${PLUGIN_DATA} runtime storage layout, isolated venv bootstrapper, and binary discovery."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .models import PluginPaths

ANTIGRAVITY_HOST_DATA_SUBDIR: tuple[str, ...] = (".gemini", "antigravity", "plugin_data", "bambu-lab")
DEFAULT_DATA_SUBDIR: tuple[str, ...] = (".local", "share", "antigravity-bambu-lab")

RUNTIME_PIP_PACKAGES: tuple[str, ...] = (
    "pydantic>=2.10.0",
    "cryptography>=42.0.0",
    "trimesh>=4.0.0",
    "manifold3d>=3.0.0",
    "shapely>=2.0.0",
    "scipy>=1.11.0",
    "matplotlib>=3.8.0",
    "pillow>=10.0.0",
    "paho-mqtt>=2.0.0",
    "mcp>=1.9.0,<2.0.0",
    "lxml>=5.0.0",
    "build123d==0.12.0",
    "cadquery==2.8.0",
    "cadquery-ocp==7.9.3.1.1",
    "networkx>=3.0",
    "rtree>=1.2.0",
)

EXCLUDED_PIP_PACKAGES: tuple[str, ...] = ("cadquery-ocp-novtk",)

REQUIRED_MODULE_IMPORTS: dict[str, str] = {
    "pydantic": "pydantic",
    "cryptography": "cryptography",
    "trimesh": "trimesh",
    "manifold3d": "manifold3d",
    "shapely": "shapely",
    "scipy": "scipy",
    "matplotlib": "matplotlib",
    "pillow": "PIL",
    "paho-mqtt": "paho.mqtt.client",
    "mcp": "mcp.server.fastmcp",
    "lxml": "lxml.etree",
    "build123d": "build123d",
    "cadquery": "cadquery",
    "cadquery-ocp": "OCP",
    "networkx": "networkx",
    "rtree": "rtree",
}

BINARY_SPECS: dict[str, dict[str, tuple[str, ...]]] = {
    "openscad": {
        "env_vars": ("OPENSCAD_BIN", "BAMBU_OPENSCAD_BIN"),
        "bin_patterns": ("openscad", "openscad.exe", "OpenSCAD*.AppImage", "openscad*.AppImage", "openscad/AppRun"),
        "which_names": ("openscad", "openscad-nightly", "org.openscad.OpenSCAD"),
        "extra_paths": (
            "/opt/homebrew/bin/openscad",
            "/usr/local/bin/openscad",
            "/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
            "/Applications/OpenSCAD*.app/Contents/MacOS/OpenSCAD",
            "~/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
            "~/Applications/OpenSCAD*.app/Contents/MacOS/OpenSCAD",
            "/snap/bin/openscad",
            "/var/lib/flatpak/exports/bin/org.openscad.OpenSCAD",
            "~/.local/share/flatpak/exports/bin/org.openscad.OpenSCAD",
            "~/Applications/OpenSCAD*.AppImage",
            "~/Applications/openscad*.AppImage",
        ),
    },
    "freecadcmd": {
        "env_vars": ("FREECADCMD_BIN", "FREECAD_CMD", "FREECAD_BIN"),
        "bin_patterns": ("freecadcmd", "freecadcmd.exe", "FreeCADCmd", "FreeCAD*.AppImage", "freecad*.AppImage", "freecad/AppRun"),
        "which_names": ("freecadcmd", "FreeCADCmd", "freecad", "org.freecad.FreeCAD"),
        "extra_paths": (
            "/opt/homebrew/bin/freecadcmd",
            "/opt/homebrew/bin/FreeCADCmd",
            "/opt/homebrew/bin/freecad",
            "/usr/local/bin/freecadcmd",
            "/usr/local/bin/FreeCADCmd",
            "/usr/local/bin/freecad",
            "/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd",
            "/Applications/FreeCAD.app/Contents/MacOS/FreeCADCmd",
            "/Applications/FreeCAD.app/Contents/MacOS/FreeCAD",
            "~/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd",
            "~/Applications/FreeCAD.app/Contents/MacOS/FreeCADCmd",
            "~/Applications/FreeCAD.app/Contents/MacOS/FreeCAD",
            "/opt/FreeCAD/AppRun",
            "/opt/freecad/AppRun",
            "/snap/bin/freecad",
            "/var/lib/flatpak/exports/bin/org.freecad.FreeCAD",
            "~/.local/share/flatpak/exports/bin/org.freecad.FreeCAD",
            "~/Applications/FreeCAD*.AppImage",
            "~/Applications/freecad*.AppImage",
        ),
    },
    "freecad": {
        "env_vars": ("FREECAD_BIN", "FREECADCMD_BIN", "FREECAD_CMD"),
        "bin_patterns": ("freecad", "freecad.exe", "FreeCAD", "FreeCAD*.AppImage", "freecad*.AppImage", "freecad/AppRun"),
        "which_names": ("freecad", "FreeCAD", "freecadcmd", "org.freecad.FreeCAD"),
        "extra_paths": (
            "/opt/homebrew/bin/freecad",
            "/usr/local/bin/freecad",
            "/Applications/FreeCAD.app/Contents/MacOS/FreeCAD",
            "/Applications/FreeCAD.app/Contents/MacOS/FreeCADCmd",
            "~/Applications/FreeCAD.app/Contents/MacOS/FreeCAD",
            "~/Applications/FreeCAD.app/Contents/MacOS/FreeCADCmd",
            "/opt/FreeCAD/AppRun",
            "/opt/freecad/AppRun",
            "/snap/bin/freecad",
            "/var/lib/flatpak/exports/bin/org.freecad.FreeCAD",
            "~/.local/share/flatpak/exports/bin/org.freecad.FreeCAD",
            "~/Applications/FreeCAD*.AppImage",
            "~/Applications/freecad*.AppImage",
        ),
    },
    "blender": {
        "env_vars": ("BLENDER_BIN", "BLENDER_PATH"),
        "bin_patterns": ("blender", "blender.exe", "blender*/blender", "Blender*.AppImage", "blender*.AppImage"),
        "which_names": ("blender", "org.blender.Blender"),
        "extra_paths": (
            "/opt/homebrew/bin/blender",
            "/usr/local/bin/blender",
            "/Applications/Blender.app/Contents/MacOS/Blender",
            "/Applications/Blender*.app/Contents/MacOS/Blender",
            "~/Applications/Blender.app/Contents/MacOS/Blender",
            "~/Applications/Blender*.app/Contents/MacOS/Blender",
            "~/.local/opt/blender*/blender",
            "/opt/blender*/blender",
            "/snap/bin/blender",
            "/var/lib/flatpak/exports/bin/org.blender.Blender",
            "~/.local/share/flatpak/exports/bin/org.blender.Blender",
            "~/Applications/Blender*.AppImage",
            "~/Applications/blender*.AppImage",
        ),
    },
    "bambu-studio": {
        "env_vars": ("BAMBU_STUDIO_BIN", "BAMBU_STUDIO_PATH"),
        "bin_patterns": (
            "bambu-studio",
            "bambu-studio-cli",
            "BambuStudio",
            "bambu-studio.exe",
            "Bambu_Studio*.AppImage",
            "BambuStudio*.AppImage",
            "bambu-studio*.AppImage",
            "bambu-studio/AppRun",
            "squashfs-root/AppRun",
        ),
        "which_names": (
            "bambu-studio",
            "bambu-studio-cli",
            "BambuStudio",
            "com.bambulab.BambuStudio",
        ),
        "extra_paths": (
            "/Applications/Bambu Studio.app/Contents/MacOS/BambuStudio",
            "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
            "~/Applications/Bambu Studio.app/Contents/MacOS/BambuStudio",
            "~/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
            "/opt/homebrew/bin/bambu-studio",
            "/usr/local/bin/bambu-studio",
            "/opt/bambu-studio/bambu-studio",
            "/opt/BambuStudio/AppRun",
            "~/.local/bin/bambu-studio",
            "/var/lib/flatpak/exports/bin/com.bambulab.BambuStudio",
            "~/.local/share/flatpak/exports/bin/com.bambulab.BambuStudio",
            "~/Applications/Bambu_Studio*.AppImage",
            "~/Applications/BambuStudio*.AppImage",
            "~/Applications/bambu-studio*.AppImage",
        ),
    },
    "orca-slicer": {
        "env_vars": ("ORCA_SLICER_BIN", "ORCASLICER_PATH"),
        "bin_patterns": (
            "orca-slicer",
            "OrcaSlicer",
            "orca-slicer.exe",
            "OrcaSlicer*.AppImage",
            "orca-slicer*.AppImage",
            "orca-slicer/AppRun",
        ),
        "which_names": (
            "orca-slicer",
            "OrcaSlicer",
            "com.orcaslicer.OrcaSlicer",
            "io.github.softfever.OrcaSlicer",
        ),
        "extra_paths": (
            "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
            "~/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
            "/opt/homebrew/bin/orca-slicer",
            "/usr/local/bin/orca-slicer",
            "/opt/orca-slicer/orca-slicer",
            "/opt/OrcaSlicer/AppRun",
            "~/.local/bin/orca-slicer",
            "/var/lib/flatpak/exports/bin/com.orcaslicer.OrcaSlicer",
            "~/.local/share/flatpak/exports/bin/com.orcaslicer.OrcaSlicer",
            "/var/lib/flatpak/exports/bin/io.github.softfever.OrcaSlicer",
            "~/.local/share/flatpak/exports/bin/io.github.softfever.OrcaSlicer",
            "~/Applications/OrcaSlicer*.AppImage",
            "~/Applications/orca-slicer*.AppImage",
        ),
    },
    "ffmpeg": {
        "env_vars": ("FFMPEG_BIN",),
        "bin_patterns": ("ffmpeg", "ffmpeg.exe"),
        "which_names": ("ffmpeg",),
        "extra_paths": (
            "/opt/homebrew/bin/ffmpeg",
            "/usr/local/bin/ffmpeg",
            "/usr/bin/ffmpeg",
            "/snap/bin/ffmpeg",
        ),
    },
}


_UNEXPANDED_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_COMPATIBLE_VENV_PYTHONS: frozenset[tuple[int, int]] = frozenset({(3, 11), (3, 12), (3, 13)})


def _clean_path_value(val: str | Path | None) -> str | None:
    """Return stripped path string, treating empty or unexpanded '${...}' / '$VAR' values as unset."""
    if val is None:
        return None
    s = os.fspath(val).strip()
    if not s or "${" in s or _UNEXPANDED_VAR_RE.search(s):
        return None
    return s


def _is_executable_file(path: Path) -> bool:
    """Return True if path is a regular (or symlink-to-regular) executable file."""
    try:
        return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))
    except OSError:
        return False


def _should_check_extra_os_paths(
    which_fn: Callable[[str], str | None] | None,
    env: Mapping[str, str] | None,
) -> bool:
    """Allow OS-wide fallback paths unless a synthetic `which_fn` or synthetic `env['PATH']` is injected."""
    return which_fn is None and (env is None or env is os.environ or "PATH" not in env)


def _resolve_effective_home(env: Mapping[str, str] | None) -> Path:
    if env is not None:
        home_override = _clean_path_value(env.get("HOME"))
        if home_override:
            return Path(home_override)
    return Path.home()


def _expand_user_path(raw: str, home_dir: Path | None = None) -> str:
    if home_dir is not None:
        if raw == "~":
            return str(home_dir)
        if raw.startswith("~/") or (os.name == "nt" and raw.startswith("~\\")):
            return str(home_dir / raw[2:])
    return os.path.expanduser(raw)


def _canonical_exe_no_leaf_deref(path: str | Path) -> str:
    """Resolve parent directory symlinks without dereferencing a venv's leaf `python` symlink."""
    p = Path(path).expanduser()
    try:
        parent_res = p.parent.resolve(strict=False)
    except OSError:
        parent_res = Path(os.path.abspath(str(p.parent)))
    return str(parent_res / p.name)


def _is_same_python_environment(target_path: Path) -> bool:
    """Return True only if `target_path` runs against the exact same `sys.prefix` / venv as the current process."""
    try:
        maybe_venv = target_path.parent.parent
        if (maybe_venv / "pyvenv.cfg").is_file():
            return Path(sys.prefix).resolve(strict=False) == maybe_venv.resolve(strict=False)
    except OSError:
        pass
    return _canonical_exe_no_leaf_deref(target_path) == _canonical_exe_no_leaf_deref(sys.executable)


def _validate_plugin_subtargets(
    raw_base: Path,
    paths: PluginPaths,
    resolved_plugin_root: Path,
    resolved_data_dir: Path,
) -> None:
    """Reject symlinks and PLUGIN_ROOT / out-of-tree escapes across all PluginPaths subdirectories & files."""
    sub_targets: tuple[tuple[str, Path], ...] = (
        ("secrets_dir", paths.secrets_dir),
        ("receipts_dir", paths.receipts_dir),
        ("work_dir", paths.work_dir),
        ("export_dir", paths.export_dir),
        ("venv_dir", paths.venv_dir),
        ("bin_dir", paths.bin_dir),
        ("history_file", paths.history_file),
        ("printer_config_file", paths.printer_config_file),
    )
    for label, cand in sub_targets:
        raw_cand = raw_base / cand.name
        if os.path.islink(raw_cand) or os.path.islink(cand):
            cand_res = cand.resolve(strict=False)
            if cand_res == resolved_plugin_root or resolved_plugin_root in cand_res.parents:
                raise ValueError(
                    f"Refusing symlinked {label} ({cand}) pointing into immutable PLUGIN_ROOT ({resolved_plugin_root})"
                )
            raise ValueError(f"Refusing symlinked {label}: {cand}")
        cand_res = cand.resolve(strict=False)
        if cand_res == resolved_plugin_root or resolved_plugin_root in cand_res.parents:
            raise ValueError(
                f"Refusing {label} ({cand_res}) equal to or inside immutable PLUGIN_ROOT ({resolved_plugin_root})"
            )
        if resolved_data_dir not in cand_res.parents:
            raise ValueError(
                f"Refusing {label} ({cand_res}) escaping outside PLUGIN_DATA ({resolved_data_dir})"
            )


def resolve_plugin_paths(
    data_dir: str | Path | None = None,
    *,
    initialize: bool = True,
    env: Mapping[str, str] | None = None,
) -> PluginPaths:
    """Resolve immutable PLUGIN_ROOT and mutable PLUGIN_DATA layout with strict safety guards.

    Precedence for `data_dir`:
      1. Explicit `data_dir` argument (when non-empty and not an unexpanded `${...}` / `$VAR` placeholder)
      2. `PLUGIN_DATA` (or `ANTIGRAVITY_PLUGIN_DATA`) environment variable
      3. `~/.local/share/antigravity-bambu-lab`
    """
    eff_env: Mapping[str, str] = os.environ if env is None else env

    raw_plugin_root = _clean_path_value(eff_env.get("PLUGIN_ROOT"))
    if raw_plugin_root is not None:
        plugin_root = Path(raw_plugin_root).expanduser().resolve(strict=False)
    else:
        plugin_root = Path(__file__).resolve().parents[2]

    chosen_data = (
        _clean_path_value(data_dir)
        or _clean_path_value(eff_env.get("PLUGIN_DATA"))
        or _clean_path_value(eff_env.get("ANTIGRAVITY_PLUGIN_DATA"))
    )
    if chosen_data is not None:
        raw_data_path = Path(chosen_data).expanduser()
    else:
        base_home = _resolve_effective_home(env)
        agy_parent = base_home.joinpath(*ANTIGRAVITY_HOST_DATA_SUBDIR[:-1])
        agy_dir = base_home.joinpath(*ANTIGRAVITY_HOST_DATA_SUBDIR)
        if agy_dir.is_dir() or agy_parent.is_dir():
            raw_data_path = agy_dir
        else:
            raw_data_path = base_home.joinpath(*DEFAULT_DATA_SUBDIR)

    resolved_data_dir = raw_data_path.resolve(strict=False)

    if resolved_data_dir == plugin_root or plugin_root in resolved_data_dir.parents:
        raise ValueError(
            f"PLUGIN_DATA ({resolved_data_dir}) must not be equal to or inside immutable PLUGIN_ROOT ({plugin_root})"
        )

    paths = PluginPaths.from_roots(plugin_root=plugin_root, data_dir=resolved_data_dir)
    _validate_plugin_subtargets(raw_data_path, paths, plugin_root, resolved_data_dir)

    if initialize:
        for directory in (
            paths.data_dir,
            paths.secrets_dir,
            paths.receipts_dir,
            paths.work_dir,
            paths.export_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

        _validate_plugin_subtargets(raw_data_path, paths, plugin_root, resolved_data_dir)

        if os.name != "nt":
            os.chmod(paths.secrets_dir, 0o700)

    return paths


def find_uv_binary(
    *,
    which_fn: Callable[[str], str | None] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Locate the `uv` package manager executable across PATH and standard install locations."""
    if which_fn is not None:
        found = which_fn("uv")
        if found:
            return found
    else:
        if env is not None and env is not os.environ and "PATH" in env:
            found = shutil.which("uv", path=env.get("PATH"))
        else:
            found = shutil.which("uv")
        if found:
            return found

    if not _should_check_extra_os_paths(which_fn, env):
        return None

    base_home = _resolve_effective_home(env)
    candidates = (
        Path("/opt/homebrew/bin/uv"),
        Path("/usr/local/bin/uv"),
        base_home / ".local" / "bin" / "uv",
        base_home / ".cargo" / "bin" / "uv",
        Path("/opt/pipx/bin/uv"),
        Path("/usr/bin/uv"),
    )
    for cand in candidates:
        if _is_executable_file(cand):
            return str(cand)
    return None


def _probe_in_process() -> dict[str, bool]:
    """Probe module availability in the current Python interpreter."""
    results: dict[str, bool] = {}
    for pkg_name, import_target in REQUIRED_MODULE_IMPORTS.items():
        try:
            if import_target == "mcp.server.fastmcp":
                # mcp>=2.0 keeps a fastmcp.py stub that raises ModuleNotFoundError on import
                importlib.import_module(import_target)
                results[pkg_name] = True
            else:
                results[pkg_name] = importlib.util.find_spec(import_target) is not None
        except Exception:
            results[pkg_name] = False
    return results


def probe_python_modules(python_executable: str | Path | None = None) -> dict[str, bool]:
    """Probe availability of all required runtime Python modules in `python_executable`."""
    if python_executable is None:
        return _probe_in_process()

    target_path = Path(python_executable)
    if _is_same_python_environment(target_path):
        return _probe_in_process()

    if not _is_executable_file(target_path):
        return {pkg: False for pkg in REQUIRED_MODULE_IMPORTS}

    probe_script = (
        "import importlib, importlib.util, json\n"
        f"targets = {json.dumps(REQUIRED_MODULE_IMPORTS)}\n"
        "out = {}\n"
        "for k, mod in targets.items():\n"
        "    try:\n"
        "        if mod == 'mcp.server.fastmcp':\n"
        "            importlib.import_module(mod)\n"
        "            out[k] = True\n"
        "        else:\n"
        "            out[k] = importlib.util.find_spec(mod) is not None\n"
        "    except Exception:\n"
        "        out[k] = False\n"
        "print(json.dumps(out))\n"
    )
    probe_env = dict(os.environ)
    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [str(target_path), "-B", "-c", probe_script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
            env=probe_env,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            if isinstance(parsed, dict):
                return {pkg: bool(parsed.get(pkg, False)) for pkg in REQUIRED_MODULE_IMPORTS}
    except Exception:
        pass
    return {pkg: False for pkg in REQUIRED_MODULE_IMPORTS}


def _venv_python_path(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    cand = venv_dir / "bin" / "python"
    if _is_executable_file(cand):
        return cand
    cand3 = venv_dir / "bin" / "python3"
    if _is_executable_file(cand3):
        return cand3
    return cand


def get_preferred_python(
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Return `${PLUGIN_DATA}/venv` Python executable if initialized, else `sys.executable`."""
    paths = resolve_plugin_paths(data_dir, initialize=False, env=env)
    venv_py = _venv_python_path(paths.venv_dir)
    if _is_executable_file(venv_py):
        return str(venv_py)
    return sys.executable


def _build123d_non_ocp_pip_deps(
    *,
    target_platform: str | None = None,
    target_machine: str | None = None,
) -> tuple[str, ...]:
    """All runtime `Requires-Dist` of `build123d==0.12.0` EXCEPT `cadquery-ocp-novtk`."""
    plat = (target_platform or sys.platform).lower()
    mach = (target_machine or platform.machine()).lower()
    lib3mf_dep = (
        "py-lib3mf>=2.4.1"
        if (plat.startswith("linux") and mach in {"aarch64", "arm64"})
        else "lib3mf>=2.4.1"
    )
    return (
        "typing_extensions<5,>=4.16.0",
        "numpy<3,>=2",
        "svgpathtools<2,>=1.5.1",
        "anytree<3,>=2.8.0",
        "ezdxf<2,>=1.3.0",
        "fonttools<5,>=4.39.0",
        "ipython<10,>=8.0.0",
        "ocpsvg<0.7,>=0.6",
        "ocp_gordon<0.3,>=0.2",
        "trianglesolver",
        "sympy",
        "scikit-learn<2,>=1.5",
        "webcolors~=24.8.0",
        "requests<3,>=2.32",
        lib3mf_dep,
        "bd_materials<0.3.0,>=0.2.0",
        "threejs-materials<1.3.0,>=1.2.1",
    )


def _probe_python_minor_version(py_exec: str | Path) -> tuple[int, int] | None:
    p = Path(py_exec)
    if not _is_executable_file(p):
        return None
    try:
        probe_env = dict(os.environ)
        probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [str(p), "-B", "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            env=probe_env,
        )
        if proc.returncode == 0:
            parts = proc.stdout.strip().split(".")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                return (int(parts[0]), int(parts[1]))
    except Exception:
        pass
    return None


def _select_host_python_for_stdlib_venv(
    *,
    which_fn: Callable[[str], str | None] | None = None,
    env: Mapping[str, str] | None = None,
    current_version: tuple[int, int] | None = None,
) -> str:
    cur_ver = tuple(sys.version_info[:2]) if current_version is None else current_version
    if cur_ver in _COMPATIBLE_VENV_PYTHONS:
        return sys.executable

    eff_env: Mapping[str, str] = os.environ if env is None else env
    for name in ("python3.12", "python3.13", "python3.11", "python3"):
        if which_fn is not None:
            found = which_fn(name)
        elif env is not None and env is not os.environ and "PATH" in env:
            found = shutil.which(name, path=eff_env.get("PATH"))
        else:
            found = shutil.which(name)
        if not found:
            continue
        if which_fn is not None and name in {"python3.12", "python3.13", "python3.11"}:
            return found
        if _probe_python_minor_version(found) in _COMPATIBLE_VENV_PYTHONS:
            return str(Path(found).resolve(strict=False))

    if _should_check_extra_os_paths(which_fn, env):
        for cand in (
            "/opt/homebrew/bin/python3.12",
            "/opt/homebrew/bin/python3.13",
            "/opt/homebrew/bin/python3.11",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3.12",
            "/usr/local/bin/python3.13",
            "/usr/local/bin/python3.11",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3",
            "/usr/bin/python3.12",
            "/usr/bin/python3.13",
            "/usr/bin/python3.11",
        ):
            if _probe_python_minor_version(cand) in _COMPATIBLE_VENV_PYTHONS:
                return cand

    return sys.executable


def ensure_runtime_venv(
    data_dir: str | Path | None = None,
    install_missing: bool = False,
    *,
    subprocess_run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Inspect or provision `${PLUGIN_DATA}/venv` with pinned OCCT/Build123d/CadQuery/MCP/mesh dependencies."""
    paths = resolve_plugin_paths(data_dir, initialize=True, env=env)
    venv_py = _venv_python_path(paths.venv_dir)
    venv_exists = _is_executable_file(venv_py)
    uv_bin = find_uv_binary(which_fn=which_fn, env=env)

    if not install_missing:
        active_py = venv_py if venv_exists else Path(sys.executable)
        modules = probe_python_modules(active_py if venv_exists else None)
        available = sorted(k for k, ok in modules.items() if ok)
        missing = sorted(k for k, ok in modules.items() if not ok)
        return {
            "data_dir": str(paths.data_dir),
            "venv_dir": str(paths.venv_dir),
            "venv_exists": venv_exists,
            "venv_python": str(venv_py) if venv_exists else None,
            "active_python": str(active_py),
            "uv_binary": uv_bin,
            "modules": modules,
            "available_modules": available,
            "missing_modules": missing,
            "ready": len(missing) == 0,
            "install_attempted": False,
            "install_succeeded": None,
            "error": None,
        }

    if venv_exists and subprocess_run is None:
        existing_modules = probe_python_modules(venv_py)
        existing_missing = sorted(k for k, ok in existing_modules.items() if not ok)
        if not existing_missing:
            return {
                "data_dir": str(paths.data_dir),
                "venv_dir": str(paths.venv_dir),
                "venv_exists": True,
                "venv_python": str(venv_py),
                "active_python": str(venv_py),
                "uv_binary": uv_bin,
                "modules": existing_modules,
                "available_modules": sorted(k for k, ok in existing_modules.items() if ok),
                "missing_modules": [],
                "ready": True,
                "install_attempted": False,
                "install_succeeded": True,
                "error": None,
            }

    run_fn = subprocess.run if subprocess_run is None else subprocess_run
    sub_env = dict(os.environ if env is None else env)
    sub_env.setdefault("UV_HTTP_TIMEOUT", "60")
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"

    cur_ver = tuple(sys.version_info[:2])
    if not venv_exists:
        if uv_bin:
            uv_py = sys.executable if cur_ver in _COMPATIBLE_VENV_PYTHONS else "3.12"
            venv_cmd = [uv_bin, "venv", "--python", uv_py, str(paths.venv_dir)]
        else:
            base_py = _select_host_python_for_stdlib_venv(
                which_fn=which_fn,
                env=env,
                current_version=cur_ver,
            )
            venv_cmd = [base_py, "-m", "venv", str(paths.venv_dir)]
        try:
            venv_proc = run_fn(
                venv_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env=sub_env,
            )
        except Exception as exc:
            modules = probe_python_modules(None)
            return {
                "data_dir": str(paths.data_dir),
                "venv_dir": str(paths.venv_dir),
                "venv_exists": False,
                "venv_python": None,
                "active_python": sys.executable,
                "uv_binary": uv_bin,
                "modules": modules,
                "available_modules": sorted(k for k, ok in modules.items() if ok),
                "missing_modules": sorted(k for k, ok in modules.items() if not ok),
                "ready": False,
                "install_attempted": True,
                "install_succeeded": False,
                "error": f"Failed to create runtime venv: {exc}",
            }

        if venv_proc.returncode != 0:
            err_msg = (venv_proc.stderr or venv_proc.stdout or "").strip() or f"exit code {venv_proc.returncode}"
            modules = probe_python_modules(None)
            return {
                "data_dir": str(paths.data_dir),
                "venv_dir": str(paths.venv_dir),
                "venv_exists": False,
                "venv_python": None,
                "active_python": sys.executable,
                "uv_binary": uv_bin,
                "modules": modules,
                "available_modules": sorted(k for k, ok in modules.items() if ok),
                "missing_modules": sorted(k for k, ok in modules.items() if not ok),
                "ready": False,
                "install_attempted": True,
                "install_succeeded": False,
                "error": f"Venv creation failed: {err_msg}",
            }

    venv_py = _venv_python_path(paths.venv_dir)
    if uv_bin:
        excludes_path = paths.work_dir / ".uv_excludes.txt"
        excludes_path.write_text("\n".join(EXCLUDED_PIP_PACKAGES) + "\n", encoding="utf-8")
        install_cmds = [
            [
                uv_bin,
                "pip",
                "install",
                "--python",
                str(venv_py),
                "--excludes",
                str(excludes_path),
                *RUNTIME_PIP_PACKAGES,
            ]
        ]
    else:
        base_pkgs = [pkg for pkg in RUNTIME_PIP_PACKAGES if not pkg.lower().startswith("build123d")]
        build123d_pkgs = [pkg for pkg in RUNTIME_PIP_PACKAGES if pkg.lower().startswith("build123d")]
        install_cmds = [
            [
                str(venv_py),
                "-m",
                "pip",
                "install",
                "--prefer-binary",
                *base_pkgs,
                *_build123d_non_ocp_pip_deps(),
            ],
            [
                str(venv_py),
                "-m",
                "pip",
                "install",
                "--prefer-binary",
                "--no-deps",
                *build123d_pkgs,
            ],
        ]

    install_proc: subprocess.CompletedProcess[str] | None = None
    try:
        for install_cmd in install_cmds:
            install_proc = run_fn(
                install_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
                env=sub_env,
            )
            if install_proc.returncode != 0:
                break
    except Exception as exc:
        venv_exists_after = _is_executable_file(venv_py)
        modules = probe_python_modules(venv_py if venv_exists_after else None)
        return {
            "data_dir": str(paths.data_dir),
            "venv_dir": str(paths.venv_dir),
            "venv_exists": venv_exists_after,
            "venv_python": str(venv_py) if venv_exists_after else None,
            "active_python": str(venv_py if venv_exists_after else Path(sys.executable)),
            "uv_binary": uv_bin,
            "modules": modules,
            "available_modules": sorted(k for k, ok in modules.items() if ok),
            "missing_modules": sorted(k for k, ok in modules.items() if not ok),
            "ready": False,
            "install_attempted": True,
            "install_succeeded": False,
            "error": f"Dependency installation failed: {exc}",
        }

    assert install_proc is not None
    venv_py = _venv_python_path(paths.venv_dir)
    venv_exists_after = _is_executable_file(venv_py)
    if venv_exists_after:
        modules = probe_python_modules(venv_py)
    else:
        # Supports unit tests injecting a mocked `subprocess_run` without creating real venv binaries
        modules = probe_python_modules(None)

    available = sorted(k for k, ok in modules.items() if ok)
    missing = sorted(k for k, ok in modules.items() if not ok)
    install_ok = install_proc.returncode == 0 and len(missing) == 0
    error_text: str | None = None
    if install_proc.returncode != 0:
        detail = (install_proc.stderr or install_proc.stdout or "").strip() or f"exit code {install_proc.returncode}"
        error_text = f"Package install failed: {detail}"
    elif missing:
        error_text = f"Missing modules after install: {', '.join(missing)}"

    return {
        "data_dir": str(paths.data_dir),
        "venv_dir": str(paths.venv_dir),
        "venv_exists": venv_exists_after,
        "venv_python": str(venv_py) if venv_exists_after else None,
        "active_python": str(venv_py if venv_exists_after else Path(sys.executable)),
        "uv_binary": uv_bin,
        "modules": modules,
        "available_modules": available,
        "missing_modules": missing,
        "ready": len(missing) == 0,
        "install_attempted": True,
        "install_succeeded": install_ok,
        "error": error_text,
    }


def _expand_glob_candidates(base_dir: Path, pattern: str) -> list[Path]:
    if any(ch in pattern for ch in ("*", "?", "[")):
        try:
            return sorted(base_dir.glob(pattern), reverse=True)
        except OSError:
            return []
    return [base_dir / pattern]


def _expand_extra_path_pattern(raw_pattern: str, *, home_dir: Path | None = None) -> list[Path]:
    expanded = _expand_user_path(raw_pattern, home_dir)
    if any(ch in expanded for ch in ("*", "?", "[")):
        p = Path(expanded)
        # Split at first wildcard component
        parts = p.parts
        root_parts: list[str] = []
        glob_parts: list[str] = []
        in_glob = False
        for part in parts:
            if not in_glob and any(ch in part for ch in ("*", "?", "[")):
                in_glob = True
            if in_glob:
                glob_parts.append(part)
            else:
                root_parts.append(part)
        anchor = Path(*root_parts) if root_parts else Path(".")
        rel_glob = str(Path(*glob_parts))
        try:
            return sorted(anchor.glob(rel_glob), reverse=True) if anchor.exists() else []
        except OSError:
            return []
    return [Path(expanded)]


def discover_binaries(
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, str | None]:
    """Discover optional external CAD, Blender, Slicer, and FFmpeg CLI executables.

    Search order per tool:
      1. Explicit `*_BIN` environment variable override
      2. User-managed `${PLUGIN_DATA}/bin/` executables & AppImages
      3. `PATH` lookup (`shutil.which` or injected `which_fn`)
      4. Well-known OS installation paths (only when using default host PATH)
    """
    eff_env: Mapping[str, str] = os.environ if env is None else env
    base_home = _resolve_effective_home(env)
    paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)
    bin_dir = paths.bin_dir

    def _which(cmd_name: str) -> str | None:
        if which_fn is not None:
            return which_fn(cmd_name)
        if env is not None and env is not os.environ and "PATH" in env:
            return shutil.which(cmd_name, path=env.get("PATH"))
        return shutil.which(cmd_name)

    check_extra_os_paths = _should_check_extra_os_paths(which_fn, env)

    discovered: dict[str, str | None] = {}
    for tool_key, spec in BINARY_SPECS.items():
        found_path: str | None = None

        # 1. Explicit environment variable overrides
        for env_key in spec["env_vars"]:
            raw_override = _clean_path_value(eff_env.get(env_key))
            if not raw_override:
                continue
            cand = Path(_expand_user_path(raw_override, base_home))
            if _is_executable_file(cand):
                found_path = str(cand.resolve(strict=False))
                break
            via_which = _which(raw_override)
            if via_which and _is_executable_file(Path(via_which)):
                found_path = str(Path(via_which).resolve(strict=False))
                break

        # 2. ${PLUGIN_DATA}/bin directory (including AppImage globs & AppRun)
        if found_path is None and bin_dir.is_dir():
            for pattern in spec["bin_patterns"]:
                for cand in _expand_glob_candidates(bin_dir, pattern):
                    if _is_executable_file(cand):
                        found_path = str(cand.resolve(strict=False))
                        break
                if found_path is not None:
                    break

        # 3. System PATH lookup
        if found_path is None:
            for alias in spec["which_names"]:
                via_which = _which(alias)
                if via_which:
                    if which_fn is not None or _is_executable_file(Path(via_which)):
                        found_path = via_which
                        break

        # 4. Standard OS install locations
        if found_path is None and check_extra_os_paths:
            for raw_extra in spec["extra_paths"]:
                for cand in _expand_extra_path_pattern(raw_extra, home_dir=base_home):
                    if _is_executable_file(cand):
                        found_path = str(cand.resolve(strict=False))
                        break
                if found_path is not None:
                    break

        discovered[tool_key] = found_path

    return discovered


def _is_usable_x11_display_99(sock_path: str = "/tmp/.X11-unix/X99") -> bool:
    """Return True iff `/tmp/.X11-unix/X99` is a R/W accessible, live UNIX domain socket."""
    try:
        st = os.stat(sock_path)
        if not stat.S_ISSOCK(st.st_mode):
            return False
        if not os.access(sock_path, os.R_OK | os.W_OK):
            return False
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            return False
        with socket.socket(af_unix, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            sock.connect(sock_path)
        return True
    except OSError:
        return False


def build_headless_subprocess_env(
    base_env: Mapping[str, str] | None = None,
    *,
    data_dir: str | Path | None = None,
    work_dir: str | Path | None = None,
) -> dict[str, str]:
    """Construct clean headless environment variables for CAD, Blender, and Slicer subprocesses."""
    env_out = dict(os.environ if base_env is None else base_env)
    env_out["MPLBACKEND"] = "Agg"
    env_out["PYTHONUNBUFFERED"] = "1"
    env_out["PYTHONDONTWRITEBYTECODE"] = "1"
    env_out.setdefault("OPENBLAS_NUM_THREADS", "1")

    eff_work_dir: Path | None = None
    clean_wd = _clean_path_value(work_dir)
    if clean_wd is not None:
        eff_work_dir = Path(clean_wd).expanduser().resolve(strict=False)
    elif (
        _clean_path_value(data_dir) is not None
        or _clean_path_value(env_out.get("PLUGIN_DATA")) is not None
        or _clean_path_value(env_out.get("ANTIGRAVITY_PLUGIN_DATA")) is not None
    ):
        with contextlib.suppress(Exception):
            eff_work_dir = resolve_plugin_paths(data_dir, initialize=False, env=env_out).work_dir
    elif base_env is None or base_env is os.environ:
        with contextlib.suppress(Exception):
            cand_paths = resolve_plugin_paths(None, initialize=False, env=env_out)
            if cand_paths.data_dir.is_dir() and not os.path.islink(cand_paths.data_dir):
                eff_work_dir = cand_paths.work_dir

    if eff_work_dir is not None:
        with contextlib.suppress(OSError):
            tmp_sub = eff_work_dir / "tmp"
            mpl_sub = eff_work_dir / ".mplconfig"
            tmp_sub.mkdir(parents=True, exist_ok=True)
            mpl_sub.mkdir(parents=True, exist_ok=True)
            if not _clean_path_value(env_out.get("TMPDIR")):
                env_out["TMPDIR"] = str(tmp_sub)
            if not _clean_path_value(env_out.get("MPLCONFIGDIR")):
                env_out["MPLCONFIGDIR"] = str(mpl_sub)

    if sys.platform.startswith("linux") and not env_out.get("DISPLAY", "").strip():
        if _is_usable_x11_display_99():
            env_out["DISPLAY"] = ":99"
        else:
            env_out.setdefault("QT_QPA_PLATFORM", "offscreen")
            env_out.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    return env_out


__all__ = [
    "BINARY_SPECS",
    "EXCLUDED_PIP_PACKAGES",
    "PluginPaths",
    "REQUIRED_MODULE_IMPORTS",
    "RUNTIME_PIP_PACKAGES",
    "build_headless_subprocess_env",
    "discover_binaries",
    "ensure_runtime_venv",
    "find_uv_binary",
    "get_preferred_python",
    "probe_python_modules",
    "resolve_plugin_paths",
]
