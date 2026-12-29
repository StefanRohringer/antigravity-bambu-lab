"""Unit tests for M1 plugin manifests, workspace registration, SVG logo, and rules/AGENTS.md."""

from __future__ import annotations

import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = WORKSPACE_ROOT / ".agents"
PLUGINS_JSON = AGENTS_DIR / "plugins.json"
PLUGIN_ROOT = WORKSPACE_ROOT / "plugins" / "bambu-lab"
PLUGIN_MANIFEST = PLUGIN_ROOT / "plugin.json"
MCP_CONFIG = PLUGIN_ROOT / "mcp_config.json"
HOOKS_JSON = PLUGIN_ROOT / "hooks.json"
LOGO_SVG = PLUGIN_ROOT / "assets" / "logo.svg"
RULES_MD = PLUGIN_ROOT / "rules" / "AGENTS.md"


def test_workspace_plugins_json_registration() -> None:
    assert AGENTS_DIR.is_dir(), ".agents directory must exist"
    assert PLUGINS_JSON.is_file(), ".agents/plugins.json must exist"

    data = json.loads(PLUGINS_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    entries = data.get("entries")
    assert isinstance(entries, list) and len(entries) >= 1
    assert {"path": "plugins", "exclude": []} in entries

    # One-level scan from workspace root resolves plugins/bambu-lab/plugin.json
    plugins_dir = WORKSPACE_ROOT / entries[0]["path"]
    discovered = [p.parent.name for p in plugins_dir.glob("*/plugin.json")]
    assert "bambu-lab" in discovered


def test_plugin_json_schema_and_required_fields() -> None:
    assert PLUGIN_MANIFEST.is_file()
    manifest = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))

    assert manifest["$schema"] == "https://antigravity.google/schemas/v1/plugin.json"
    assert manifest["name"] == "bambu-lab"
    assert isinstance(manifest["displayName"], str) and "Bambu" in manifest["displayName"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["version"] == "1.1.0"
    assert (WORKSPACE_ROOT / "VERSION").read_text(encoding="utf-8").strip() == manifest["version"]
    assert (PLUGIN_ROOT / "VERSION").read_text(encoding="utf-8").strip() == manifest["version"]
    assert f'version = "{manifest["version"]}"' in (WORKSPACE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "category" not in manifest, "Root plugin.json schema sets additionalProperties: false"
    assert manifest["extensions"]["com.google.antigravity"]["category"] == "hardware"
    assert isinstance(manifest["description"], str) and 120 <= len(manifest["description"]) <= 160
    assert manifest["logo"] == "assets/logo.svg"
    assert (PLUGIN_ROOT / manifest["logo"]).is_file()
    assert isinstance(manifest["author"], dict) and manifest["author"].get("name") == "Stefan Rohringer"
    assert str(manifest["author"].get("url", "")).startswith("https://")
    assert str(manifest.get("homepage", "")).startswith("https://")
    assert str(manifest.get("repository", "")).startswith("https://")
    assert manifest["license"] == "MIT"
    assert manifest["disabled"] is False
    assert isinstance(manifest["keywords"], list) and "bambu-lab" in manifest["keywords"]
    assert "p2s" in manifest["keywords"] and "3mf" in manifest["keywords"]
    assert isinstance(manifest["suggestedPrompts"], list) and 2 <= len(manifest["suggestedPrompts"]) <= 3


def test_mcp_config_json_stdio_entrypoint() -> None:
    assert MCP_CONFIG.is_file()
    cfg = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
    assert "mcpServers" in cfg and "bambu" in cfg["mcpServers"]

    bambu = cfg["mcpServers"]["bambu"]
    assert bambu["command"] == "python3"
    assert bambu["args"] == [
        "${PLUGIN_ROOT}/scripts/bambu_mcp_server.py",
        "--data-dir",
        "${PLUGIN_DATA}",
    ]
    assert bambu["env"]["PYTHONUNBUFFERED"] == "1"
    assert bambu["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert bambu["timeoutSeconds"] == 600
    assert "variables" not in bambu, "Do not block automatic next-turn pickup with interactive variables prompt"


def test_hooks_json_root_location_matcher_and_dual_shell_execution(tmp_path: Path) -> None:
    assert HOOKS_JSON.is_file()
    assert not (PLUGIN_ROOT / "hooks" / "hooks.json").exists(), "Native plugins require hooks.json at plugin root"

    hooks_cfg = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    assert isinstance(hooks_cfg, dict) and len(hooks_cfg) == 1
    hook_group = next(iter(hooks_cfg.values()))
    assert hook_group.get("enabled") is True
    assert "PreToolUse" in hook_group
    pre_rules = hook_group["PreToolUse"]
    assert isinstance(pre_rules, list) and len(pre_rules) == 1

    rule = pre_rules[0]
    matcher = rule["matcher"]
    assert matcher == "(call_mcp_tool|.*bambu_(start_print|control_print|send_raw_command).*)"
    rx = re.compile(matcher)
    assert rx.search("call_mcp_tool")
    assert rx.search("bambu_start_print")
    assert rx.search("mcp_bambu_bambu_start_print")
    assert rx.search("mcp__bambu__bambu_control_print")
    assert rx.search("bambu_send_raw_command")
    assert not rx.search("bambu_get_printer_state")

    cmd_entry = rule["hooks"][0]
    assert cmd_entry["type"] == "command"
    assert cmd_entry["timeout"] == 10
    sh_cmd = cmd_entry["command"]
    assert "${PLUGIN_ROOT}" not in sh_cmd, "hooks.json must use relative ./scripts/... paths per Antigravity checklist"
    assert "./scripts/pre_print_safety_hook.py" in sh_cmd

    stdin_payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "c1",
                "name": "bambu_control_print",
                "args": {"action": "stop"},
            },
        }
    )

    # Mode 1: PLUGIN_ROOT set in env, cwd outside plugin root
    env_with_root = {
        **os.environ,
        "PLUGIN_ROOT": str(PLUGIN_ROOT),
        "PLUGIN_DATA": str(tmp_path / "pdata1"),
    }
    proc1 = subprocess.run(
        ["sh", "-c", sh_cmd],
        input=stdin_payload,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env_with_root,
        timeout=10,
        check=False,
    )
    assert proc1.returncode == 0
    out1 = json.loads(proc1.stdout)
    assert out1 == {
        "decision": "allow",
        "reason": "Non-heating / emergency control allowed immediately.",
    }

    # Mode 2: PLUGIN_ROOT unset in env, cwd == PLUGIN_ROOT (per Antigravity hooks.md)
    env_without_root = {k: v for k, v in os.environ.items() if k != "PLUGIN_ROOT"}
    env_without_root["PLUGIN_DATA"] = str(tmp_path / "pdata2")
    proc2 = subprocess.run(
        ["sh", "-c", sh_cmd],
        input=stdin_payload,
        capture_output=True,
        text=True,
        cwd=str(PLUGIN_ROOT),
        env=env_without_root,
        timeout=10,
        check=False,
    )
    assert proc2.returncode == 0
    out2 = json.loads(proc2.stdout)
    assert out2 == {
        "decision": "allow",
        "reason": "Non-heating / emergency control allowed immediately.",
    }


def test_logo_svg_is_valid_self_contained_vector_xml() -> None:
    assert LOGO_SVG.is_file()
    raw_svg = LOGO_SVG.read_text(encoding="utf-8")
    tree = ET.fromstring(raw_svg)
    assert tree.tag.endswith("svg")
    assert tree.attrib.get("viewBox") == "0 0 128 128"

    for elem in tree.iter():
        tag_local = elem.tag.split("}")[-1].lower()
        assert tag_local != "script", "SVG logo must not contain script tags"
        for attr_k, attr_v in elem.attrib.items():
            assert not attr_k.lower().startswith("on"), f"Forbidden event handler {attr_k}"
            if attr_k.endswith("href"):
                assert not attr_v.lower().startswith(("http://", "https://", "javascript:"))


def test_rules_agents_md_budget_and_safety_directives() -> None:
    assert RULES_MD.is_file()
    raw_bytes = RULES_MD.read_bytes()
    assert 2000 <= len(raw_bytes) < 24000, f"rules/AGENTS.md size {len(raw_bytes)} must stay under 24,000-byte cap"

    text = raw_bytes.decode("utf-8")
    required_phrases = [
        "<credential-card",
        'kind="raw_secret"',
        "[REDACTED]",
        "${PLUGIN_ROOT}",
        "${PLUGIN_DATA}",
        "Bambu Lab P2S",
        "bambu_ingest_and_verify_model",
        "bambu_auto_slice_and_audit",
        "slice_sha256",
        "bambu_render_ui_preview",
        "human_confirmed",
        "bambu_record_print_outcome",
        "gedruckt",
    ]
    for phrase in required_phrases:
        assert phrase in text, f"Expected mandatory rule directive {phrase!r} in rules/AGENTS.md"


def test_bundled_agents_and_glob_rule_follow_antigravity_spec() -> None:
    engineer_md = PLUGIN_ROOT / "agents" / "bambu-print-engineer.md"
    auditor_md = PLUGIN_ROOT / "agents" / "bambu-safety-auditor.md"
    glob_rule_md = PLUGIN_ROOT / "rules" / "bambu-3d-files.md"

    for agent_path, expected_name, expect_main in (
        (engineer_md, "bambu-print-engineer", "mainAgent: true"),
        (auditor_md, "bambu-safety-auditor", "mainAgent: false"),
    ):
        assert agent_path.is_file()
        txt = agent_path.read_text(encoding="utf-8")
        assert txt.startswith("---\n")
        assert f"name: {expected_name}" in txt
        assert expect_main in txt
        assert "subagent: true" in txt
        assert "commandExecutionPolicy: sandbox" in txt

    assert glob_rule_md.is_file()
    rule_txt = glob_rule_md.read_text(encoding="utf-8")
    assert "trigger: glob" in rule_txt
    assert 'globs: "**/*.scad, **/*.step, **/*.stp, **/*.stl, **/*.3mf, **/*.obj, **/*.blend, **/*.FCStd"' in rule_txt


def test_validate_plugin_strict_passes_and_rejects_schema_violations(tmp_path: Path) -> None:
    validator = PLUGIN_ROOT / "scripts" / "validate_plugin.py"
    assert validator.is_file() and os.access(validator, os.X_OK)

    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    ok_proc = subprocess.run(
        ["python3", "-B", str(validator), "--strict", "--json", str(PLUGIN_ROOT)],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr
    report = json.loads(ok_proc.stdout)
    assert report["strict_valid"] is True
    assert report["counts"] == {"error": 0, "warning": 0, "note": 0}

    # Mutated plugin copy with forbidden unknown root key and YAML-array globs fails --strict
    bad_plugin = tmp_path / "bad_plugin"
    bad_plugin.mkdir()
    bad_manifest = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))
    bad_manifest["category"] = "hardware"
    (bad_plugin / "plugin.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
    (bad_plugin / "README.md").write_text("# Bad\n", encoding="utf-8")
    (bad_plugin / "rules").mkdir()
    (bad_plugin / "rules" / "bad-glob.md").write_text(
        "---\ntrigger: glob\nglobs:\n  - \"**/*.stl\"\n---\nBody\n",
        encoding="utf-8",
    )

    bad_proc = subprocess.run(
        ["python3", "-B", str(validator), "--strict", "--json", str(bad_plugin)],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert bad_proc.returncode == 1
    bad_report = json.loads(bad_proc.stdout)
    assert bad_report["valid"] is False
    msgs = " ".join(f["message"] for f in bad_report["findings"])
    assert "additionalProperties: false" in msgs
    assert "comma-separated string" in msgs
