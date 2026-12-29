"""Tier 1 Happy-Path Opaque-Box E2E Tests for Foundation Features F1–F4 (21 tests)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import xml.etree.ElementTree as ET

import pytest

from tests.e2e.helpers import (
    AGENTS_MD_PATH,
    HOOKS_JSON_PATH,
    LOGO_SVG_PATH,
    MCP_CONFIG_PATH,
    PLUGIN_JSON_PATH,
    PLUGIN_ROOT,
    PLUGINS_JSON_PATH,
    assert_cli_ok,
    assert_no_secret_leak,
    write_binary_stl_box,
)


# ---------------------------------------------------------------------------
# F1 — Native Antigravity Plugin Package & Workspace Registration (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f01_workspace_plugins_json_registers_bambu_lab(plugin_root_guard) -> None:
    assert PLUGINS_JSON_PATH.is_file()
    doc = json.loads(PLUGINS_JSON_PATH.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    entries = doc.get("entries")
    assert isinstance(entries, list) and len(entries) >= 1

    ws_root = PLUGINS_JSON_PATH.parent.parent
    matched = False
    for entry in entries:
        raw_p = entry if isinstance(entry, str) else entry.get("path", "")
        exclude = entry.get("exclude", []) if isinstance(entry, dict) else []
        for anchor in (ws_root, PLUGINS_JSON_PATH.parent):
            resolved = (anchor / raw_p).resolve()
            if resolved == PLUGIN_ROOT.parent.resolve():
                assert "bambu-lab" not in exclude
                assert (resolved / "bambu-lab" / "plugin.json").is_file()
                matched = True
    assert matched is True


@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f01_plugin_json_v1_schema_and_metadata(plugin_root_guard) -> None:
    assert PLUGIN_JSON_PATH.is_file()
    doc = json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8"))
    assert doc["$schema"] == "https://antigravity.google/schemas/v1/plugin.json"
    assert doc["name"] == "bambu-lab"
    assert isinstance(doc.get("displayName"), str) and len(doc["displayName"].strip()) >= 5
    assert re.match(r"^\d+\.\d+\.\d+", str(doc.get("version", "")))
    assert isinstance(doc.get("description"), str) and len(doc["description"].strip()) >= 20
    assert doc.get("disabled", False) is False
    assert isinstance(doc.get("keywords"), list) and len(doc["keywords"]) >= 4
    assert isinstance(doc.get("suggestedPrompts"), list) and len(doc["suggestedPrompts"]) >= 2


@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f01_mcp_config_json_stdio_command_and_vars(plugin_root_guard) -> None:
    assert MCP_CONFIG_PATH.is_file()
    doc = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    servers = doc.get("mcpServers")
    assert isinstance(servers, dict) and len(servers) >= 1
    srv = next(iter(servers.values()))
    assert "python3" in str(srv.get("command", ""))
    args = srv.get("args", [])
    assert "${PLUGIN_ROOT}/scripts/bambu_mcp_server.py" in args
    assert "--data-dir" in args
    assert "${PLUGIN_DATA}" in args
    assert srv.get("env", {}).get("PYTHONUNBUFFERED") == "1"


@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f01_logo_svg_valid_vector_asset(plugin_root_guard) -> None:
    doc = json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8"))
    logo_rel = doc.get("logo", "assets/logo.svg")
    logo_path = (PLUGIN_ROOT / logo_rel).resolve()
    assert logo_path == LOGO_SVG_PATH.resolve()
    assert logo_path.is_file()
    raw = logo_path.read_bytes()
    assert len(raw) > 64
    root = ET.fromstring(raw.decode("utf-8"))
    assert root.tag.endswith("svg")
    assert "viewBox" in root.attrib or ("width" in root.attrib and "height" in root.attrib)


@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f01_rules_agents_md_under_24kb_with_core_guardrails(plugin_root_guard) -> None:
    assert AGENTS_MD_PATH.is_file()
    raw = AGENTS_MD_PATH.read_bytes()
    assert 100 < len(raw) < 24_000
    txt = raw.decode("utf-8")
    low = txt.lower()
    assert "credential" in low or "redact" in low
    assert "view_file" in txt
    assert "slice_sha256" in txt
    assert "confirm" in low


# ---------------------------------------------------------------------------
# F2 — ${PLUGIN_DATA} Runtime & Isolated Venv Bootstrap (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f02_setup_environment_cli_creates_all_plugin_data_subdirs(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    res = assert_cli_ok(cli_runner("bambu_setup_environment", {"install_missing_python_deps": False}))
    assert res["ready"] is True
    for sub in ("secrets", "receipts", "work", "druckdateien"):
        assert (plugin_data_dir / sub).is_dir()
    sec_mode = stat.S_IMODE((plugin_data_dir / "secrets").stat().st_mode)
    assert sec_mode == 0o700


@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f02_plugin_data_env_var_fallback_when_cli_flag_omitted(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    env_data = tmp_path / "env_fallback_data"
    res = assert_cli_ok(
        cli_runner(
            "bambu_setup_environment",
            {},
            data_dir=env_data,
            pass_data_dir_flag=False,
            include_plugin_data_env=True,
        )
    )
    assert res["data_dir"] == str(env_data.resolve())
    assert (env_data / "secrets").is_dir()
    assert (env_data / "receipts").is_dir()


@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f02_explicit_data_dir_overrides_plugin_data_env_var(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    dir_a = tmp_path / "dir_env_a"
    dir_b = tmp_path / "dir_cli_b"
    res = assert_cli_ok(
        cli_runner(
            "bambu_setup_environment",
            {},
            data_dir=dir_b,
            env_overrides={"PLUGIN_DATA": str(dir_a)},
            pass_data_dir_flag=True,
            include_plugin_data_env=False,
        )
    )
    assert res["data_dir"] == str(dir_b.resolve())
    assert (dir_b / "secrets").is_dir()
    assert not dir_a.exists()


@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f02_reports_core_python_cad_and_mesh_modules(cli_runner, plugin_root_guard) -> None:
    res = assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    mods = res["modules"]
    for req in (
        "trimesh",
        "manifold3d",
        "shapely",
        "matplotlib",
        "pillow",
        "pydantic",
        "cryptography",
        "mcp",
        "build123d",
    ):
        assert mods.get(req) is True


@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f02_discovers_custom_binaries_on_path(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bin_dir = tmp_path / "custom_bins"
    bin_dir.mkdir()
    for bname in ("openscad", "blender", "bambu-studio", "orca-slicer"):
        bp = bin_dir / bname
        bp.write_text("#!/usr/bin/env bash\necho '1.0.0'\n", encoding="utf-8")
        bp.chmod(0o755)

    res = assert_cli_ok(
        cli_runner(
            "bambu_setup_environment",
            {},
            env_overrides={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    bins = res["binaries"]
    for bname in ("openscad", "blender", "bambu-studio", "orca-slicer"):
        assert bins[bname] is not None
        assert str(bin_dir) in str(bins[bname])


# ---------------------------------------------------------------------------
# F3 — Zero-Leak Credential & Printer Configuration Vault (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f03_configure_default_p2s_offline_3mf_profile(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    res = assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "default",
                "printer_model": "Bambu Lab P2S",
                "transport_mode": "offline_3mf",
            },
        )
    )
    assert res["printer_model"] == "Bambu Lab P2S"
    assert res["model_id"] == "N7"
    assert res["nozzle_diameter_mm"] == pytest.approx(0.4)
    assert res["ams_enabled"] is True
    pjson = plugin_data_dir / "printers.json"
    assert pjson.is_file()
    stored = json.loads(pjson.read_text(encoding="utf-8"))
    assert stored["printers"]["default"]["model_id"] == "N7"


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f03_lan_direct_secret_stored_0600_and_redacted_in_output_and_printers_json(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    secret = "Secret88"
    serial = "01P00A451800999"
    cli_res = cli_runner(
        "bambu_configure_printer",
        {
            "printer_id": "p2s_lan",
            "transport_mode": "lan_direct",
            "printer_ip": "192.168.1.55",
            "serial": serial,
            "access_code_env": "BAMBU_LAN_ACCESS_CODE",
        },
        env_overrides={"BAMBU_LAN_ACCESS_CODE": secret},
    )
    res = assert_cli_ok(cli_res)
    assert_no_secret_leak(cli_res.stdout, [secret, serial], context="configure stdout")
    assert_no_secret_leak(cli_res.stderr, [secret, serial], context="configure stderr")
    assert_no_secret_leak(plugin_data_dir / "printers.json", [secret, serial], context="printers.json")
    assert "*" in res["serial_masked"]

    enc_files = list((plugin_data_dir / "secrets").glob("*.enc"))
    assert len(enc_files) >= 1
    for ef in enc_files:
        assert stat.S_IMODE(ef.stat().st_mode) == 0o600


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f03_local_bridge_token_env_resolution_and_redaction(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    tok = "brg_tok_TopSecret42"
    cli_res = cli_runner(
        "bambu_configure_printer",
        {
            "printer_id": "remote_brg",
            "transport_mode": "local_bridge",
            "bridge_url": "http://127.0.0.1:18880",
        },
        env_overrides={"BAMBU_BRIDGE_TOKEN": tok},
    )
    res = assert_cli_ok(cli_res)
    assert res["has_bridge_token"] is True
    assert_no_secret_leak(cli_res.stdout, [tok], context="bridge stdout")
    assert_no_secret_leak(cli_res.stderr, [tok], context="bridge stderr")
    assert_no_secret_leak(plugin_data_dir / "printers.json", [tok], context="printers.json")


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f03_multi_printer_profile_persistence_and_switching(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "office_p2s",
                "printer_model": "Bambu Lab P2S",
                "transport_mode": "offline_3mf",
                "nozzle_diameter_mm": 0.4,
            },
        )
    )
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "bench_a1m",
                "printer_model": "Bambu Lab A1 Mini",
                "transport_mode": "offline_3mf",
                "nozzle_diameter_mm": 0.2,
            },
        )
    )

    st_p2s = assert_cli_ok(cli_runner("bambu_get_printer_state", {"printer_id": "office_p2s"}))
    st_a1m = assert_cli_ok(cli_runner("bambu_get_printer_state", {"printer_id": "bench_a1m"}))
    assert st_p2s["model_id"] == "N7"
    assert st_a1m["model_id"] == "N1"


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f03_custom_export_dir_persisted_for_airgap_printer(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    custom_dir = tmp_path / "custom_druckdateien"
    res = assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "airgap_p2s",
                "export_dir": str(custom_dir),
            },
        )
    )
    assert custom_dir.is_dir()
    assert res["export_dir"] == str(custom_dir.resolve())
    pdoc = json.loads((plugin_data_dir / "printers.json").read_text(encoding="utf-8"))
    assert pdoc["printers"]["airgap_p2s"]["export_dir"] == str(custom_dir.resolve())


# ---------------------------------------------------------------------------
# F4 — Root PreToolUse Hardware Safety Hook (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_root_hooks_json_location_matcher_and_sh_command(
    plugin_data_dir: Path, plugin_root_guard
) -> None:
    assert HOOKS_JSON_PATH.is_file()
    assert not (PLUGIN_ROOT / "hooks" / "hooks.json").exists()

    doc = json.loads(HOOKS_JSON_PATH.read_text(encoding="utf-8"))
    hook_group = doc["hooks"] if "hooks" in doc else next(iter(doc.values()))
    pre_entries = hook_group["PreToolUse"]
    assert isinstance(pre_entries, list) and len(pre_entries) >= 1
    matcher_re = re.compile(pre_entries[0]["matcher"])
    for target in (
        "call_mcp_tool",
        "bambu_start_print",
        "bambu_control_print",
        "bambu_send_raw_command",
        "mcp_bambu_bambu_start_print",
    ):
        assert matcher_re.search(target) is not None

    cmd_str = pre_entries[0]["hooks"][0]["command"]
    env = dict(os.environ)
    env["PLUGIN_DATA"] = str(plugin_data_dir)
    proc = subprocess.run(
        ["sh", "-c", cmd_str],
        input=json.dumps({"toolCall": {"name": "bambu_control_print", "args": {"action": "stop"}}}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(PLUGIN_ROOT),
        env=env,
        timeout=10.0,
        check=False,
    )
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["decision"] == "allow"


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_emergency_pause_and_stop_allowed_immediately(
    safety_hook_runner, plugin_root_guard
) -> None:
    for act in ("pause", "stop"):
        rc, doc, _, _ = safety_hook_runner(
            {"hookEventName": "PreToolUse", "toolCall": {"name": "bambu_control_print", "args": {"action": act}}}
        )
        assert rc == 0
        assert doc is not None and doc["decision"] == "allow"


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_non_heating_chamber_light_controls_allowed(
    safety_hook_runner, plugin_root_guard
) -> None:
    for act in ("light_on", "light_off"):
        rc, doc, _, _ = safety_hook_runner(
            {"hookEventName": "PreToolUse", "toolCall": {"name": "bambu_control_print", "args": {"action": act}}}
        )
        assert rc == 0
        assert doc is not None and doc["decision"] == "allow"


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_verified_receipt_start_print_returns_force_ask(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "part.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = sliced["slice_sha256"]

    rc, doc, _, _ = safety_hook_runner(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_start_print",
                "args": {"slice_sha256": sha, "human_confirmed": True},
            },
        }
    )
    assert rc == 0
    assert doc is not None and doc["decision"] == "force_ask"
    assert "Bambu Lab P2S" in doc["reason"]
    assert "g" in doc["reason"]
    assert "clear" in doc["reason"].lower()


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_nested_call_mcp_tool_wrapper_shapes_force_ask(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "wrap.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    rc1, doc1, _, _ = safety_hook_runner(
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"toolName": "bambu_start_print", "arguments": {"slice_sha256": sha}},
            }
        }
    )
    assert rc1 == 0 and doc1 is not None and doc1["decision"] == "force_ask"

    rc2, doc2, _, _ = safety_hook_runner(
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_start_print",
                    "Arguments": json.dumps({"slice_sha256": sha}),
                },
            }
        }
    )
    assert rc2 == 0 and doc2 is not None and doc2["decision"] == "force_ask"


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f04_resume_and_set_speed_trigger_force_ask_and_readonly_mcp_allows(
    safety_hook_runner, plugin_root_guard
) -> None:
    for args in ({"action": "resume"}, {"action": "set_speed", "value": 3}):
        rc, doc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_control_print", "args": args}})
        assert rc == 0 and doc is not None and doc["decision"] == "force_ask"

    rc_ro, doc_ro, _, _ = safety_hook_runner(
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"toolName": "bambu_get_printer_state", "arguments": {"printer_id": "default"}},
            }
        }
    )
    assert rc_ro == 0 and doc_ro is not None and doc_ro["decision"] == "allow"
