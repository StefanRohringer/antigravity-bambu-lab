"""Milestone M7 portability, bare-stdlib cold-start, same-session venv delegation, and packaging regression tests."""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
import urllib.parse

import pytest

import bambu_mcp_server
from bambu_runtime import env_bootstrap, secret_store
from bambu_runtime.cad_pipeline.mesh_io import write_binary_stl
from bambu_runtime.slicer_pipeline.forensic_3mf import auto_slice_and_audit
from bambu_runtime.transports import (
    camera_client,
    capture_camera_snapshot_for_printer,
    configure_printer_profile,
    control_active_print,
    get_printer_live_state,
    start_verified_print,
)
from bambu_runtime.models import PrintDispatchOptions
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness
import trimesh

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = WORKSPACE_ROOT / "plugins" / "bambu-lab"
INSTALLER_SCRIPT = PLUGIN_ROOT / "scripts" / "install_global.sh"
MCP_SERVER_SCRIPT = PLUGIN_ROOT / "scripts" / "bambu_mcp_server.py"
SAFETY_HOOK_SCRIPT = PLUGIN_ROOT / "scripts" / "pre_print_safety_hook.py"
LOCAL_BRIDGE_SCRIPT = PLUGIN_ROOT / "skills" / "bambu-printer-connect" / "scripts" / "bambu_local_bridge.py"


def _create_bare_stdlib_venv(target_dir: Path) -> Path:
    """Create a real pip-less stdlib-only venv (`--without-pip`) from a system Python without 3rd-party wheels."""
    base_candidates = [
        Path("/usr/bin/python3"),
        Path("/usr/local/bin/python3"),
        Path(sys.base_prefix) / "bin" / "python3",
        Path(sys.executable),
    ]
    chosen_base: Path | None = None
    for cand in base_candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            chosen_base = cand
            break
    assert chosen_base is not None, "No usable base python3 binary found"

    sub_env = dict(os.environ)
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run(
        [str(chosen_base), "-B", "-m", "venv", "--without-pip", str(target_dir)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env=sub_env,
    )
    bare_py = target_dir / "bin" / "python3"
    if not bare_py.exists():
        bare_py = target_dir / "bin" / "python"
    assert bare_py.is_file()
    return bare_py


def _install_relocated_plugin(target_dir: Path, extra_args: list[str] | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    cmd = ["bash", str(INSTALLER_SCRIPT), "--target-dir", str(target_dir)]
    if extra_args:
        cmd.extend(extra_args)
    run_env = dict(os.environ if env is None else env)
    run_env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=run_env,
    )


def test_m7_zero_hardcoded_devbox_paths_and_standalone_package_files() -> None:
    forbidden_plugin_tokens = (
        "/".join(("", "home", "antigravity")),
        "/".join(("", "opt", "pyenv")),
        "." + "agents/" + "team" + "work",
    )
    hardcoded_home_re = re.compile(r"/home/[A-Za-z0-9_.-]+/")
    for file_path in sorted(PLUGIN_ROOT.rglob("*")):
        if not file_path.is_file():
            continue
        raw_bytes = file_path.read_bytes()
        text = raw_bytes.decode("utf-8", errors="ignore")
        for tok in forbidden_plugin_tokens:
            assert tok not in text, f"Forbidden machine-specific token {tok!r} found in {file_path}"
        assert not hardcoded_home_re.search(text), f"Forbidden hardcoded /home/<user>/ path found in {file_path}"

    forbidden_test_tokens = (
        "/".join(("", "home", "antigravity")),
        "/".join(("", "tmp")),
        "team" + "work",
    )
    unit_dir = WORKSPACE_ROOT / "tests" / "unit"
    for m1_file in sorted(unit_dir.glob("test_m1_*.py")):
        m1_text = m1_file.read_text(encoding="utf-8")
        for tok in forbidden_test_tokens:
            assert tok not in m1_text, f"Non-portable token {tok!r} found in {m1_file}"

    plugin_readme = PLUGIN_ROOT / "README.md"
    root_readme = WORKSPACE_ROOT / "README.md"
    reqs_file = PLUGIN_ROOT / "scripts" / "requirements.txt"
    license_file = PLUGIN_ROOT / "LICENSE"
    rules_md = PLUGIN_ROOT / "rules" / "AGENTS.md"

    assert plugin_readme.is_file() and 1500 < plugin_readme.stat().st_size < 5000
    assert root_readme.is_file() and root_readme.stat().st_size > 800
    assert (WORKSPACE_ROOT / "docs" / "USER_GUIDE.md").is_file()
    assert (WORKSPACE_ROOT / "docs" / "USER_GUIDE.de.md").is_file()
    assert reqs_file.is_file()
    assert license_file.is_file()
    assert rules_md.is_file() and rules_md.stat().st_size < 4000

    p_readme_txt = plugin_readme.read_text(encoding="utf-8")
    assert "--bootstrap" in p_readme_txt
    assert "bambu_discover_printers" in p_readme_txt
    assert "Developer Mode" in p_readme_txt
    assert "Bambu Studio" in p_readme_txt

    reqs_txt = reqs_file.read_text(encoding="utf-8")
    for expected_pkg in (
        "cadquery==2.8.0",
        "cadquery-ocp==7.9.3.1.1",
        "build123d==0.12.0",
        "mcp>=1.9.0,<2.0.0",
        "pydantic>=2.10.0",
        "cryptography>=42.0.0",
    ):
        assert expected_pkg in reqs_txt

    lic_txt = license_file.read_text(encoding="utf-8")
    assert "MIT License" in lic_txt
    assert "Stefan Rohringer" in lic_txt
    assert "Permission is hereby granted, free of charge" in lic_txt

    rules_txt = rules_md.read_text(encoding="utf-8")
    assert "install_missing_python_deps" in rules_txt
    assert "bambu_discover_printers" in rules_txt

    link_re = re.compile(r"\[[^\]]+\]\((\.\.?/[^)#\s]+)\)")
    for skill_md in sorted((PLUGIN_ROOT / "skills").glob("*/SKILL.md")):
        s_txt = skill_md.read_text(encoding="utf-8")
        assert s_txt.startswith("---\n")
        parts = s_txt.split("---\n", 2)
        assert len(parts) == 3 and "name:" in parts[1] and "description:" in parts[1]
        assert "install_missing_python_deps" in s_txt
        links = link_re.findall(s_txt)
        assert len(links) >= 1, f"Expected explicit relative link(s) in {skill_md}"
        for rel_target in links:
            resolved_link = (skill_md.parent / rel_target).resolve()
            assert resolved_link.exists(), f"Broken relative link {rel_target!r} in {skill_md}"


def test_m7_zero_pycache_pollution_in_relocated_plugin_without_external_env(tmp_path: Path) -> None:
    relocated = tmp_path / "relocated_plugin"
    pdata = tmp_path / "pdata"
    inst = _install_relocated_plugin(relocated)
    assert inst.returncode == 0, inst.stderr

    bare_py = _create_bare_stdlib_venv(tmp_path / "bare_venv")

    # Strip PYTHONDONTWRITEBYTECODE from parent env and omit -B flag on CLI to prove internal guards work!
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    clean_env["PLUGIN_ROOT"] = str(relocated)
    clean_env["PLUGIN_DATA"] = str(pdata)
    clean_env["HOME"] = str(tmp_path / "home")
    clean_env["BAMBU_DISABLE_HOST_PYTHON_FALLBACK"] = "1"
    clean_env["BAMBU_DISABLE_VENV_REEXEC"] = "1"

    p_mcp = subprocess.run(
        [
            str(bare_py),
            str(relocated / "scripts" / "bambu_mcp_server.py"),
            "--data-dir",
            str(pdata),
            "--cli",
            "bambu_setup_environment",
            "--args-json",
            "{}",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=clean_env,
    )
    assert p_mcp.returncode == 0, p_mcp.stderr

    p_hook = subprocess.run(
        [str(bare_py), str(relocated / "scripts" / "pre_print_safety_hook.py")],
        input=json.dumps({"hookEventName": "PreToolUse", "toolCall": {"name": "bambu_control_print", "args": {"action": "stop"}}}),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=clean_env,
    )
    assert p_hook.returncode == 0

    p_bridge = subprocess.run(
        [
            str(bare_py),
            str(relocated / "skills" / "bambu-printer-connect" / "scripts" / "bambu_local_bridge.py"),
            "--help",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        env=clean_env,
    )
    assert p_bridge.returncode == 0

    assert list(relocated.rglob("__pycache__")) == []
    assert list(relocated.rglob("*.pyc")) == []
    assert list(relocated.rglob("*.pyo")) == []


def test_m7_hooks_json_fail_closed_sh_wrapper_and_nonempty_check_results(tmp_path: Path) -> None:
    hooks_cfg = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
    sh_cmd = next(iter(hooks_cfg.values()))["PreToolUse"][0]["hooks"][0]["command"]
    start_payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {"id": "h1", "name": "bambu_start_print", "args": {"slice_sha256": "a" * 64}},
        }
    )

    # 1. Missing hook script when PLUGIN_ROOT points to an incomplete directory and cwd has no scripts/
    empty_root = tmp_path / "empty_plugin_root"
    empty_root.mkdir()
    p_missing = subprocess.run(
        ["sh", "-c", sh_cmd],
        input=start_payload,
        capture_output=True,
        text=True,
        cwd=str(empty_root),
        env={**os.environ, "PLUGIN_ROOT": str(empty_root)},
        timeout=10,
        check=False,
    )
    assert p_missing.returncode == 0
    doc_missing = json.loads(p_missing.stdout.strip())
    assert doc_missing["decision"] == "deny"

    # 2. Crashing hook script after partial stdout -> partial corrupt stdout is discarded, clean deny JSON emitted
    crash_root = tmp_path / "crash_plugin_root"
    (crash_root / "scripts").mkdir(parents=True)
    (crash_root / "scripts" / "pre_print_safety_hook.py").write_text(
        "import sys\nsys.stdout.write('CORRUPT_PARTIAL_STDOUT\\n')\nsys.stdout.flush()\nsys.exit(1)\n",
        encoding="utf-8",
    )
    p_crash = subprocess.run(
        ["sh", "-c", sh_cmd],
        input=start_payload,
        capture_output=True,
        text=True,
        cwd=str(crash_root),
        env={**os.environ, "PLUGIN_ROOT": str(crash_root)},
        timeout=10,
        check=False,
    )
    assert p_crash.returncode == 0
    lines_crash = [ln for ln in p_crash.stdout.splitlines() if ln.strip()]
    assert len(lines_crash) == 1
    assert json.loads(lines_crash[0])["decision"] == "deny"

    # 3. Silent empty-stdout stub exiting 0 -> still fails closed with deny JSON
    empty_out_root = tmp_path / "empty_out_root"
    (empty_out_root / "scripts").mkdir(parents=True)
    (empty_out_root / "scripts" / "pre_print_safety_hook.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    p_silent = subprocess.run(
        ["sh", "-c", sh_cmd],
        input=start_payload,
        capture_output=True,
        text=True,
        cwd=str(empty_out_root),
        env={**os.environ, "PLUGIN_ROOT": str(empty_out_root)},
        timeout=10,
        check=False,
    )
    assert p_silent.returncode == 0
    assert json.loads(p_silent.stdout.strip())["decision"] == "deny"

    # 4. Receipt missing `check_results` or having `check_results: []` is denied by pre_print_safety_hook.py
    import hashlib

    pdata = tmp_path / "hook_pdata"
    (pdata / "work").mkdir(parents=True)
    (pdata / "receipts").mkdir(parents=True)
    g3mf = pdata / "work" / "plate_1.gcode.3mf"
    raw_b = b"PK\x03\x04verified-3mf-bytes"
    g3mf.write_bytes(raw_b)
    sha = hashlib.sha256(raw_b).hexdigest()

    for bad_checks in (None, []):
        rec_doc: dict[str, Any] = {
            "slice_sha256": sha,
            "gcode_3mf_path": str(g3mf),
            "checks_passed": True,
        }
        if bad_checks is not None:
            rec_doc["check_results"] = bad_checks
        (pdata / "receipts" / f"{sha}.json").write_text(json.dumps(rec_doc), encoding="utf-8")
        p_eval = subprocess.run(
            [sys.executable, "-B", str(SAFETY_HOOK_SCRIPT)],
            input=json.dumps(
                {
                    "hookEventName": "PreToolUse",
                    "toolCall": {"id": "c_empty", "name": "bambu_start_print", "args": {"slice_sha256": sha}},
                }
            ),
            capture_output=True,
            text=True,
            env={**os.environ, "PLUGIN_DATA": str(pdata), "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=10,
            check=False,
        )
        assert p_eval.returncode == 0
        assert json.loads(p_eval.stdout.strip())["decision"] == "deny"


def test_m7_install_global_sh_default_target_bootstrap_aliases_symlink_guards_and_exclusions(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    expected_default = fake_home / ".gemini" / "config" / "plugins" / "bambu-lab"
    env_home = {**os.environ, "HOME": str(fake_home), "PYTHONDONTWRITEBYTECODE": "1"}

    # 1. Default target + --dry-run with both --bootstrap and --bootstrap-venv aliases
    for boot_flag in ("--bootstrap", "--bootstrap-venv"):
        dry = subprocess.run(
            ["bash", str(INSTALLER_SCRIPT), "--dry-run", boot_flag, "--verify"],
            capture_output=True,
            text=True,
            env=env_home,
            timeout=20,
            check=False,
        )
        assert dry.returncode == 0, dry.stderr
        assert str(expected_default) in dry.stdout
        assert "bootstrap runtime venv" in dry.stdout
        assert not (fake_home / ".gemini").exists()

    # Real default-target install (no --target-dir)
    real_def = subprocess.run(
        ["bash", str(INSTALLER_SCRIPT)],
        capture_output=True,
        text=True,
        env=env_home,
        timeout=30,
        check=False,
    )
    assert real_def.returncode == 0, real_def.stderr
    assert (expected_default / "plugin.json").is_file()
    assert (expected_default / "README.md").is_file()
    assert (expected_default / "LICENSE").is_file()

    # 2. Symlinked installer invocation (Bash 3.2 `while [ -L ... ]` loop)
    sym_bin = tmp_path / "sym_bin"
    sym_bin.mkdir()
    sym_installer = sym_bin / "install-bambu-plugin"
    sym_installer.symlink_to(INSTALLER_SCRIPT)
    sym_target = tmp_path / "sym_installed"
    sym_res = subprocess.run(
        ["bash", str(sym_installer), "--target-dir", str(sym_target)],
        capture_output=True,
        text=True,
        env=env_home,
        timeout=30,
        check=False,
    )
    assert sym_res.returncode == 0, sym_res.stderr
    assert (sym_target / "plugin.json").is_file()

    # 3. Destructive-delete guards: refuse /, HOME, shared .gemini/config, PLUGIN_SRC, subpath, symlink-into-src, and ancestor!
    link_into_src = tmp_path / "sneaky_link_to_src_sub"
    link_into_src.symlink_to(sym_target / "scripts")
    unsafe_targets = [
        "/",
        str(fake_home),
        str(fake_home / ".gemini"),
        str(fake_home / ".gemini" / "config"),
        str(fake_home / ".gemini" / "config" / "plugins"),
        str(sym_target),
        str(sym_target / "nested_inside_src" / "child"),
        str(link_into_src),
        str(tmp_path),  # ancestor containing sym_target!
    ]
    for bad_target in unsafe_targets:
        bad_run = subprocess.run(
            ["bash", str(sym_target / "scripts" / "install_global.sh"), "--target-dir", bad_target],
            capture_output=True,
            text=True,
            env=env_home,
            timeout=15,
            check=False,
        )
        assert bad_run.returncode == 2, f"Expected exit 2 for unsafe target {bad_target!r}, got {bad_run.returncode}"
    assert (sym_target / "plugin.json").is_file(), "Source tree must remain intact after all rejected targets"

    # 4. Seed dirty source copy with all 18 excluded artifact patterns and verify both rsync AND tar fallback modes
    dirty_src = sym_target
    for d_name in ("secrets", "receipts", "work", "druckdateien", "venv", ".git", ".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__"):
        (dirty_src / d_name).mkdir(exist_ok=True)
        (dirty_src / d_name / "junk.txt").write_text("exclude-me", encoding="utf-8")
    for f_name in (".DS_Store", "._plugin.json", ".secret_store.lock", ".store.lock", "printers.json", "print_history.jsonl", "stale.pyc", "stale.pyo"):
        (dirty_src / f_name).write_text("exclude-me", encoding="utf-8")
    (dirty_src / "scripts" / "__pycache__").mkdir(exist_ok=True)
    (dirty_src / "scripts" / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"\x00")

    # 4a. rsync copy mode
    clean_rsync_dst = tmp_path / "clean_rsync_dst"
    r_copy = subprocess.run(
        ["bash", str(dirty_src / "scripts" / "install_global.sh"), "--target-dir", str(clean_rsync_dst)],
        capture_output=True,
        text=True,
        env=env_home,
        timeout=30,
        check=False,
    )
    assert r_copy.returncode == 0, r_copy.stderr

    # 4b. tar fallback mode (build a PATH dir without rsync)
    no_rsync_bin = tmp_path / "no_rsync_bin"
    no_rsync_bin.mkdir()
    for tool in ("bash", "sh", "tar", "find", "rm", "mkdir", "chmod", "dirname", "basename", "readlink", "cat", "uname"):
        found_tool = shutil.which(tool)
        if found_tool:
            (no_rsync_bin / tool).symlink_to(found_tool)
    clean_tar_dst = tmp_path / "clean_tar_dst"
    t_copy = subprocess.run(
        [str(no_rsync_bin / "bash"), str(dirty_src / "scripts" / "install_global.sh"), "--target-dir", str(clean_tar_dst)],
        capture_output=True,
        text=True,
        env={**env_home, "PATH": str(no_rsync_bin)},
        timeout=30,
        check=False,
    )
    assert t_copy.returncode == 0, t_copy.stderr

    excluded_names = {
        "secrets", "receipts", "work", "druckdateien", "venv", ".git",
        ".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__",
        ".DS_Store", "._plugin.json", ".secret_store.lock", ".store.lock",
        "printers.json", "print_history.jsonl", "stale.pyc", "stale.pyo",
    }
    for dst in (clean_rsync_dst, clean_tar_dst):
        assert (dst / "plugin.json").is_file()
        for ex_name in excluded_names:
            assert not (dst / ex_name).exists(), f"Excluded artifact {ex_name!r} leaked into {dst}"
        assert list(dst.rglob("__pycache__")) == []
        assert list(dst.rglob("*.pyc")) == []

    # 5. Test --bootstrap and --bootstrap-venv + --verify offline using a pre-seeded venv wrapper in --data-dir
    for idx, flag in enumerate(("--bootstrap", "--bootstrap-venv")):
        b_target = tmp_path / f"boot_inst_{idx}"
        b_data = tmp_path / f"boot_data_{idx}"
        fake_vbin = b_data / "venv" / "bin"
        fake_vbin.mkdir(parents=True)
        for py_alias in ("python", "python3"):
            wrap = fake_vbin / py_alias
            wrap.write_text(f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n", encoding="utf-8")
            wrap.chmod(0o755)
        b_run = subprocess.run(
            [
                "bash",
                str(INSTALLER_SCRIPT),
                "--target-dir",
                str(b_target),
                "--data-dir",
                str(b_data),
                flag,
                "--verify",
            ],
            capture_output=True,
            text=True,
            env={**env_home, "BAMBU_PYTHON": sys.executable},
            timeout=60,
            check=False,
        )
        assert b_run.returncode == 0, f"{flag} --verify failed: {b_run.stderr}\n{b_run.stdout}"
        assert "Verified bambu-lab installation cleanly" in b_run.stdout
        assert list(b_target.rglob("__pycache__")) == []
        assert list(b_target.rglob("*.pyc")) == []


def test_m7_bare_stdlib_models_shim_all_17_contracts_without_pydantic(tmp_path: Path) -> None:
    bare_py = _create_bare_stdlib_venv(tmp_path / "bare_models_venv")
    probe_code = """
import json
from pathlib import Path
import sys

scripts_dir = sys.argv[1]
work_root = Path(sys.argv[2])
sys.path.insert(0, scripts_dir)

try:
    import pydantic
    raise AssertionError("Expected bare venv without pydantic")
except ModuleNotFoundError:
    pass

import bambu_runtime.models as m

assert m.HAS_PYDANTIC is False
assert len(m.PluginPaths.model_fields) == 9
assert len(m.PrinterModelSpec.model_fields) == 14
assert len(m.PrintabilityCheckItem.model_fields) == 7
assert len(m.PrintabilityReport.model_fields) == 16
assert len(m.NormalizedModelArtifact.model_fields) == 12
assert len(m.FilamentSlotRequirement.model_fields) == 8
assert len(m.ForensicSliceReceipt.model_fields) == 22
assert len(m.SliceAuditResult.model_fields) == 24
assert len(m.AmsTrayState.model_fields) == 8
assert len(m.HmsFault.model_fields) == 4
assert len(m.PrinterLiveState.model_fields) == 25
assert len(m.PrinterConfig.model_fields) == 21
assert len(m.DiscoveredPrinter.model_fields) == 7
assert len(m.PrintDispatchOptions.model_fields) == 14
assert len(m.PrintJobResult.model_fields) == 15
assert len(m.PrintOutcomeRecord.model_fields) == 21

pp = m.PluginPaths.from_roots(work_root / "plug", work_root / "data")
assert pp.bin_dir == work_root / "data" / "bin"
assert m.PluginPaths.model_validate_json(pp.to_json()) == pp

rec = m.ForensicSliceReceipt.model_validate({
    "slice_sha256": "  " + ("A" * 64) + " ",
    "gcode_3mf_path": work_root / "plate_1.gcode.3mf",
    "gcode_md5": "b" * 32,
    "estimated_time_s": "3660",
    "estimated_weight_g": 41.25,
    "checks_passed": True,
    "filaments": [{"project_slot_1based": "1", "filament_type": "PLA", "color_hex": "#00AE42"}],
})
assert rec.slice_sha256 == "a" * 64
assert rec.gcode_md5 == "B" * 32
assert isinstance(rec.filaments[0], m.FilamentSlotRequirement)
assert rec.filaments[0].filament_type == "PLA"

audit = m.SliceAuditResult(receipt=rec)
assert audit.slice_sha256 == rec.slice_sha256
assert audit.passed is True

tray = m.AmsTrayState(ams_id=1, slot_id=2, tray_type="PLA")
assert tray.global_tray_id == 6
live = m.PrinterLiveState(connected=True, ams_trays=[tray], hms_faults=[m.HmsFault(hms_code="0700_2000_0002_0001")])
live_d = live.to_dict()
assert isinstance(live_d["ams_trays"][0], dict)
assert "hmscode/0700_2000_0002_0001" in live_d["hms_faults"][0]["wiki_url"]

cfg = m.PrinterConfig(printer_id="p2s", printer_model="P2S", access_code="RawSecret123", custom_note="bench")
assert "access_code" not in cfg.to_redacted_dict()
assert cfg.to_redacted_dict()["custom_note"] == "bench"
assert cfg.model_id == "N7"

out = m.PrintOutcomeRecord(job_id="P007", status="ok", estimated_weight_g=40.0, actual_weight_g="42g", estimated_time_s=3600, actual_duration_str="1h03")
assert out.succeeded is True
assert out.actual_weight_g == 42.0
assert out.weight_calibration_factor == 1.05

for bad_int in (True, False):
    try:
        m.FilamentSlotRequirement(nozzle_temp_c=bad_int)
        raise AssertionError("Expected ValidationError for bool")
    except m.ValidationError:
        pass

for bad_flt in (float("inf"), float("nan"), "1e500"):
    try:
        m.PrintOutcomeRecord(job_id="J1", status="ok", estimated_weight_g=bad_flt)
        raise AssertionError("Expected ValidationError for non-finite float")
    except m.ValidationError:
        pass

print("STDLIB_MODELS_OK")
"""
    proc = subprocess.run(
        [str(bare_py), "-B", "-c", probe_code, str(PLUGIN_ROOT / "scripts"), str(tmp_path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, f"Bare-stdlib models probe failed:\n{proc.stderr}\n{proc.stdout}"
    assert "STDLIB_MODELS_OK" in proc.stdout


def test_m7_bare_stdlib_cold_start_and_same_session_live_mcp_stdio_venv_delegation(tmp_path: Path) -> None:
    relocated = tmp_path / "relocated_mcp"
    assert _install_relocated_plugin(relocated).returncode == 0
    relocated_server = relocated / "scripts" / "bambu_mcp_server.py"

    bare_py = _create_bare_stdlib_venv(tmp_path / "bare_mcp_venv")
    pdata = tmp_path / "fresh_user_pdata"

    bare_env = {k: v for k, v in os.environ.items() if k not in {"PLUGIN_DATA", "ANTIGRAVITY_PLUGIN_DATA", "BAMBU_PYTHON"}}
    bare_env["HOME"] = str(tmp_path / "fresh_home")
    bare_env["PLUGIN_ROOT"] = str(relocated)
    bare_env["BAMBU_DISABLE_HOST_PYTHON_FALLBACK"] = "1"
    bare_env["PYTHONDONTWRITEBYTECODE"] = "1"

    # 1. Cold-start --cli bambu_setup_environment succeeds on bare Python stdlib (exit 0)
    cli_setup = subprocess.run(
        [str(bare_py), "-B", str(relocated_server), "--data-dir", str(pdata), "--cli", "bambu_setup_environment"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env=bare_env,
    )
    assert cli_setup.returncode == 0, cli_setup.stderr
    setup_doc = json.loads(cli_setup.stdout.strip())
    assert setup_doc["ok"] is True
    assert setup_doc["result"]["ready"] is False
    assert "pydantic" in setup_doc["result"]["modules"] and setup_doc["result"]["modules"]["pydantic"] is False
    assert "cadquery" in setup_doc["result"]["modules"]
    assert len(setup_doc["result"]["supported_printers"]) == 9
    assert setup_doc["result"]["supported_printers"][0]["model_id"] == "N7"

    # 2. Cold-start --cli non-setup tool before venv exists returns structured MISSING_RUNTIME_DEPENDENCIES (exit 2)
    cli_missing = subprocess.run(
        [str(bare_py), "-B", str(relocated_server), "--data-dir", str(pdata), "--cli", "bambu_get_printer_state"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env=bare_env,
    )
    assert cli_missing.returncode == 2
    missing_doc = json.loads(cli_missing.stdout.strip())
    assert missing_doc["ok"] is False
    assert missing_doc["error_code"] == "MISSING_RUNTIME_DEPENDENCIES"

    # 3. LIVE SAME-SESSION MCP STDIO DELEGATION TEST (zero Antigravity restart needed after venv creation!)
    live_pdata = tmp_path / "live_session_pdata"
    proc = subprocess.Popen(
        [str(bare_py), "-B", str(relocated_server), "--data-dir", str(live_pdata)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=bare_env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None

        def _rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            assert line, f"MCP server closed unexpectedly; stderr={proc.stderr.read() if proc.stderr else ''}"
            return json.loads(line)

        init_resp = _rpc(1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})
        expected_manifest_ver = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
        assert expected_manifest_ver == "1.0.0"
        assert init_resp["result"]["serverInfo"]["version"] == expected_manifest_ver

        tools_resp = _rpc(2, "tools/list")
        tools = tools_resp["result"]["tools"]
        assert len(tools) == 14
        slice_tool = next(t for t in tools if t["name"] == "bambu_auto_slice_and_audit")
        assert "nozzle_diameter_mm" in slice_tool["inputSchema"]["properties"]

        res_list = _rpc(3, "resources/list")
        assert len(res_list["result"]["resources"]) == 2

        # Unknown resource returns -32002 even in bare-stdlib mode
        bad_uri_resp = _rpc(4, "resources/read", {"uri": "ui://bambu-lab/does-not-exist"})
        assert bad_uri_resp["error"]["code"] == -32002

        # Known UI resource before venv exists returns -32000 MISSING_RUNTIME_DEPENDENCIES
        missing_ui_resp = _rpc(5, "resources/read", {"uri": "ui://bambu-lab/studio-viewer"})
        assert missing_ui_resp["error"]["code"] == -32000
        assert "MISSING_RUNTIME_DEPENDENCIES" in missing_ui_resp["error"]["message"]

        # Turn 1: bambu_setup_environment reports ready == False; non-setup tool reports MISSING_RUNTIME_DEPENDENCIES
        turn1_setup = _rpc(6, "tools/call", {"name": "bambu_setup_environment", "arguments": {"install_missing_python_deps": False}})
        assert turn1_setup["result"]["isError"] is False
        assert turn1_setup["result"]["structuredContent"]["ready"] is False

        turn1_state = _rpc(7, "tools/call", {"name": "bambu_get_printer_state", "arguments": {}})
        assert turn1_state["result"]["isError"] is True
        assert json.loads(turn1_state["result"]["content"][0]["text"])["error_code"] == "MISSING_RUNTIME_DEPENDENCIES"

        # Simulate venv creation inside `<live_pdata>/venv` during the SAME live stdio session (same PID!)
        initial_pid = proc.pid
        venv_bin = live_pdata / "venv" / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        (live_pdata / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        for alias in ("python3", "python"):
            wrapper = venv_bin / alias
            wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n", encoding="utf-8")
            wrapper.chmod(0o755)

        # Turn 2 in the SAME live stdio process: non-setup tools and resources/read now delegate seamlessly!
        turn2_cfg = _rpc(
            8,
            "tools/call",
            {
                "name": "bambu_configure_printer",
                "arguments": {"printer_id": "default", "printer_model": "Bambu Lab P2S", "transport_mode": "offline_3mf"},
            },
        )
        assert turn2_cfg["result"]["isError"] is False
        assert turn2_cfg["result"]["structuredContent"]["printer_id"] == "default"

        turn2_state = _rpc(9, "tools/call", {"name": "bambu_get_printer_state", "arguments": {"printer_id": "default"}})
        assert turn2_state["result"]["isError"] is False
        assert turn2_state["result"]["structuredContent"]["model_id"] == "N7"

        turn2_ui = _rpc(10, "resources/read", {"uri": "ui://bambu-lab/studio-viewer"})
        assert "result" in turn2_ui
        assert "tailwindcss.min.js" in turn2_ui["result"]["contents"][0]["text"]
        assert proc.pid == initial_pid
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)

    # 4. Cold-start `--data-dir` pre-parse re-exec test (PLUGIN_DATA unset in env, real POSIX symlinked venv!)
    sym_pdata = tmp_path / "symlink_reexec_pdata"
    subprocess.run(
        [sys.executable, "-B", "-m", "venv", "--system-site-packages", "--without-pip", str(sym_pdata / "venv")],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert (sym_pdata / "venv" / "bin" / "python3").is_symlink()

    # 4a. Bare stdlib python re-execs into `<sym_pdata>/venv/bin/python3` via `--data-dir` pre-parser
    reexec_proc = subprocess.run(
        [str(bare_py), "-B", str(relocated_server), "--data-dir", str(sym_pdata), "--cli", "bambu_get_printer_state"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=bare_env,
    )
    assert reexec_proc.returncode == 0, f"--data-dir venv re-exec failed: {reexec_proc.stderr}\n{reexec_proc.stdout}"
    reexec_doc = json.loads(reexec_proc.stdout.strip())
    assert reexec_doc["ok"] is True
    assert reexec_doc["result"]["model_id"] == "N7"

    # 4b. Same-underlying-binary leaf-symlink test: `sys.executable` and `<sym_pdata>/venv/bin/python3`
    # resolve to the exact same binary on disk, yet `_is_already_running_venv` distinguishes `sys.prefix` and re-execs!
    same_bin_proc = subprocess.run(
        [sys.executable, "-B", str(relocated_server), "--data-dir", str(sym_pdata), "--cli", "bambu_setup_environment"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=bare_env,
    )
    assert same_bin_proc.returncode == 0, same_bin_proc.stderr
    same_bin_doc = json.loads(same_bin_proc.stdout.strip())
    assert same_bin_doc["ok"] is True
    assert same_bin_doc["result"]["ready"] is True
    assert Path(same_bin_doc["result"]["venv"]["active_python"]).parent == (sym_pdata / "venv" / "bin").resolve()


def test_m7_cross_platform_binary_discovery_pip_no_deps_fallback_and_python_selector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "cadquery==2.8.0" in env_bootstrap.RUNTIME_PIP_PACKAGES
    assert env_bootstrap.REQUIRED_MODULE_IMPORTS["cadquery"] == "cadquery"

    # 1. `find_uv_binary` must NOT leak host `/opt/pipx/bin/uv` when synthetic `which_fn` or synthetic `env["PATH"]` is given
    assert env_bootstrap.find_uv_binary(which_fn=lambda _: None) is None
    assert env_bootstrap.find_uv_binary(env={"PATH": str(tmp_path / "empty_bin")}) is None

    # 2. `discover_binaries` with `env=os.environ` enables `check_extra_os_paths` (`P3-04`), and respects hermetic `HOME`
    assert env_bootstrap._should_check_extra_os_paths(None, os.environ) is True
    assert env_bootstrap._should_check_extra_os_paths(None, {"PATH": "/custom"}) is False

    fake_home = tmp_path / "mac_linux_home"
    bambu_mac_app = fake_home / "Applications" / "Bambu Studio.app" / "Contents" / "MacOS" / "BambuStudio"
    bambu_mac_app.parent.mkdir(parents=True)
    bambu_mac_app.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bambu_mac_app.chmod(0o755)

    openscad_mac_app = fake_home / "Applications" / "OpenSCAD-2024.12.app" / "Contents" / "MacOS" / "OpenSCAD"
    openscad_mac_app.parent.mkdir(parents=True)
    openscad_mac_app.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    openscad_mac_app.chmod(0o755)

    orca_old = fake_home / "Applications" / "OrcaSlicer_Linux_V2.1.0.AppImage"
    orca_new = fake_home / "Applications" / "OrcaSlicer_Linux_V2.2.0.AppImage"
    for p in (orca_old, orca_new):
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)

    fc_bin = tmp_path / "FreeCADCmdCustom"
    fc_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fc_bin.chmod(0o755)

    # Isolate PATH lookup via monkeypatch on shutil.which while keeping `env={"HOME": ...}` (no "PATH" key -> extra_paths enabled!)
    monkeypatch.setattr(env_bootstrap.shutil, "which", lambda *a, **kw: None)
    found = env_bootstrap.discover_binaries(
        tmp_path / "disc_pdata",
        env={"HOME": str(fake_home), "FREECAD_BIN": str(fc_bin)},
    )
    assert found["bambu-studio"] == str(bambu_mac_app.resolve())
    assert found["openscad"] == str(openscad_mac_app.resolve())
    assert found["orca-slicer"] == str(orca_new.resolve())
    assert found["freecadcmd"] == str(fc_bin.resolve())

    # 3. 2-step collision-free `pip` fallback when `uv` is unavailable (`which_fn=lambda _: None`)
    recorded_pip_cmds: list[list[str]] = []

    def fake_pip_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_pip_cmds.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

    pip_res = env_bootstrap.ensure_runtime_venv(
        tmp_path / "pip_fallback_pdata",
        install_missing=True,
        subprocess_run=fake_pip_run,
        which_fn=lambda _: None,
    )
    assert pip_res["install_attempted"] is True
    assert pip_res["install_succeeded"] is True
    assert len(recorded_pip_cmds) == 3  # 1: python -m venv, 2: pip install base + non-OCP deps, 3: pip install --no-deps build123d
    venv_create_cmd, pip_step1, pip_step2 = recorded_pip_cmds
    assert venv_create_cmd[1:3] == ["-m", "venv"]
    assert "cadquery-ocp==7.9.3.1.1" in pip_step1
    assert "cadquery==2.8.0" in pip_step1
    assert "ocpsvg<0.7,>=0.6" in pip_step1
    assert "build123d==0.12.0" not in pip_step1
    assert "cadquery-ocp-novtk" not in " ".join(pip_step1)
    assert "--no-deps" in pip_step2 and "build123d==0.12.0" in pip_step2

    # 4. Simulated macOS Apple CLT Python 3.9.6 -> selects `--python 3.12` for `uv venv` and `python3.12` for stdlib venv
    monkeypatch.setattr(env_bootstrap.sys, "version_info", (3, 9, 6, "final", 0))
    uv_39_cmds: list[list[str]] = []
    env_bootstrap.ensure_runtime_venv(
        tmp_path / "mac39_uv_pdata",
        install_missing=True,
        subprocess_run=lambda cmd, **kw: (uv_39_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "ok", "")),
        which_fn=lambda name: "/opt/homebrew/bin/uv" if name == "uv" else None,
    )
    assert uv_39_cmds[0][:4] == ["/opt/homebrew/bin/uv", "venv", "--python", "3.12"]

    selected_312 = env_bootstrap._select_host_python_for_stdlib_venv(
        which_fn=lambda name: "/opt/homebrew/bin/python3.12" if name == "python3.12" else None,
        current_version=(3, 9),
    )
    assert selected_312 == "/opt/homebrew/bin/python3.12"

    # 5. `build_headless_subprocess_env` scopes TMPDIR & MPLCONFIGDIR and checks live X11 socket
    not_a_socket = tmp_path / "fake_X99"
    not_a_socket.write_text("regular file", encoding="utf-8")
    assert env_bootstrap._is_usable_x11_display_99(str(not_a_socket)) is False

    h_work = tmp_path / "scoped_work"
    h_env = env_bootstrap.build_headless_subprocess_env({"PATH": "/usr/bin"}, work_dir=h_work)
    assert h_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert Path(h_env["TMPDIR"]).is_dir() and h_work in Path(h_env["TMPDIR"]).parents
    assert Path(h_env["MPLCONFIGDIR"]).is_dir() and h_work in Path(h_env["MPLCONFIGDIR"]).parents


def test_m7_local_bridge_bare_stdlib_live_relay_jpeg_sof_work_dir_and_content_length_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Test pure-stdlib ITU-T T.81 JPEG SOFn parser when PIL.Image is None
    valid_jpeg = camera_client._reconstruct_rfc2435_jpeg(
        jtype=1,
        q=80,
        width_px=320,
        height_px=240,
        qtables=None,
        scan_data=b"\x01\x02\x03\x04\xff\xd9",
    )
    monkeypatch.setattr(camera_client, "Image", None)
    assert camera_client._verify_jpeg_bytes(valid_jpeg) == (320, 240)
    with pytest.raises(camera_client.TransportError):
        camera_client._verify_jpeg_bytes(b"\xff\xd8" + b"\x00" * 40 + b"\xff\xd9")

    # 2. Slice a test part once so we have a real verified ForensicSliceReceipt, then launch bambu_local_bridge.py
    # under a REAL pip-less bare-stdlib venv (`--without-pip`) against live `MockBambuP2SHarness`!
    pdata = tmp_path / "bridge_client_pdata"
    stl_path = tmp_path / "bridge_cube.stl"
    mesh = trimesh.creation.box(extents=[20.0, 20.0, 10.0])
    mesh.apply_translation([0.0, 0.0, 5.0])
    write_binary_stl(mesh, stl_path)
    slice_res = auto_slice_and_audit(model_path=stl_path, printer_model="Bambu Lab P2S", part_intent="standard", data_dir=pdata)

    bare_py = _create_bare_stdlib_venv(tmp_path / "bare_bridge_venv")
    bridge_work = tmp_path / "scoped_bridge_work"
    relocated = tmp_path / "relocated_for_bridge"
    assert _install_relocated_plugin(relocated).returncode == 0
    relocated_bridge = relocated / "skills" / "bambu-printer-connect" / "scripts" / "bambu_local_bridge.py"

    with MockBambuP2SHarness(access_code="StdBrg77") as harness:
        bridge_env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        bridge_env.update(
            harness.env_vars(
                extra={
                    "BAMBU_BRIDGE_TOKEN": "StdBearerToken999",
                    "BAMBU_DISABLE_HOST_PYTHON_FALLBACK": "1",
                    "BAMBU_DISABLE_VENV_REEXEC": "1",
                }
            )
        )
        proc = subprocess.Popen(
            [
                str(bare_py),
                str(relocated_bridge),
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--printer-ip",
                "127.0.0.1",
                "--serial",
                harness.serial,
                "--work-dir",
                str(bridge_work),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=bridge_env,
        )
        try:
            assert proc.stdout is not None
            ready_line = proc.stdout.readline().strip()
            assert ready_line, f"Bare-stdlib bridge failed to start: {proc.stderr.read() if proc.stderr else ''}"
            ready_doc = json.loads(ready_line)
            bridge_url = ready_doc["bridge_url"]
            parsed_u = urllib.parse.urlparse(bridge_url)

            # 2a. Invalid Content-Length -> HTTP 400
            conn1 = http.client.HTTPConnection(parsed_u.hostname, parsed_u.port, timeout=5.0)
            conn1.putrequest("POST", "/v1/control")
            conn1.putheader("Authorization", "Bearer StdBearerToken999")
            conn1.putheader("Content-Length", "not-an-integer")
            conn1.endheaders()
            resp_400 = conn1.getresponse()
            body_400 = json.loads(resp_400.read().decode("utf-8"))
            conn1.close()
            assert resp_400.status == 400
            assert body_400["error_code"] == "INVALID_CONTENT_LENGTH"

            # 2b. Oversized Content-Length (> 256 MiB) -> instant HTTP 413 without reading 300 MB
            conn2 = http.client.HTTPConnection(parsed_u.hostname, parsed_u.port, timeout=5.0)
            conn2.putrequest("POST", "/v1/print")
            conn2.putheader("Authorization", "Bearer StdBearerToken999")
            conn2.putheader("Content-Length", str(300 * 1024 * 1024))
            conn2.endheaders()
            resp_413 = conn2.getresponse()
            body_413 = json.loads(resp_413.read().decode("utf-8"))
            conn2.close()
            assert resp_413.status == 413
            assert body_413["error_code"] == "PAYLOAD_TOO_LARGE"

            # 2c. Full live relay over bare stdlib: state, camera, print dispatch, and control!
            monkeypatch.setenv("BAMBU_BRIDGE_TOKEN", "StdBearerToken999")
            configure_printer_profile(
                printer_id="stdlib_brg",
                transport_mode="local_bridge",
                bridge_url=bridge_url,
                data_dir=pdata,
            )
            st = get_printer_live_state("stdlib_brg", data_dir=pdata)
            assert st.connected is True and st.transport_mode == "local_bridge"

            cam = capture_camera_snapshot_for_printer("stdlib_brg", tmp_path / "stdlib_cam.jpg", data_dir=pdata)
            assert cam["available"] is True and Path(cam["snapshot_path"]).is_file()
            assert bridge_work.is_dir(), "Expected scoped --work-dir to be used for staged transfers"

            job = start_verified_print(
                PrintDispatchOptions(
                    slice_sha256=slice_res.receipt.slice_sha256,
                    printer_id="stdlib_brg",
                    human_confirmed=True,
                ),
                data_dir=pdata,
            )
            assert job.dispatched is True
            assert len(harness.uploaded_files) == 1
            assert len(harness.received_project_files) == 1

            ctrl = control_active_print(action="pause", printer_id="stdlib_brg", data_dir=pdata)
            assert ctrl["dispatched"] is True
        finally:
            proc.terminate()
            proc.wait(timeout=5.0)

    assert list(relocated.rglob("__pycache__")) == []
    assert list(relocated.rglob("*.pyc")) == []


def test_m7_default_home_vault_secret_redaction_and_nozzle_diameter_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Default-dir `~/.local/share/antigravity-bambu-lab/secrets/*.enc` redaction (`P3-09`)
    fake_home = tmp_path / "vault_home"
    default_pdata = fake_home / ".local" / "share" / "antigravity-bambu-lab"
    vault_secret = "VaultHomeSec42!"
    secret_store.store_secret("default.access_code", vault_secret, data_dir=default_pdata)

    b64_bblp = base64.b64encode(f"bblp:{vault_secret}".encode("utf-8")).decode("ascii")
    url_enc = urllib.parse.quote(vault_secret, safe="")
    sample = {
        "msg": f"raw={vault_secret} url={url_enc} auth={b64_bblp}",
    }
    scrubbed_none = secret_store.redact_secrets(sample, data_dir=None, env={"HOME": str(fake_home)})
    assert vault_secret not in scrubbed_none["msg"]
    assert url_enc not in scrubbed_none["msg"]
    assert b64_bblp not in scrubbed_none["msg"]
    assert scrubbed_none["msg"].count("[REDACTED]") == 3

    scrubbed_unexpanded = secret_store.redact_secrets(
        sample,
        data_dir="${PLUGIN_DATA}",
        env={"HOME": str(fake_home), "PLUGIN_DATA": "${PLUGIN_DATA}"},
    )
    assert vault_secret not in scrubbed_unexpanded["msg"]

    # Non-existent default dir must NEVER be created during redaction
    clean_home = tmp_path / "untouched_home"
    clean_home.mkdir()
    secret_store.redact_secrets({"msg": "hello"}, data_dir=None, env={"HOME": str(clean_home)})
    assert not (clean_home / ".local").exists()

    # 2. 4-tier `nozzle_diameter_mm` resolution & forwarding on `bambu_auto_slice_and_audit`
    nozzle_pdata = tmp_path / "nozzle_pdata"
    configure_printer_profile(
        printer_id="default",
        printer_model="Bambu Lab P2S",
        transport_mode="offline_3mf",
        nozzle_diameter_mm=0.2,
        data_dir=nozzle_pdata,
    )
    # Tier 4 (unmatched model -> 0.4)
    assert bambu_mcp_server._resolve_slice_nozzle_diameter_mm({"printer_model": "Bambu Lab A1 Mini"}, data_dir=nozzle_pdata) == 0.4
    # Tier 3 (configured printer `nozzle_diameter_mm` == 0.2)
    assert bambu_mcp_server._resolve_slice_nozzle_diameter_mm({"printer_model": "Bambu Lab P2S"}, data_dir=nozzle_pdata) == 0.2
    # Tier 2 (`overrides["nozzle_diameter"]` == ["0.8"])
    assert (
        bambu_mcp_server._resolve_slice_nozzle_diameter_mm(
            {"printer_model": "Bambu Lab P2S", "overrides": {"nozzle_diameter": ["0.8"]}},
            data_dir=nozzle_pdata,
        )
        == 0.8
    )
    # Tier 1 (explicit `nozzle_diameter_mm` == 0.6)
    assert (
        bambu_mcp_server._resolve_slice_nozzle_diameter_mm(
            {"printer_model": "Bambu Lab P2S", "nozzle_diameter_mm": 0.6, "overrides": {"nozzle_diameter": ["0.8"]}},
            data_dir=nozzle_pdata,
        )
        == 0.6
    )

    for bad_noz in (0, -0.4, True, "nan"):
        with pytest.raises(bambu_mcp_server.ToolInputError) as exc_info:
            bambu_mcp_server._resolve_slice_nozzle_diameter_mm({"nozzle_diameter_mm": bad_noz}, data_dir=nozzle_pdata)
        assert exc_info.value.error_code == "INVALID_NOZZLE_DIAMETER"
