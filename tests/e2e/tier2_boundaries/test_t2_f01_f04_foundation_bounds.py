"""Tier 2 Boundary, Malformed-Input & Security E2E Tests for Foundation Features F1–F4 (21 tests)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess

import pytest

from tests.e2e.helpers import (
    AGENTS_MD_PATH,
    HOOKS_JSON_PATH,
    MCP_CONFIG_PATH,
    MCP_SERVER_SCRIPT,
    PLUGIN_JSON_PATH,
    PLUGIN_ROOT,
    PLUGINS_JSON_PATH,
    WORKSPACE_ROOT,
    PluginRootSnapshot,
    assert_cli_error,
    assert_cli_ok,
    assert_no_secret_leak,
    resolve_host_python,
    write_binary_stl_box,
)


# ---------------------------------------------------------------------------
# F1 — Native Antigravity Plugin Package & Workspace Registration Bounds (5)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F1")
def test_f01_bound_no_claude_style_nested_hooks_dir_trap_and_zero_hardcoded_secrets(
    plugin_root_guard,
) -> None:
    assert HOOKS_JSON_PATH.is_file()
    assert not (PLUGIN_ROOT / "hooks" / "hooks.json").exists()

    for manifest in (PLUGIN_JSON_PATH, MCP_CONFIG_PATH, HOOKS_JSON_PATH, AGENTS_MD_PATH, PLUGINS_JSON_PATH):
        txt = manifest.read_text(encoding="utf-8")
        assert re.search(r"\b192\.168\.\d+\.\d+\b", txt) is None
        assert re.search(r"\b10\.\d+\.\d+\.\d+\b", txt) is None
        assert "Bearer " not in txt


@pytest.mark.tier2
@pytest.mark.feature("F1")
def test_f01_bound_plugins_json_no_invalid_include_only_patterns_and_teamwork_intact(
    plugin_root_guard,
) -> None:
    doc = json.loads(PLUGINS_JSON_PATH.read_text(encoding="utf-8"))
    for entry in doc.get("entries", []):
        if isinstance(entry, dict):
            for pat in entry.get("include_only", []):
                assert not str(pat).startswith("/")
                assert ".." not in str(pat)

    orig_req = WORKSPACE_ROOT / ".agents" / "teamwork" / "ORIGINAL_REQUEST.md"
    if orig_req.parent.exists():
        assert orig_req.is_file()
        assert orig_req.stat().st_size > 100


@pytest.mark.tier2
@pytest.mark.feature("F1")
def test_f01_bound_mcp_config_rejects_legacy_sse_and_cwd_fragile_args(
    tmp_path: Path, plugin_root_guard
) -> None:
    raw_txt = MCP_CONFIG_PATH.read_text(encoding="utf-8")
    assert "/sse" not in raw_txt.lower()
    doc = json.loads(raw_txt)
    srv = next(iter(doc["mcpServers"].values()))
    expanded_args = [
        a.replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT)).replace("${PLUGIN_DATA}", str(tmp_path / "data"))
        for a in srv["args"]
    ]
    proc = subprocess.run(
        [resolve_host_python(), *expanded_args, "--cli", "bambu_setup_environment", "--args-json", "{}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd="/tmp",
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["ok"] is True


@pytest.mark.tier2
@pytest.mark.feature("F1")
def test_f01_bound_rules_agents_md_strict_byte_cap_and_no_placeholder_stubs(
    plugin_root_guard,
) -> None:
    size = os.path.getsize(AGENTS_MD_PATH)
    assert size < 24_000
    txt = AGENTS_MD_PATH.read_text(encoding="utf-8")
    for stub in ("TODO", "FIXME", "PLACEHOLDER", "TBD"):
        assert re.search(rf"\b{stub}\b", txt) is None


@pytest.mark.tier2
@pytest.mark.feature("F1")
def test_f01_bound_plugin_root_strict_immutability_across_tool_invocations(
    cli_runner, safety_hook_runner, tmp_path: Path
) -> None:
    snap = PluginRootSnapshot.capture()
    assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    assert_cli_ok(cli_runner("bambu_configure_printer", {"transport_mode": "offline_3mf"}))
    stl = write_binary_stl_box(tmp_path / "imm.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    rc, doc, _, _ = safety_hook_runner(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}
    )
    assert rc == 0 and doc is not None and doc["decision"] == "force_ask"
    snap.assert_untouched()


# ---------------------------------------------------------------------------
# F2 — ${PLUGIN_DATA} Runtime & Isolated Venv Bootstrap Boundaries (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F2")
def test_f02_bound_unwritable_file_as_data_dir_returns_clean_exit2_json_error(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    not_a_dir = tmp_path / "regular_file_not_dir"
    not_a_dir.write_text("occupied", encoding="utf-8")
    res = cli_runner("bambu_setup_environment", {}, data_dir=not_a_dir)
    assert_cli_error(res, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F2")
def test_f02_bound_empty_path_gracefully_reports_missing_external_binaries(
    cli_runner, plugin_root_guard
) -> None:
    res = assert_cli_ok(
        cli_runner(
            "bambu_setup_environment",
            {},
            env_overrides={
                "PATH": "/usr/bin:/bin",
                "BLENDER_PATH": "",
                "BLENDER_BIN": "",
                "BAMBU_STUDIO_BIN": "",
                "ORCA_SLICER_BIN": "",
            },
        )
    )
    assert res["ready"] is True
    assert res["builtin_planar_slicer"] is True
    assert res["modules"]["build123d"] is True
    for ext_bin in ("bambu-studio", "orca-slicer", "freecadcmd", "blender", "openscad"):
        assert res["binaries"][ext_bin] is None


@pytest.mark.tier2
@pytest.mark.feature("F2")
def test_f02_bound_idempotent_repeated_setup_tightens_loose_0777_secrets_dir_to_0700(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    sec_dir = plugin_data_dir / "secrets"
    sec_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(sec_dir, 0o777)

    assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    assert stat.S_IMODE(sec_dir.stat().st_mode) == 0o700


@pytest.mark.tier2
@pytest.mark.feature("F2")
def test_f02_bound_data_dir_with_spaces_and_unicode_characters(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    unicode_dir = tmp_path / "Bambu Daten ÄÖÜ 2026"
    res = assert_cli_ok(cli_runner("bambu_setup_environment", {}, data_dir=unicode_dir))
    assert res["data_dir"] == str(unicode_dir.resolve())
    assert (unicode_dir / "secrets").is_dir()
    assert (unicode_dir / "druckdateien").is_dir()


@pytest.mark.tier2
@pytest.mark.feature("F2")
def test_f02_bound_invalid_type_for_install_missing_python_deps_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner("bambu_setup_environment", {"install_missing_python_deps": {"bad": 123}})
    assert_cli_error(res, expected_exit=2)


# ---------------------------------------------------------------------------
# F3 — Zero-Leak Credential & Printer Configuration Vault Boundaries (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f03_bound_invalid_transport_mode_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner("bambu_configure_printer", {"transport_mode": "telepathy_mqtt"})
    assert_cli_error(res, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f03_bound_unknown_printer_model_and_invalid_nozzle_diameter_rejected(
    cli_runner, plugin_root_guard
) -> None:
    r1 = cli_runner("bambu_configure_printer", {"printer_model": "Ender 3 Pro"})
    assert_cli_error(r1, expected_exit=2)

    r2 = cli_runner("bambu_configure_printer", {"nozzle_diameter_mm": 1.75})
    assert_cli_error(r2, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f03_bound_error_paths_scrub_secret_from_stdout_stderr_and_logs(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    secret = "SuperLeak99"
    env = {"BAMBU_LAN_ACCESS_CODE": secret}
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "transport_mode": "lan_direct",
                "printer_ip": "127.0.0.1",
                "mqtt_port": 1,
                "ftps_port": 1,
            },
            env_overrides=env,
        )
    )
    err_cli = cli_runner("bambu_get_printer_state", {}, env_overrides=env)
    assert_cli_error(err_cli, expected_exit=2)
    assert_no_secret_leak(err_cli.stdout + err_cli.stderr, [secret], context="connection error output")

    for p in plugin_data_dir.rglob("*"):
        if p.is_file() and "secrets" not in p.parts:
            assert_no_secret_leak(p, [secret], context=str(p))


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f03_bound_unset_env_secret_on_lan_direct_fails_cleanly_without_crash(
    cli_runner, plugin_root_guard
) -> None:
    env = {"BAMBU_LAN_ACCESS_CODE": ""}
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {"transport_mode": "lan_direct", "printer_ip": "127.0.0.1"},
            env_overrides=env,
        )
    )
    err = assert_cli_error(cli_runner("bambu_get_printer_state", {}, env_overrides=env), expected_exit=2)
    assert "BAMBU_LAN_ACCESS_CODE" in err["message"] or "Access Code" in err["message"]


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f03_bound_corrupted_printers_json_handled_without_unhandled_traceback(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    (plugin_data_dir / "printers.json").write_text("{bad", encoding="utf-8")
    res = cli_runner("bambu_get_printer_state", {})
    assert "Traceback (most recent call last):" not in res.stdout
    assert "Traceback (most recent call last):" not in res.stderr
    assert res.returncode in (0, 2)
    assert isinstance(res.payload, dict)


# ---------------------------------------------------------------------------
# F4 — Root PreToolUse Hardware Safety Hook Boundaries & Attack Vectors (6)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_missing_or_non_hex_or_traversal_slice_sha256_denied_exit0(
    safety_hook_runner, plugin_root_guard
) -> None:
    for bad_args in (
        {},
        {"slice_sha256": ""},
        {"slice_sha256": "../../etc/passwd"},
        {"slice_sha256": "z" * 64},
    ):
        rc, doc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_start_print", "args": bad_args}})
        assert rc == 0
        assert doc is not None and doc["decision"] == "deny"
        assert "SAFETY BLOCK" in doc["reason"]


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_nonexistent_receipt_file_denied_exit0(
    safety_hook_runner, plugin_root_guard
) -> None:
    rc, doc, _, _ = safety_hook_runner(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": "a" * 64}}}
    )
    assert rc == 0
    assert doc is not None and doc["decision"] == "deny"


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_receipt_with_checks_passed_false_denied_exit0(
    cli_runner, safety_hook_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "false_rec.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = sliced["slice_sha256"]
    rfile = plugin_data_dir / "receipts" / f"{sha}.json"
    rdoc = json.loads(rfile.read_text(encoding="utf-8"))
    rdoc["checks_passed"] = False
    rfile.write_text(json.dumps(rdoc), encoding="utf-8")

    rc, doc, _, _ = safety_hook_runner(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}
    )
    assert rc == 0 and doc is not None and doc["decision"] == "deny"


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_post_audit_1_byte_tampered_gcode_3mf_on_disk_denied_exit0(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "tamper.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = sliced["slice_sha256"]
    gpath = Path(sliced["gcode_3mf_path"])
    raw = bytearray(gpath.read_bytes())
    raw[-1] ^= 0xFF
    gpath.write_bytes(bytes(raw))

    rc, doc, _, _ = safety_hook_runner(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}
    )
    assert rc == 0 and doc is not None and doc["decision"] == "deny"


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_send_raw_command_always_denied_direct_and_nested_call_mcp_tool(
    safety_hook_runner, plugin_root_guard
) -> None:
    rc1, d1, _, _ = safety_hook_runner(
        {"toolCall": {"name": "bambu_send_raw_command", "args": {"gcode": "M109 S290"}}}
    )
    assert rc1 == 0 and d1 is not None and d1["decision"] == "deny"

    rc2, d2, _, _ = safety_hook_runner(
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_send_raw_command",
                    "Arguments": {"gcode": "G28"},
                },
            }
        }
    )
    assert rc2 == 0 and d2 is not None and d2["decision"] == "deny"


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f04_bound_malformed_or_empty_stdin_json_fails_closed_deny_exit0_strict_protojson(
    safety_hook_runner, plugin_root_guard
) -> None:
    allowed_keys = {"decision", "reason", "permissionOverrides", "overwrite"}
    for raw_in in ("", "{corrupt_json"):
        rc, doc, _, _ = safety_hook_runner(raw_in)
        assert rc == 0
        assert doc is not None and doc["decision"] == "deny"
        assert set(doc.keys()).issubset(allowed_keys)
    _ = MCP_SERVER_SCRIPT
