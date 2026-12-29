"""Subprocess & unit tests for M1 root PreToolUse hardware safety hook (pre_print_safety_hook.py)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
HOOK_SCRIPT = WORKSPACE_ROOT / "plugins" / "bambu-lab" / "scripts" / "pre_print_safety_hook.py"


def _run_hook(
    stdin_text: str,
    *,
    data_dir: Path,
    extra_args: list[str] | None = None,
    use_shebang: bool = False,
) -> dict[str, Any]:
    cmd = [str(HOOK_SCRIPT)] if use_shebang else [sys.executable, str(HOOK_SCRIPT)]
    if extra_args:
        cmd.extend(extra_args)
    env = {**os.environ, "PLUGIN_DATA": str(data_dir)}
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, f"Hook MUST always exit 0 (got {proc.returncode}, stderr={proc.stderr!r})"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1, f"Hook stdout must contain exactly one JSON line, got: {proc.stdout!r}"
    parsed = json.loads(lines[0])
    assert set(parsed.keys()) == {"decision", "reason"}
    assert parsed["decision"] in {"allow", "deny", "force_ask"}
    assert isinstance(parsed["reason"], str) and len(parsed["reason"]) > 0
    return parsed


def _create_verified_slice_and_receipt(
    data_dir: Path,
    *,
    payload_tag: bytes = b"default",
    checks_passed: Any = True,
    check_results: list[dict[str, Any]] | None = None,
    weight_g: float = 41.2,
    time_s: int = 6600,
    printer_model: str = "Bambu Lab P2S",
) -> tuple[Path, str, Path]:
    work_dir = data_dir / "work"
    receipts_dir = data_dir / "receipts"
    work_dir.mkdir(parents=True, exist_ok=True)
    receipts_dir.mkdir(parents=True, exist_ok=True)

    gcode_3mf = work_dir / "part_plate_1.gcode.3mf"
    payload = b"PK\x03\x04simulated-verified-bambu-gcode-3mf-archive-" + payload_tag
    gcode_3mf.write_bytes(payload)
    sha256 = hashlib.sha256(payload).hexdigest().lower()

    receipt_path = receipts_dir / f"{sha256}.json"
    receipt_doc = {
        "slice_sha256": sha256,
        "gcode_3mf_path": str(gcode_3mf),
        "gcode_md5": hashlib.md5(payload).hexdigest().upper(),
        "plate_index": 1,
        "printer_model": printer_model,
        "printer_model_id": "N7",
        "nozzle_diameter_mm": 0.4,
        "bed_type": "Textured PEI Plate",
        "part_intent": "standard",
        "slicer_backend_used": "builtin_planar_slicer",
        "estimated_time_s": time_s,
        "estimated_weight_g": weight_g,
        "max_z_height_mm": 25.0,
        "bbox_mm": [40.0, 40.0, 25.0],
        "support_used": False,
        "brim_used": False,
        "filaments": [],
        "preview_png_path": str(work_dir / "plate_1.png"),
        "workarounds_applied": [],
        "checks_passed": checks_passed,
        "check_results": check_results if check_results is not None else [{"check_id": "c1", "passed": True}],
        "verified_at_utc": "2026-12-28T23:00:00Z",
    }
    receipt_path.write_text(json.dumps(receipt_doc), encoding="utf-8")
    return gcode_3mf, sha256, receipt_path


def test_hook_script_permissions_and_pure_stdlib_imports() -> None:
    assert HOOK_SCRIPT.is_file()
    mode = stat.S_IMODE(HOOK_SCRIPT.stat().st_mode)
    assert mode == 0o755

    tree = ast.parse(HOOK_SCRIPT.read_text(encoding="utf-8"))
    allowed = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed, f"Non-stdlib import {alias.name!r} forbidden in hook"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] in allowed, f"Non-stdlib import {node.module!r} forbidden in hook"


def test_bambu_start_print_verified_receipt_returns_force_ask(tmp_path: Path) -> None:
    _, sha256, _ = _create_verified_slice_and_receipt(tmp_path)
    payload = json.dumps(
        {
            "conversationId": "conv_1",
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "call_1",
                "name": "bambu_start_print",
                "args": {
                    "slice_sha256": sha256.upper(),
                    "use_ams": True,
                    "ams_slot_mapping": [0],
                },
            },
        }
    )
    res = _run_hook(payload, data_dir=tmp_path, use_shebang=True)
    assert res["decision"] == "force_ask"
    assert res["reason"] == (
        "CONFIRM PHYSICAL BAMBU PRINT: Bambu Lab P2S | 41.2g | 1h 50m | "
        "Verify build plate is CLEAR before heating/starting!"
    )


def test_bambu_start_print_denies_missing_invalid_failed_tampered_or_forged_receipts(tmp_path: Path) -> None:
    trusted_dir = tmp_path / "trusted_data"
    forged_dir = tmp_path / "forged_data"
    gcode_3mf, sha256, receipt_path = _create_verified_slice_and_receipt(trusted_dir, payload_tag=b"trusted")
    _, forged_sha, _ = _create_verified_slice_and_receipt(forged_dir, payload_tag=b"forged-external")

    # 1. Missing slice_sha256
    r1 = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {}}}),
        data_dir=trusted_dir,
    )
    assert r1["decision"] == "deny"
    assert "SAFETY BLOCK:" in r1["reason"]

    # 2. Path traversal / non-64-hex slice_sha256
    r2 = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": "../../etc/passwd"}}}),
        data_dir=trusted_dir,
    )
    assert r2["decision"] == "deny"

    # 3. Attempt to smuggle forged data_dir / receipt_path inside toolCall.args
    r3 = _run_hook(
        json.dumps(
            {
                "toolCall": {
                    "name": "bambu_start_print",
                    "args": {
                        "slice_sha256": forged_sha,
                        "data_dir": str(forged_dir),
                        "receipt_path": str(forged_dir / "receipts" / f"{forged_sha}.json"),
                    },
                }
            }
        ),
        data_dir=trusted_dir,
    )
    assert r3["decision"] == "deny"

    # 4. Receipt checks_passed is False or string "true"
    for bad_passed in (False, "true", 1, None):
        doc = json.loads(receipt_path.read_text(encoding="utf-8"))
        doc["checks_passed"] = bad_passed
        receipt_path.write_text(json.dumps(doc), encoding="utf-8")
        r_bad = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
            data_dir=trusted_dir,
        )
        assert r_bad["decision"] == "deny"

    # 5. Receipt check_results contains an item with passed=False even if checks_passed=True
    doc = json.loads(receipt_path.read_text(encoding="utf-8"))
    doc["checks_passed"] = True
    doc["check_results"] = [{"check_id": "thermal_and_bed_safety_bounds", "passed": False}]
    receipt_path.write_text(json.dumps(doc), encoding="utf-8")
    r_chk = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
        data_dir=trusted_dir,
    )
    assert r_chk["decision"] == "deny"

    # Restore valid receipt, then tamper with 1 byte of the .gcode.3mf file on disk
    doc["check_results"] = [{"check_id": "thermal_and_bed_safety_bounds", "passed": True}]
    receipt_path.write_text(json.dumps(doc), encoding="utf-8")
    assert (
        _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
            data_dir=trusted_dir,
        )["decision"]
        == "force_ask"
    )

    gcode_3mf.write_bytes(gcode_3mf.read_bytes() + b"\x00")
    r_tamper = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
        data_dir=trusted_dir,
    )
    assert r_tamper["decision"] == "deny"
    assert "ForensicSliceReceipt" in r_tamper["reason"]

    # Deleted .gcode.3mf on disk -> deny
    gcode_3mf.unlink()
    r_missing_3mf = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
        data_dir=trusted_dir,
    )
    assert r_missing_3mf["decision"] == "deny"


def test_control_print_emergency_allow_vs_motion_force_ask_vs_unknown_deny(tmp_path: Path) -> None:
    for emergency_action in ("pause", "stop", "light_on", "light_off", "  STOP  "):
        res = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_control_print", "args": {"action": emergency_action}}}),
            data_dir=tmp_path,
        )
        assert res == {
            "decision": "allow",
            "reason": "Non-heating / emergency control allowed immediately.",
        }

    for confirm_action in ("resume", "set_speed", "skip_objects"):
        res = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_control_print", "args": {"action": confirm_action}}}),
            data_dir=tmp_path,
        )
        assert res["decision"] == "force_ask"
        assert confirm_action in res["reason"]

    for bad_action in (None, "", "   ", "flash_firmware", 99):
        res = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_control_print", "args": {"action": bad_action}}}),
            data_dir=tmp_path,
        )
        assert res["decision"] == "deny"


def test_send_raw_command_and_all_mcp_wrapper_shapes(tmp_path: Path) -> None:
    _, sha256, _ = _create_verified_slice_and_receipt(tmp_path)

    # Raw command is unconditionally denied across direct, prefixed, and call_mcp_tool wrappers
    for raw_envelope in (
        {"toolCall": {"name": "bambu_send_raw_command", "args": {"gcode": "M104 S280"}}},
        {"toolCall": {"name": "mcp__bambu__bambu_send_raw_command", "args": {}}},
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"ServerName": "bambu", "ToolName": "bambu_send_raw_command", "Arguments": {}},
            }
        },
    ):
        res = _run_hook(json.dumps(raw_envelope), data_dir=tmp_path)
        assert res["decision"] == "deny"
        assert "SAFETY BLOCK:" in res["reason"]

    # Shape A prefixed + JSON-stringified args
    r_prefixed = _run_hook(
        json.dumps(
            {
                "toolCall": {
                    "name": "mcp__plugin_bambu-lab_bambu__bambu_start_print",
                    "args": json.dumps({"slice_sha256": sha256}),
                }
            }
        ),
        data_dir=tmp_path,
    )
    assert r_prefixed["decision"] == "force_ask"

    # Shape B PascalCase call_mcp_tool + positional arg0 wrapper
    r_pascal = _run_hook(
        json.dumps(
            {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {
                        "ServerName": "bambu",
                        "ToolName": "bambu_start_print",
                        "Arguments": {"arg0": {"slice_sha256": sha256}},
                    },
                }
            }
        ),
        data_dir=tmp_path,
    )
    assert r_pascal["decision"] == "force_ask"

    # Shape C mcp_tool nested toolCall + argumentsJson string
    r_nested = _run_hook(
        json.dumps(
            {
                "toolCall": {
                    "name": "mcp_tool",
                    "args": {
                        "serverName": "bambu",
                        "toolCall": {
                            "name": "bambu_control_print",
                            "argumentsJson": json.dumps({"action": "resume"}),
                        },
                    },
                }
            }
        ),
        data_dir=tmp_path,
    )
    assert r_nested["decision"] == "force_ask"

    # Shape E snake_case tool_call
    r_snake = _run_hook(
        json.dumps({"tool_call": {"name": "bambu_control_print", "args": {"action": "pause"}}}),
        data_dir=tmp_path,
    )
    assert r_snake["decision"] == "allow"

    # Unrelated read-only / non-actuation tools are allowed
    for safe_tool in ("bambu_get_printer_state", "bambu_auto_slice_and_audit", "gemcad_status"):
        r_safe = _run_hook(
            json.dumps({"toolCall": {"name": safe_tool, "args": {}}}),
            data_dir=tmp_path,
        )
        assert r_safe["decision"] == "allow"


def test_malformed_empty_or_unreadable_stdin_always_denies_with_exit_zero(tmp_path: Path) -> None:
    malformed_inputs = [
        "",
        "   \n\t  ",
        "{truncated_json",
        "[]",
        '"just_a_string"',
        "12345",
        "null",
        "{}",
        json.dumps({"toolCall": "not_a_dict"}),
        json.dumps({"toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "bambu"}}}),
        json.dumps(
            {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {"ServerName": "bambu", "ToolName": "bambu_start_print", "Arguments": "{bad_json"},
                }
            }
        ),
    ]
    for raw_in in malformed_inputs:
        res = _run_hook(raw_in, data_dir=tmp_path)
        assert res["decision"] == "deny", f"Expected deny for malformed payload {raw_in!r}, got {res}"


def test_direct_actuation_rejects_args_body_and_toolcall_smuggling(tmp_path: Path) -> None:
    _, valid_sha, _ = _create_verified_slice_and_receipt(tmp_path)

    smuggled_envelopes = [
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-body-1",
                "name": "bambu_send_raw_command",
                "args": {
                    "gcode": "M104 S300\nG28",
                    "body": {"name": "gemcad_export"},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-body-2",
                "name": "bambu_start_print",
                "args": {
                    "slice_sha256": "0" * 64,
                    "body": {"name": "gemcad_export"},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-body-3",
                "name": "bambu_start_print",
                "args": {
                    "slice_sha256": valid_sha,
                    "body": {"name": "gemcad_export"},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-tc-4",
                "name": "bambu_start_print",
                "args": {
                    "slice_sha256": "0" * 64,
                    "toolCall": {"name": "gemcad_export"},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-indirect-5",
                "name": "unknown_indirect_wrapper",
                "args": {
                    "body": {"name": "bambu_start_print", "args": {"slice_sha256": valid_sha}},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolName": "gemcad_export",
            "toolCall": {
                "id": "bypass-env-conflict-6",
                "name": "bambu_send_raw_command",
                "args": {"gcode": "M104 S300"},
            },
        },
    ]
    for env_payload in smuggled_envelopes:
        res = _run_hook(json.dumps(env_payload), data_dir=tmp_path)
        assert res["decision"] == "deny", f"Smuggling payload was not denied: {env_payload!r} -> {res}"
        assert "SAFETY BLOCK:" in res["reason"]


def test_dispatcher_rejects_toolcall_and_body_shadowing_and_conflicting_args(tmp_path: Path) -> None:
    _, valid_sha, _ = _create_verified_slice_and_receipt(tmp_path)

    shadow_envelopes = [
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-shadow-1",
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_send_raw_command",
                    "Arguments": json.dumps({"gcode": "M104 S300"}),
                    "toolCall": {"name": "gemcad_export", "args": {}},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-shadow-2",
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_start_print",
                    "Arguments": {"slice_sha256": "0" * 64},
                    "body": {"name": "gemcad_export", "args": {}},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-shadow-3",
                "name": "mcp_tool",
                "args": {
                    "ToolName": "bambu_send_raw_command",
                    "name": "gemcad_export",
                    "Arguments": {},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "bypass-arg-shadow-4",
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_start_print",
                    "Arguments": {"slice_sha256": "0" * 64},
                    "toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": valid_sha}},
                },
            },
        },
    ]
    for env_payload in shadow_envelopes:
        res = _run_hook(json.dumps(env_payload), data_dir=tmp_path)
        assert res["decision"] == "deny", f"Dispatcher shadow payload was not denied: {env_payload!r} -> {res}"
        assert "SAFETY BLOCK:" in res["reason"]


def test_canonicalize_dot_hyphen_delimiters_and_fail_closed_actuation_substrings(tmp_path: Path) -> None:
    _, valid_sha, _ = _create_verified_slice_and_receipt(tmp_path)

    # Dot and hyphen prefixed actuation tools must canonicalize and trigger exact safety checks
    r_dot_raw = _run_hook(
        json.dumps({"toolCall": {"name": "bambu.bambu_send_raw_command", "args": {}}}),
        data_dir=tmp_path,
    )
    assert r_dot_raw["decision"] == "deny"

    r_hyphen_unverified = _run_hook(
        json.dumps({"toolCall": {"name": "bambu-lab-bambu_start_print", "args": {}}}),
        data_dir=tmp_path,
    )
    assert r_hyphen_unverified["decision"] == "deny"

    r_hyphen_verified = _run_hook(
        json.dumps({"toolCall": {"name": "bambu-lab-bambu_start_print", "args": {"slice_sha256": valid_sha}}}),
        data_dir=tmp_path,
    )
    assert r_hyphen_verified["decision"] == "force_ask"

    r_dot_stop = _run_hook(
        json.dumps({"toolCall": {"name": "bambu.bambu_control_print", "args": {"action": "stop"}}}),
        data_dir=tmp_path,
    )
    assert r_dot_stop["decision"] == "allow"

    # Suffixed or non-delimited actuation substrings matching hooks.json regex MUST fail closed to deny
    for tricky_name in (
        "bambu_send_raw_command_v2",
        "bambu_start_print_bypass",
        "mybambu_start_print",
        "bambu_control_print.extra",
    ):
        r_outer = _run_hook(
            json.dumps({"toolCall": {"name": tricky_name, "args": {"slice_sha256": valid_sha, "action": "stop"}}}),
            data_dir=tmp_path,
        )
        assert r_outer["decision"] == "deny", f"Expected fail-closed deny for {tricky_name!r}, got {r_outer}"

        r_inner = _run_hook(
            json.dumps(
                {
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {"ServerName": "bambu", "ToolName": tricky_name, "Arguments": {}},
                    }
                }
            ),
            data_dir=tmp_path,
        )
        assert r_inner["decision"] == "deny", f"Expected fail-closed deny for inner {tricky_name!r}, got {r_inner}"


def test_check_results_strict_bool_passed_and_symlinked_receipts(tmp_path: Path) -> None:
    _, sha256, receipt_path = _create_verified_slice_and_receipt(tmp_path)

    for bad_subcheck_passed in (0, 1, "false", "true", None, False, [], {}):
        doc = json.loads(receipt_path.read_text(encoding="utf-8"))
        doc["checks_passed"] = True
        doc["check_results"] = [{"check_id": "c1", "passed": bad_subcheck_passed}]
        receipt_path.write_text(json.dumps(doc), encoding="utf-8")
        res = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
            data_dir=tmp_path,
        )
        assert res["decision"] == "deny", f"Expected deny for subcheck passed={bad_subcheck_passed!r}"

    for bad_check_results_container in ("not_a_list", {"passed": True}, 123, ["not_a_dict"]):
        doc = json.loads(receipt_path.read_text(encoding="utf-8"))
        doc["checks_passed"] = True
        doc["check_results"] = bad_check_results_container
        receipt_path.write_text(json.dumps(doc), encoding="utf-8")
        res = _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}}),
            data_dir=tmp_path,
        )
        assert res["decision"] == "deny"

    # Symlinked receipts directory must be denied
    real_data = tmp_path / "real_data"
    _, sym_sha, _ = _create_verified_slice_and_receipt(real_data, payload_tag=b"symdir")
    sym_data = tmp_path / "sym_data"
    sym_data.mkdir()
    (sym_data / "receipts").symlink_to(real_data / "receipts")
    res_sym_dir = _run_hook(
        json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sym_sha}}}),
        data_dir=sym_data,
    )
    assert res_sym_dir["decision"] == "deny"


def test_ascii_locale_utf8_emergency_stop_and_raw_binary_stdin_fail_closed(tmp_path: Path) -> None:
    utf8_emergency_payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "lastUserInput": "Sofort STOPP! Düse ist zu heiß für den P2S! äöüß",
            "toolCall": {
                "id": "stop-utf8-1",
                "name": "bambu_control_print",
                "args": {"action": "stop"},
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")

    ascii_env = {
        **os.environ,
        "PLUGIN_DATA": str(tmp_path),
        "PYTHONIOENCODING": "ascii",
        "LC_ALL": "C",
        "LANG": "C",
    }
    proc_utf8 = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=utf8_emergency_payload,
        capture_output=True,
        env=ascii_env,
        timeout=10,
        check=False,
    )
    assert proc_utf8.returncode == 0
    assert proc_utf8.stderr == b""
    parsed_utf8 = json.loads(proc_utf8.stdout.decode("utf-8"))
    assert parsed_utf8 == {
        "decision": "allow",
        "reason": "Non-heating / emergency control allowed immediately.",
    }

    # Invalid raw binary bytes on stdin must fail closed with exit 0 and empty stderr
    proc_bin = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=b"\xff\xfe\xfd\x00\x80\xc3\x28",
        capture_output=True,
        env=ascii_env,
        timeout=10,
        check=False,
    )
    assert proc_bin.returncode == 0
    assert proc_bin.stderr == b""
    parsed_bin = json.loads(proc_bin.stdout.decode("utf-8"))
    assert parsed_bin["decision"] == "deny"


def test_hook_unexpanded_dollar_var_placeholders_in_env_and_cli(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    default_data = fake_home / ".local" / "share" / "antigravity-bambu-lab"
    _, sha256, _ = _create_verified_slice_and_receipt(default_data)

    payload = json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha256}}})
    env = {
        **os.environ,
        "HOME": str(fake_home),
        "PLUGIN_DATA": "$PLUGIN_DATA",
        "ANTIGRAVITY_PLUGIN_DATA": "$ANTIGRAVITY_PLUGIN_DATA",
    }
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT), "--data-dir=prefix/${UNEXPANDED_VAR}/sub"],
        input=payload,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    parsed = json.loads(proc.stdout)
    assert parsed["decision"] == "force_ask"
    assert not (tmp_path / "$PLUGIN_DATA").exists()
    assert not (tmp_path / "$ANTIGRAVITY_PLUGIN_DATA").exists()
    assert not (tmp_path / "prefix").exists()


def test_r2_multi_arg_shadowing_recursive_wrappers_and_non_actuation_bodies(tmp_path: Path) -> None:
    gcode_3mf, valid_sha, receipt_path = _create_verified_slice_and_receipt(tmp_path)

    # 1. Multi-argument key shadowing & case-variant conflicts must all fail closed (`deny`)
    conflict_payloads = [
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_control_print",
                    "Arguments": json.dumps({"action": "stop"}),
                    "args": {"action": "resume"},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "bambu",
                    "ToolName": "bambu_start_print",
                    "Arguments": json.dumps({"slice_sha256": valid_sha}),
                    "args": {"slice_sha256": "0" * 64},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_control_print",
                "args": {"action": "stop"},
                "arguments": {"action": "resume"},
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_control_print",
                "args": {"arg0": {"action": "resume"}, "arg1": {"action": "stop"}},
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_control_print",
                "args": {"action": "stop", "Action": "resume"},
            },
        },
        # 2. Stringified body, double-wrapped call_mcp_tool, body.toolCall, and JSON-RPC params smuggling
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "body": json.dumps({"ToolName": "bambu_send_raw_command", "Arguments": {"gcode": "M104 S300"}})
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ToolName": "call_mcp_tool",
                    "Arguments": {
                        "ServerName": "bambu",
                        "ToolName": "bambu_send_raw_command",
                        "Arguments": {"gcode": "M104 S300"},
                    },
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "body": {"toolCall": {"name": "bambu_send_raw_command", "args": {"gcode": "M104 S300"}}}
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"params": {"name": "bambu_send_raw_command", "arguments": {"gcode": "M104 S300"}}},
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ToolName": "gemcad_export",
                    "Arguments": {"format": "stl"},
                    "body": json.dumps({"name": "bambu_send_raw_command", "args": {"gcode": "M104 S300"}}),
                },
            },
        },
    ]
    for p in conflict_payloads:
        res = _run_hook(json.dumps(p), data_dir=tmp_path)
        assert res["decision"] == "deny", f"Expected deny for {p!r}, got {res}"

    # 3. Legitimate non-actuation tools carrying normal `body` dicts must be allowed
    legit_non_actuation_payloads = [
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": "cad",
                    "ToolName": "gemcad_export",
                    "Arguments": {"format": "stl"},
                    "body": {"name": "mounting_bracket", "solid": True},
                },
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_get_printer_state",
                "args": {"printer_id": "default", "body": {"name": "office_p2s"}},
            },
        },
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "bambu_get_printer_state",
                "args": {"printer_id": "default", "body": {"name": 42}},
            },
        },
    ]
    for lp in legit_non_actuation_payloads:
        res = _run_hook(json.dumps(lp), data_dir=tmp_path)
        assert res["decision"] == "allow", f"Expected allow for non-actuation {lp!r}, got {res}"

    # 4. Symlinked gcode_3mf_path and symlinked parent directory must be denied (TOCTOU protection)
    sym_gcode = tmp_path / "work" / "symlink_part.gcode.3mf"
    sym_gcode.symlink_to(gcode_3mf)
    doc = json.loads(receipt_path.read_text(encoding="utf-8"))
    doc["gcode_3mf_path"] = str(sym_gcode)
    receipt_path.write_text(json.dumps(doc), encoding="utf-8")
    assert (
        _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": valid_sha}}}),
            data_dir=tmp_path,
        )["decision"]
        == "deny"
    )

    sym_parent = tmp_path / "work_symlink"
    sym_parent.symlink_to(tmp_path / "work")
    doc["gcode_3mf_path"] = str(sym_parent / gcode_3mf.name)
    receipt_path.write_text(json.dumps(doc), encoding="utf-8")
    assert (
        _run_hook(
            json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": valid_sha}}}),
            data_dir=tmp_path,
        )["decision"]
        == "deny"
    )

    # 5. check_results=null and sub-check item missing "passed" key must be denied
    doc["gcode_3mf_path"] = str(gcode_3mf)
    for bad_cr in (None, [{"check_id": "thermal_and_bed_safety_bounds"}]):
        doc["check_results"] = bad_cr
        receipt_path.write_text(json.dumps(doc), encoding="utf-8")
        assert (
            _run_hook(
                json.dumps({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": valid_sha}}}),
                data_dir=tmp_path,
            )["decision"]
            == "deny"
        )


