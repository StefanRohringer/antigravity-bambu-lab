"""Unit tests for M1 environment & storage bootstrapper (bambu_runtime.env_bootstrap)."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from bambu_runtime.env_bootstrap import (
    REQUIRED_MODULE_IMPORTS,
    RUNTIME_PIP_PACKAGES,
    build_headless_subprocess_env,
    discover_binaries,
    ensure_runtime_venv,
    get_preferred_python,
    probe_python_modules,
    resolve_plugin_paths,
)


def test_resolve_plugin_paths_precedence_and_unexpanded_placeholders(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    env_data = tmp_path / "env_plugin_data"
    explicit_data = tmp_path / "explicit_plugin_data"

    # 1. Explicit data_dir wins over PLUGIN_DATA env
    p1 = resolve_plugin_paths(
        explicit_data,
        env={"PLUGIN_DATA": str(env_data), "HOME": str(fake_home)},
    )
    assert p1.data_dir == explicit_data.resolve()
    assert p1.export_dir == explicit_data.resolve() / "druckdateien"
    assert p1.secrets_dir.is_dir()
    assert p1.receipts_dir.is_dir()
    assert p1.work_dir.is_dir()
    assert p1.export_dir.is_dir()
    assert not p1.venv_dir.exists(), "resolve_plugin_paths must not pre-create an empty venv_dir"
    assert stat.S_IMODE(p1.secrets_dir.stat().st_mode) == 0o700

    # 2. Unexpanded '${PLUGIN_DATA}' or empty string in explicit arg falls back to PLUGIN_DATA env
    p2 = resolve_plugin_paths(
        "${PLUGIN_DATA}",
        env={"PLUGIN_DATA": str(env_data), "HOME": str(fake_home)},
    )
    assert p2.data_dir == env_data.resolve()

    # 3. Unexpanded '${PLUGIN_DATA}' or '$PLUGIN_DATA' in env falls back to ~/.local/share/antigravity-bambu-lab
    p3 = resolve_plugin_paths(
        "",
        env={"PLUGIN_DATA": "$PLUGIN_DATA", "HOME": str(fake_home)},
    )
    assert p3.data_dir == (fake_home / ".local" / "share" / "antigravity-bambu-lab").resolve()


def test_resolve_plugin_paths_tightens_existing_secrets_dir_and_guards_immutability_and_symlinks(
    tmp_path: Path,
) -> None:
    # Pre-create secrets_dir with loose 0755 permissions -> must tighten to 0700
    d_loose = tmp_path / "loose_data"
    (d_loose / "secrets").mkdir(parents=True)
    os.chmod(d_loose / "secrets", 0o755)
    paths = resolve_plugin_paths(d_loose)
    assert stat.S_IMODE(paths.secrets_dir.stat().st_mode) == 0o700

    # Reject data_dir equal to or inside PLUGIN_ROOT
    plugin_root = paths.plugin_root
    with pytest.raises(ValueError, match="PLUGIN_ROOT"):
        resolve_plugin_paths(plugin_root, initialize=False)
    with pytest.raises(ValueError, match="PLUGIN_ROOT"):
        resolve_plugin_paths(plugin_root / "runtime_state", initialize=False)

    # Reject symlinked data_dir pointing inside PLUGIN_ROOT
    sneaky_link = tmp_path / "sneaky_data"
    sneaky_link.symlink_to(plugin_root / "sub")
    with pytest.raises(ValueError, match="PLUGIN_ROOT"):
        resolve_plugin_paths(sneaky_link, initialize=False)

    # Reject symlinked secrets_dir
    d_sym = tmp_path / "sym_data"
    d_sym.mkdir()
    outside = tmp_path / "outside_secrets"
    outside.mkdir()
    (d_sym / "secrets").symlink_to(outside)
    with pytest.raises(ValueError, match="symlinked secrets_dir"):
        resolve_plugin_paths(d_sym)


def test_probe_python_modules_and_ensure_runtime_venv_read_only_on_host(tmp_path: Path) -> None:
    in_proc = probe_python_modules(None)
    assert set(in_proc.keys()) == set(REQUIRED_MODULE_IMPORTS.keys())
    assert all(in_proc.values()), f"Expected all 15 modules installed on host, missing: {[k for k, v in in_proc.items() if not v]}"

    # Verify subprocess probe branch against a symlink to sys.executable at a distinct path
    py_copy = tmp_path / "custom_python_wrapper.sh"
    py_copy.write_text(f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n", encoding="utf-8")
    py_copy.chmod(0o755)
    sub_probe = probe_python_modules(py_copy)
    assert all(sub_probe.values())

    status = ensure_runtime_venv(tmp_path / "pdata", install_missing=False)
    assert status["venv_exists"] is False
    assert status["install_attempted"] is False
    assert status["install_succeeded"] is None
    assert status["ready"] is True
    assert status["missing_modules"] == []
    assert len(status["available_modules"]) == len(REQUIRED_MODULE_IMPORTS)
    assert not (tmp_path / "pdata" / "venv").exists()


def test_ensure_runtime_venv_install_missing_commands_and_error_handling(tmp_path: Path) -> None:
    recorded_cmds: list[list[str]] = []
    excludes_contents: list[str] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(list(cmd))
        if "--excludes" in cmd:
            idx = cmd.index("--excludes")
            excludes_contents.append(Path(cmd[idx + 1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

    res = ensure_runtime_venv(
        tmp_path / "pdata_install",
        install_missing=True,
        subprocess_run=fake_run,
        which_fn=lambda name: "/mock/bin/uv" if name == "uv" else None,
    )
    assert res["install_attempted"] is True
    assert res["install_succeeded"] is True
    assert len(recorded_cmds) == 2

    venv_cmd, pip_cmd = recorded_cmds
    assert venv_cmd[:3] == ["/mock/bin/uv", "venv", "--python"]
    assert pip_cmd[:4] == ["/mock/bin/uv", "pip", "install", "--python"]
    assert "build123d==0.12.0" in pip_cmd
    assert "cadquery-ocp==7.9.3.1.1" in pip_cmd
    assert "mcp>=1.9.0,<2.0.0" in pip_cmd
    for pkg in RUNTIME_PIP_PACKAGES:
        assert pkg in pip_cmd
    assert excludes_contents == ["cadquery-ocp-novtk\n"]

    # Non-zero exit from uv venv returns structured error dict instead of raising unhandled exception
    def failing_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="simulated network failure")

    fail_res = ensure_runtime_venv(
        tmp_path / "pdata_fail",
        install_missing=True,
        subprocess_run=failing_run,
        which_fn=lambda name: "/mock/bin/uv" if name == "uv" else None,
    )
    assert fail_res["install_attempted"] is True
    assert fail_res["install_succeeded"] is False
    assert fail_res["ready"] is False
    assert "simulated network failure" in (fail_res["error"] or "")


def test_get_preferred_python_and_discover_binaries(tmp_path: Path) -> None:
    data_dir = tmp_path / "bdata"
    assert get_preferred_python(data_dir) == sys.executable

    fake_venv_py = data_dir / "venv" / "bin" / "python"
    fake_venv_py.parent.mkdir(parents=True)
    fake_venv_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_venv_py.chmod(0o755)
    assert get_preferred_python(data_dir) == str(fake_venv_py.resolve())

    # Empty PATH + empty data_dir -> all 7 binaries cleanly return None
    empty_bins = discover_binaries(data_dir, env={"PATH": str(tmp_path / "empty_path")})
    assert set(empty_bins.keys()) == {
        "openscad",
        "freecadcmd",
        "freecad",
        "blender",
        "bambu-studio",
        "orca-slicer",
        "ffmpeg",
    }
    assert all(v is None for v in empty_bins.values())

    # Non-executable file in ${PLUGIN_DATA}/bin is ignored
    bin_dir = data_dir / "bin"
    bin_dir.mkdir(parents=True)
    non_exec = bin_dir / "openscad"
    non_exec.write_text("not executable", encoding="utf-8")
    non_exec.chmod(0o644)
    assert discover_binaries(data_dir, env={"PATH": ""})["openscad"] is None

    # Executable AppImage & nested directory binaries in ${PLUGIN_DATA}/bin + env override + PATH binary
    bambu_appimage = bin_dir / "Bambu_Studio_ubuntu-24.04_v02.08.AppImage"
    bambu_appimage.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bambu_appimage.chmod(0o755)

    blender_sub = bin_dir / "blender-4.2.0-linux-x64" / "blender"
    blender_sub.parent.mkdir(parents=True)
    blender_sub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    blender_sub.chmod(0o755)

    env_orca = tmp_path / "custom_orca"
    env_orca.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    env_orca.chmod(0o755)

    path_dir = tmp_path / "custom_path"
    path_dir.mkdir()
    path_ffmpeg = path_dir / "ffmpeg"
    path_ffmpeg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path_ffmpeg.chmod(0o755)

    found = discover_binaries(
        data_dir,
        env={
            "PATH": str(path_dir),
            "ORCA_SLICER_BIN": str(env_orca),
        },
    )
    assert found["bambu-studio"] == str(bambu_appimage.resolve())
    assert found["blender"] == str(blender_sub.resolve())
    assert found["orca-slicer"] == str(env_orca.resolve())
    assert found["ffmpeg"] == str(path_ffmpeg)
    assert found["openscad"] is None

    headless_env = build_headless_subprocess_env({"PATH": "/usr/bin"})
    assert headless_env["MPLBACKEND"] == "Agg"
    assert headless_env["PYTHONUNBUFFERED"] == "1"


def test_unexpanded_dollar_var_and_embedded_placeholders_clean_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "fake_home"
    cwd_sandbox = tmp_path / "cwd_sandbox"
    cwd_sandbox.mkdir(parents=True)
    monkeypatch.chdir(cwd_sandbox)

    expected_default = (fake_home / ".local" / "share" / "antigravity-bambu-lab").resolve()

    placeholder_cases: list[tuple[str | None, dict[str, str]]] = [
        ("$ANTIGRAVITY_PLUGIN_DATA", {"HOME": str(fake_home)}),
        ("${ANTIGRAVITY_PLUGIN_DATA}", {"HOME": str(fake_home)}),
        (None, {"ANTIGRAVITY_PLUGIN_DATA": "$ANTIGRAVITY_PLUGIN_DATA", "HOME": str(fake_home)}),
        (None, {"PLUGIN_DATA": "$CUSTOM_VAR", "HOME": str(fake_home)}),
        ("prefix/${UNEXPANDED_VAR}/sub", {"HOME": str(fake_home)}),
        ("prefix/$UNEXPANDED_VAR/sub", {"HOME": str(fake_home)}),
    ]
    for explicit_arg, env_map in placeholder_cases:
        resolved = resolve_plugin_paths(explicit_arg, env=env_map)
        assert resolved.data_dir == expected_default
        assert "$" not in str(resolved.data_dir)

    assert list(cwd_sandbox.iterdir()) == [], f"Unexpected literal placeholder dirs created: {list(cwd_sandbox.iterdir())}"


def test_rejects_all_symlinked_subtargets_and_plugin_root_escapes(tmp_path: Path) -> None:
    baseline = resolve_plugin_paths(tmp_path / "baseline", initialize=False)
    plugin_root = baseline.plugin_root
    external_dir = tmp_path / "external_target"
    external_dir.mkdir()

    subtarget_names = (
        "secrets",
        "receipts",
        "work",
        "druckdateien",
        "venv",
        "bin",
        "print_history.jsonl",
        "printers.json",
    )

    for rel_name in subtarget_names:
        # 1. Symlink pointing directly into immutable PLUGIN_ROOT
        d_escape = tmp_path / f"escape_root_{rel_name}"
        d_escape.mkdir()
        (d_escape / rel_name).symlink_to(plugin_root)
        with pytest.raises(ValueError, match="PLUGIN_ROOT"):
            resolve_plugin_paths(d_escape, initialize=False)
        with pytest.raises(ValueError, match="PLUGIN_ROOT"):
            resolve_plugin_paths(d_escape, initialize=True)

        # 2. Symlink pointing to arbitrary external target or dangling target
        d_ext = tmp_path / f"escape_ext_{rel_name}"
        d_ext.mkdir()
        (d_ext / rel_name).symlink_to(external_dir)
        with pytest.raises(ValueError, match="symlinked"):
            resolve_plugin_paths(d_ext, initialize=False)
        with pytest.raises(ValueError, match="symlinked"):
            resolve_plugin_paths(d_ext, initialize=True)

        d_dangle = tmp_path / f"escape_dangle_{rel_name}"
        d_dangle.mkdir()
        (d_dangle / rel_name).symlink_to(tmp_path / "nonexistent_dangle_target")
        with pytest.raises(ValueError, match="symlinked"):
            resolve_plugin_paths(d_dangle, initialize=False)

