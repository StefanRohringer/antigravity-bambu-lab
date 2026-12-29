#!/usr/bin/env python3
"""Antigravity PreToolUse hardware safety gate hook for Bambu Lab physical actuation tools.

IMPORTANT INVARIANTS:
1. Pure Python 3 standard library ONLY (executes under host python3 prior to venv activation).
2. ALWAYS exits with return code 0 and prints a single strict protojson line on stdout:
   `{"decision": "allow" | "deny" | "force_ask", "reason": "..."}`
   (Antigravity user/workspace hooks fail OPEN on non-zero exit codes or invalid JSON).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARG_INDEX_RE = re.compile(r"^arg[0-9]+$")
_BAMBU_TOOL_RE = re.compile(r"(?:^|.*[^a-z0-9])(bambu_[a-z0-9_]+)$")
_ACTUATION_SUBSTR_RE = re.compile(r"bambu_(?:start_print|control_print|send_raw_command)")
_UNEXPANDED_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")

_DISPATCHER_NAMES: frozenset[str] = frozenset({"call_mcp_tool", "mcp_tool"})
_ACTUATION_TOOLS: frozenset[str] = frozenset(
    {"bambu_start_print", "bambu_control_print", "bambu_send_raw_command"}
)
_IMMEDIATE_ALLOW_CONTROLS: frozenset[str] = frozenset({"pause", "stop", "light_on", "light_off"})
_FORCE_ASK_CONTROLS: frozenset[str] = frozenset({"resume", "set_speed", "skip_objects"})

_TOOL_NAME_KEYS: tuple[str, ...] = (
    "ToolName",
    "toolName",
    "tool_name",
    "mcpToolName",
    "mcp_tool_name",
    "name",
)
_OUTER_ARG_KEYS: tuple[str, ...] = (
    "args",
    "arguments",
    "argumentsJson",
    "arguments_json",
    "input",
    "tool_input",
    "params",
)
_INNER_ARG_KEYS: tuple[str, ...] = (
    "Arguments",
    "arguments",
    "args",
    "toolArgs",
    "tool_args",
    "argumentsJson",
    "arguments_json",
    "input",
    "params",
)
_WRAPPER_SCAN_KEYS: frozenset[str] = frozenset(
    {
        "toolcall",
        "tool_call",
        "body",
        "params",
        "input",
        "tool_input",
        "request",
        "arguments",
        "args",
        "toolargs",
        "tool_args",
        "argumentsjson",
        "arguments_json",
    }
)
_MAX_WRAPPER_DEPTH = 8

_DENY_RECEIPT_REASON = (
    "SAFETY BLOCK: Missing, unverified, or modified .gcode.3mf ForensicSliceReceipt (slice_sha256)."
)
_ALLOW_EMERGENCY_REASON = "Non-heating / emergency control allowed immediately."


def _emit_and_exit(decision: str, reason: str) -> None:
    """Write strict protojson PreToolUseHookResult to stdout and exit 0."""
    payload = {"decision": decision, "reason": reason}
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    sys.exit(0)


def _clean_path_value(val: str | None) -> str | None:
    if val is None:
        return None
    s = val.strip()
    if not s or "${" in s or _UNEXPANDED_VAR_RE.search(s):
        return None
    return s


def _parse_cli_data_dir(argv: list[str]) -> str | None:
    """Extract optional `--data-dir <path>` or `--data-dir=<path>` without using SystemExit-raising argparse."""
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--data-dir" and idx + 1 < len(argv):
            return _clean_path_value(argv[idx + 1])
        if arg.startswith("--data-dir="):
            return _clean_path_value(arg.split("=", 1)[1])
        idx += 1
    return None


def _resolve_trusted_data_dirs(argv: list[str]) -> list[Path]:
    """Resolve trusted PLUGIN_DATA directories solely from CLI flag or host environment (NEVER stdin args)."""
    chosen = (
        _parse_cli_data_dir(argv)
        or _clean_path_value(os.environ.get("PLUGIN_DATA"))
        or _clean_path_value(os.environ.get("ANTIGRAVITY_PLUGIN_DATA"))
    )
    if chosen:
        return [Path(chosen).expanduser()]
    home = Path.home()
    agy_parent = home / ".gemini" / "antigravity" / "plugin_data"
    agy_dir = agy_parent / "bambu-lab"
    xdg_dir = home / ".local" / "share" / "antigravity-bambu-lab"
    if agy_dir.is_dir() or agy_parent.is_dir():
        return [agy_dir, xdg_dir]
    return [xdg_dir, agy_dir]


def _resolve_trusted_data_dir(argv: list[str]) -> Path:
    return _resolve_trusted_data_dirs(argv)[0]


def _ci_lookup(mapping: dict[str, Any], candidate_keys: tuple[str, ...]) -> tuple[bool, Any]:
    """Case-insensitive lookup across candidate dictionary keys."""
    for key in candidate_keys:
        if key in mapping:
            return True, mapping[key]
    lower_map = {str(k).lower(): v for k, v in mapping.items()}
    for key in candidate_keys:
        kl = key.lower()
        if kl in lower_map:
            return True, lower_map[kl]
    return False, None


def _collect_tool_name_candidates(
    mapping: dict[str, Any],
    candidate_keys: tuple[str, ...],
) -> tuple[bool, list[str]]:
    """Collect all non-empty string tool names across matching keys; return `(False, [])` on non-string values."""
    target_lower = {k.lower() for k in candidate_keys}
    found: list[str] = []
    for k, v in mapping.items():
        if str(k).lower() in target_lower:
            if v is None:
                continue
            if not isinstance(v, str):
                return False, []
            stripped = v.strip()
            if stripped:
                found.append(stripped)
    return True, found


def _decode_args_dict(raw_args: Any) -> tuple[bool, dict[str, Any]]:
    """Decode dict or JSON-stringified dict arguments, unwrapping positional `arg0`..`argN` without silent overwrites."""
    if raw_args is None:
        return True, {}
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return True, {}
        try:
            parsed = json.loads(stripped)
        except Exception:
            return False, {}
        if not isinstance(parsed, dict):
            return False, {}
        raw_args = parsed
    elif not isinstance(raw_args, dict):
        return False, {}

    args_dict = dict(raw_args)
    if args_dict and all(_ARG_INDEX_RE.fullmatch(str(k)) and isinstance(v, dict) for k, v in args_dict.items()):
        if len(args_dict) == 1:
            only_val = next(iter(args_dict.values()))
            args_dict = dict(only_val)
        else:
            merged: dict[str, Any] = {}
            seen_ci: dict[str, Any] = {}
            for k in sorted(args_dict.keys()):
                for sub_k, sub_v in args_dict[k].items():
                    kl = str(sub_k).lower()
                    if kl in seen_ci and seen_ci[kl] != sub_v:
                        return False, {}
                    seen_ci[kl] = sub_v
                    merged[sub_k] = sub_v
            args_dict = merged
    return True, args_dict


def _collect_decoded_arg_dicts(
    mapping: dict[str, Any],
    candidate_keys: tuple[str, ...],
) -> tuple[bool, bool, dict[str, Any]]:
    """Inspect ALL matching argument keys in `mapping`.

    Returns `(args_ok, has_conflict, resolved_dict)`:
    - `args_ok=False` if any present argument carrier fails decoding or conflicts with another carrier.
    - `has_conflict=True` when two or more non-empty carriers decode to differing argument dicts.
    """
    target_lower = {k.lower() for k in candidate_keys}
    decoded_dicts: list[dict[str, Any]] = []
    for k, v in mapping.items():
        if str(k).lower() in target_lower and v is not None:
            ok, dec = _decode_args_dict(v)
            if not ok:
                return False, False, {}
            decoded_dicts.append(dec)
    if not decoded_dicts:
        return True, False, {}
    non_empty = [d for d in decoded_dicts if d]
    if not non_empty:
        return True, False, {}
    first = non_empty[0]
    if len(non_empty) > 1 and any(d != first for d in non_empty[1:]):
        return False, True, {}
    return True, False, first


def _canonicalize_tool_name(raw_name: str) -> str:
    """Extract canonical lowercase `bambu_*` tool identifier from prefixed or namespaced MCP names."""
    name = raw_name.strip()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    if ":" in name:
        name = name.rsplit(":", 1)[-1]
    if "__" in name:
        name = name.rsplit("__", 1)[-1]
    lower = name.lower()
    match = _BAMBU_TOOL_RE.fullmatch(lower)
    if match:
        return match.group(1)
    return lower


def _has_unrecognized_actuation_substring(raw_name: str, canonical_name: str) -> bool:
    """Fail closed if any tool name matches actuation substring but does not resolve to an exact actuation tool."""
    if _ACTUATION_SUBSTR_RE.search(raw_name.strip().lower()):
        return canonical_name not in _ACTUATION_TOOLS
    return False


def _scan_nested_wrappers(
    container: dict[str, Any],
    *,
    depth: int,
    carriers: list[tuple[str, str, bool, bool, dict[str, Any]]],
    flags: dict[str, bool],
) -> None:
    """Recursively scan nested dicts and JSON-stringified dicts under wrapper keys for tool invocations."""
    if depth > _MAX_WRAPPER_DEPTH:
        flags["depth_exceeded"] = True
        return

    for k, v in container.items():
        if v is None:
            continue
        kl = str(k).lower()
        is_wrapper_key = kl in _WRAPPER_SCAN_KEYS or bool(_ARG_INDEX_RE.fullmatch(kl))
        if not is_wrapper_key:
            if isinstance(v, str) and _ACTUATION_SUBSTR_RE.search(v.lower()):
                # Check if an arbitrary string field contains a smuggled JSON object with actuation
                s_strip = v.strip()
                if s_strip.startswith("{") and s_strip.endswith("}"):
                    flags["raw_actuation_substr"] = True
            continue

        sub_dict: dict[str, Any] | None = None
        if isinstance(v, dict):
            sub_dict = v
        elif isinstance(v, str):
            s_strip = v.strip()
            if s_strip:
                try:
                    parsed = json.loads(s_strip)
                except Exception:
                    if kl in {"toolcall", "tool_call"} or _ACTUATION_SUBSTR_RE.search(s_strip.lower()):
                        flags["malformed_wrapper"] = True
                    continue
                if isinstance(parsed, dict):
                    sub_dict = parsed
                elif kl in {"toolcall", "tool_call"} or _ACTUATION_SUBSTR_RE.search(s_strip.lower()):
                    flags["malformed_wrapper"] = True
        else:
            if kl in {"toolcall", "tool_call"}:
                flags["malformed_wrapper"] = True
            continue

        if sub_dict is None:
            continue

        names_ok, sub_names = _collect_tool_name_candidates(sub_dict, _TOOL_NAME_KEYS)
        if not names_ok:
            flags["malformed_name"] = True
        elif sub_names:
            sub_args_ok, sub_conflict, sub_args = _collect_decoded_arg_dicts(sub_dict, _INNER_ARG_KEYS)
            for rn in sub_names:
                carriers.append((rn, _canonicalize_tool_name(rn), sub_args_ok, sub_conflict, sub_args))

        _scan_nested_wrappers(
            sub_dict,
            depth=depth + 1,
            carriers=carriers,
            flags=flags,
        )


def _extract_tool_invocation(
    envelope: dict[str, Any],
) -> tuple[str | None, dict[str, Any], bool, str, str | None]:
    """Normalize PreToolUse envelope shapes into `(canonical_tool_name, args_dict, args_valid, server_hint, deny_reason)`."""
    tc_dicts: list[dict[str, Any]] = []
    for k, v in envelope.items():
        if str(k).lower() in {"toolcall", "tool_call"}:
            if not isinstance(v, dict):
                return None, {}, False, "", None
            tc_dicts.append(v)

    top_names_ok, top_raw_names = _collect_tool_name_candidates(
        envelope,
        ("tool_name", "toolName", "ToolName", "name"),
    )
    if not top_names_ok:
        return None, {}, False, "", None

    outer_raw_names: list[str] = []
    outer_args_conflict = False
    if tc_dicts:
        decoded_outer_arg_sets: list[dict[str, Any]] = []
        outer_args_ok = True
        for tc_obj in tc_dicts:
            names_ok, tc_names = _collect_tool_name_candidates(tc_obj, _TOOL_NAME_KEYS)
            if not names_ok or not tc_names:
                return None, {}, False, "", None
            outer_raw_names.extend(tc_names)
            oa_ok, oa_conflict, oa_dict = _collect_decoded_arg_dicts(tc_obj, _OUTER_ARG_KEYS)
            if oa_conflict:
                outer_args_conflict = True
            if not oa_ok:
                outer_args_ok = False
            else:
                decoded_outer_arg_sets.append(oa_dict)
        outer_raw_names.extend(top_raw_names)
        if outer_args_ok and len(decoded_outer_arg_sets) > 1:
            first_oa = decoded_outer_arg_sets[0]
            if any(d != first_oa for d in decoded_outer_arg_sets[1:]):
                return (
                    "",
                    {},
                    False,
                    "",
                    "SAFETY BLOCK: Conflicting toolCall envelopes in PreToolUse payload.",
                )
        outer_args = decoded_outer_arg_sets[0] if (outer_args_ok and decoded_outer_arg_sets) else {}
        raw_outer_scan_dicts = tc_dicts
    else:
        if not top_raw_names:
            return None, {}, False, "", None
        outer_raw_names.extend(top_raw_names)
        outer_args_ok, outer_args_conflict, outer_args = _collect_decoded_arg_dicts(envelope, _OUTER_ARG_KEYS)
        raw_outer_scan_dicts = [envelope]

    outer_canonical_set: set[str] = set()
    for rn in outer_raw_names:
        cn = _canonicalize_tool_name(rn)
        if _has_unrecognized_actuation_substring(rn, cn):
            return (
                "",
                {},
                False,
                "",
                "SAFETY BLOCK: Unrecognized or suffixed Bambu actuation tool variant is prohibited.",
            )
        outer_canonical_set.add(cn)

    if len(outer_canonical_set) != 1:
        return (
            "",
            {},
            False,
            "",
            "SAFETY BLOCK: Conflicting or smuggled tool names in PreToolUse payload.",
        )

    outer_norm = next(iter(outer_canonical_set))

    # Collect all nested tool invocation carriers across raw outer dicts and decoded outer_args
    nested_carriers: list[tuple[str, str, bool, bool, dict[str, Any]]] = []
    scan_flags: dict[str, bool] = {
        "depth_exceeded": False,
        "malformed_wrapper": False,
        "malformed_name": False,
        "raw_actuation_substr": False,
    }

    if outer_norm in _DISPATCHER_NAMES:
        if not outer_args_ok:
            if outer_args_conflict:
                return (
                    "",
                    {},
                    False,
                    "bambu",
                    "SAFETY BLOCK: Conflicting argument envelopes in MCP dispatcher payload.",
                )
            return None, {}, False, "bambu", None

        _, raw_server = _ci_lookup(outer_args, ("ServerName", "serverName", "server_name", "server"))
        server_hint = str(raw_server).strip().lower() if isinstance(raw_server, str) else ""

        direct_ok, direct_names = _collect_tool_name_candidates(outer_args, _TOOL_NAME_KEYS)
        if not direct_ok:
            return (
                "",
                {},
                False,
                server_hint,
                "SAFETY BLOCK: Malformed tool name in MCP dispatcher payload.",
            )
        if direct_names:
            d_args_ok, d_conflict, d_args = _collect_decoded_arg_dicts(outer_args, _INNER_ARG_KEYS)
            for rn in direct_names:
                nested_carriers.append((rn, _canonicalize_tool_name(rn), d_args_ok, d_conflict, d_args))

        _scan_nested_wrappers(outer_args, depth=1, carriers=nested_carriers, flags=scan_flags)
    else:
        server_hint = ""
        for rdict in raw_outer_scan_dicts:
            _scan_nested_wrappers(rdict, depth=1, carriers=nested_carriers, flags=scan_flags)

    if scan_flags["depth_exceeded"] or scan_flags["raw_actuation_substr"]:
        return (
            "",
            {},
            False,
            server_hint,
            "SAFETY BLOCK: Excessive wrapper nesting or smuggled actuation payload in PreToolUse.",
        )

    for rn, cn, _, _, _ in nested_carriers:
        if _has_unrecognized_actuation_substring(rn, cn):
            return (
                "",
                {},
                False,
                server_hint,
                "SAFETY BLOCK: Unrecognized or suffixed Bambu actuation tool variant is prohibited.",
            )

    # Combine all non-dispatcher candidates across outer and nested carriers
    all_non_dispatcher_carriers: list[tuple[str, str, bool, bool, dict[str, Any]]] = []
    if outer_norm not in _DISPATCHER_NAMES:
        all_non_dispatcher_carriers.append(
            (outer_raw_names[0], outer_norm, outer_args_ok, outer_args_conflict, outer_args)
        )
    for item in nested_carriers:
        if item[1] not in _DISPATCHER_NAMES:
            all_non_dispatcher_carriers.append(item)

    any_actuation = any(cn in _ACTUATION_TOOLS for _, cn, _, _, _ in all_non_dispatcher_carriers)

    if not any_actuation:
        # Zero actuation tools anywhere in the recursively inspected envelope!
        if outer_norm in _DISPATCHER_NAMES:
            if scan_flags["malformed_wrapper"]:
                return (
                    "",
                    {},
                    False,
                    server_hint,
                    "SAFETY BLOCK: Malformed nested toolCall in MCP dispatcher payload.",
                )
            if not all_non_dispatcher_carriers:
                return "", {}, True, server_hint, None
            primary = all_non_dispatcher_carriers[0]
            return primary[1], primary[4], primary[2], server_hint, None
        return outer_norm, outer_args, outer_args_ok, "", None

    # At least one actuation tool is present in the envelope — enforce zero-trust strictness!
    if scan_flags["malformed_wrapper"] or scan_flags["malformed_name"]:
        return (
            "",
            {},
            False,
            server_hint,
            "SAFETY BLOCK: Malformed tool wrapper alongside actuation tool in PreToolUse payload.",
        )

    distinct_canonical = {cn for _, cn, _, _, _ in all_non_dispatcher_carriers}
    if len(distinct_canonical) != 1:
        msg = (
            "SAFETY BLOCK: Conflicting or smuggled tool names in MCP dispatcher payload."
            if outer_norm in _DISPATCHER_NAMES
            else "SAFETY BLOCK: Conflicting or smuggled tool names in PreToolUse payload."
        )
        return "", {}, False, server_hint, msg

    resolved_tool = next(iter(distinct_canonical))
    if any(c_conflict for _, _, _, c_conflict, _ in all_non_dispatcher_carriers):
        return (
            "",
            {},
            False,
            server_hint,
            "SAFETY BLOCK: Conflicting argument envelopes in PreToolUse payload.",
        )
    if any(not c_ok for _, _, c_ok, _, _ in all_non_dispatcher_carriers):
        return resolved_tool, {}, False, server_hint, None

    non_empty_arg_dicts = [c_args for _, _, _, _, c_args in all_non_dispatcher_carriers if c_args]
    if len(non_empty_arg_dicts) > 1 and any(d != non_empty_arg_dicts[0] for d in non_empty_arg_dicts[1:]):
        return (
            "",
            {},
            False,
            server_hint,
            "SAFETY BLOCK: Conflicting argument envelopes in MCP dispatcher payload.",
        )

    resolved_args = non_empty_arg_dicts[0] if non_empty_arg_dicts else {}
    return resolved_tool, resolved_args, True, server_hint, None


def _extract_unique_ci_str_arg(args: dict[str, Any], target_key: str) -> str | None:
    """Return unique stripped string value for `target_key` (case-insensitive), or None on missing/type/conflict."""
    tl = target_key.lower()
    values: set[str] = set()
    found_any = False
    for k, v in args.items():
        if str(k).lower() == tl:
            found_any = True
            if not isinstance(v, str) or not v.strip():
                return None
            values.add(v.strip().lower())
    if not found_any or len(values) != 1:
        return None
    return next(iter(values))


def _has_symlink_along_path(target_path: Path, trusted_base_dir: Path) -> bool:
    """Return True if `target_path` or any directory component below common OS ancestors is a symlink."""
    abs_target = Path(os.path.abspath(os.path.expanduser(str(target_path))))
    abs_base = Path(os.path.abspath(os.path.expanduser(str(trusted_base_dir))))
    # OS root ancestors strictly above `trusted_base_dir` (e.g. `/tmp` or `/var` on platforms that symlink them)
    exempt_os_ancestors = set(abs_base.parents)
    if os.path.islink(abs_target):
        return True
    for parent in abs_target.parents:
        if parent in exempt_os_ancestors:
            break
        if os.path.islink(parent):
            return True
    return False


def _compute_regular_file_sha256_nofollow(path: Path) -> str:
    """Atomically open regular file with O_NOFOLLOW + O_NONBLOCK, verify S_ISREG, and compute SHA-256."""
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), open_flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Target is not a regular file")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest().lower()
    finally:
        os.close(fd)


def _format_duration_s(seconds: Any) -> str:
    if isinstance(seconds, bool):
        return "?m"
    if isinstance(seconds, int):
        total = max(0, seconds)
    else:
        try:
            sec_f = float(seconds)
            if not math.isfinite(sec_f):
                return "?m"
            total = max(0, int(round(sec_f)))
        except Exception:
            return "?m"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s" if secs else f"{minutes}m"
    return f"{secs}s"


def _format_weight_g(weight: Any) -> str:
    try:
        val = float(weight)
        if not math.isfinite(val) or val < 0:
            return "?"
        return f"{val:.1f}"
    except Exception:
        return "?"


def _evaluate_start_print(args: dict[str, Any], data_dir: Path) -> tuple[str, str]:
    """Verify all cryptographic and forensic checks on `bambu_start_print`."""
    slice_sha256 = _extract_unique_ci_str_arg(args, "slice_sha256")
    if slice_sha256 is None or not _SHA256_RE.fullmatch(slice_sha256):
        return "deny", _DENY_RECEIPT_REASON

    raw_receipts_dir = data_dir / "receipts"
    if os.path.islink(raw_receipts_dir):
        return "deny", _DENY_RECEIPT_REASON

    resolved_data_dir = data_dir.resolve(strict=False)
    receipts_dir = raw_receipts_dir.resolve(strict=False)
    if receipts_dir.parent != resolved_data_dir:
        return "deny", _DENY_RECEIPT_REASON

    raw_receipt_path = raw_receipts_dir / f"{slice_sha256}.json"
    if os.path.islink(raw_receipt_path):
        return "deny", _DENY_RECEIPT_REASON

    receipt_path = raw_receipt_path.resolve(strict=False)
    if receipt_path.parent != receipts_dir:
        return "deny", _DENY_RECEIPT_REASON

    try:
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        r_fd = os.open(str(raw_receipt_path), open_flags)
        try:
            if not stat.S_ISREG(os.fstat(r_fd).st_mode):
                return "deny", _DENY_RECEIPT_REASON
            chunks: list[bytes] = []
            while True:
                buf = os.read(r_fd, 65536)
                if not buf:
                    break
                chunks.append(buf)
            receipt = json.loads(b"".join(chunks).decode("utf-8"))
        finally:
            os.close(r_fd)
    except Exception:
        return "deny", _DENY_RECEIPT_REASON

    if not isinstance(receipt, dict):
        return "deny", _DENY_RECEIPT_REASON

    stored_sha = receipt.get("slice_sha256")
    if not isinstance(stored_sha, str) or not hmac.compare_digest(stored_sha.strip().lower(), slice_sha256):
        return "deny", _DENY_RECEIPT_REASON

    if receipt.get("checks_passed") is not True:
        return "deny", _DENY_RECEIPT_REASON

    check_results = receipt.get("check_results")
    if not isinstance(check_results, list) or len(check_results) == 0:
        return "deny", _DENY_RECEIPT_REASON
    for item in check_results:
        if not isinstance(item, dict) or item.get("passed") is not True:
            return "deny", _DENY_RECEIPT_REASON

    gcode_3mf_raw = receipt.get("gcode_3mf_path")
    if not isinstance(gcode_3mf_raw, str) or not gcode_3mf_raw.strip():
        return "deny", _DENY_RECEIPT_REASON

    gcode_3mf_path = Path(gcode_3mf_raw.strip())
    if _has_symlink_along_path(gcode_3mf_path, data_dir):
        return "deny", _DENY_RECEIPT_REASON

    try:
        actual_sha256 = _compute_regular_file_sha256_nofollow(gcode_3mf_path)
    except OSError:
        return "deny", _DENY_RECEIPT_REASON

    if not hmac.compare_digest(actual_sha256, slice_sha256):
        return "deny", _DENY_RECEIPT_REASON

    printer_model = str(receipt.get("printer_model") or "Bambu Lab P2S").strip() or "Bambu Lab P2S"
    weight_str = _format_weight_g(receipt.get("estimated_weight_g"))
    duration_str = _format_duration_s(receipt.get("estimated_time_s"))
    reason = (
        f"CONFIRM PHYSICAL BAMBU PRINT: {printer_model} | {weight_str}g | {duration_str} | "
        "Verify build plate is CLEAR before heating/starting!"
    )
    return "force_ask", reason


def _evaluate_control_print(args: dict[str, Any]) -> tuple[str, str]:
    """Evaluate `bambu_control_print` emergency vs heating/motion-affecting actions."""
    action = _extract_unique_ci_str_arg(args, "action")
    if action is None:
        return "deny", "SAFETY BLOCK: Missing, conflicting, or unrecognized bambu_control_print action."

    if action in _IMMEDIATE_ALLOW_CONTROLS:
        return "allow", _ALLOW_EMERGENCY_REASON
    if action in _FORCE_ASK_CONTROLS:
        return (
            "force_ask",
            f"CONFIRM PHYSICAL BAMBU PRINT CONTROL: action={action} | "
            "Verify build plate is CLEAR before heating/starting or resuming active motion!",
        )
    return "deny", f"SAFETY BLOCK: Missing or unrecognized bambu_control_print action ({action!r})."


def _read_stdin_utf8() -> str | None:
    """Read stdin bytes strictly as UTF-8 regardless of host locale / PYTHONIOENCODING."""
    try:
        buf = getattr(sys.stdin, "buffer", None)
        if buf is not None:
            raw_bytes = buf.read()
            if isinstance(raw_bytes, (bytes, bytearray)):
                return bytes(raw_bytes).decode("utf-8", errors="strict")
        return sys.stdin.read()
    except (UnicodeDecodeError, OSError, ValueError):
        return None


def main(argv: list[str] | None = None) -> None:
    eff_argv = sys.argv[1:] if argv is None else argv
    data_dirs = _resolve_trusted_data_dirs(eff_argv)

    raw_stdin = _read_stdin_utf8()
    if not raw_stdin or not raw_stdin.strip():
        _emit_and_exit("deny", "SAFETY BLOCK: Malformed or unreadable PreToolUse JSON payload on stdin.")

    try:
        envelope = json.loads(raw_stdin)
    except Exception:
        _emit_and_exit("deny", "SAFETY BLOCK: Malformed or unreadable PreToolUse JSON payload on stdin.")

    if not isinstance(envelope, dict):
        _emit_and_exit("deny", "SAFETY BLOCK: Malformed or unreadable PreToolUse JSON payload on stdin.")

    tool_name, tool_args, args_valid, server_hint, deny_override_reason = _extract_tool_invocation(envelope)

    if deny_override_reason is not None:
        _emit_and_exit("deny", deny_override_reason)

    if tool_name is None:
        _emit_and_exit("deny", "SAFETY BLOCK: Malformed or unreadable PreToolUse JSON payload on stdin.")

    if tool_name == "":
        if "bambu" in server_hint:
            _emit_and_exit("deny", "SAFETY BLOCK: Unreadable tool name in Bambu MCP tool call.")
        _emit_and_exit("allow", "Non-actuation tool allowed.")

    if tool_name == "bambu_send_raw_command":
        _emit_and_exit(
            "deny",
            f"{_DENY_RECEIPT_REASON} Raw printer command execution (bambu_send_raw_command) is prohibited.",
        )

    if tool_name == "bambu_start_print":
        if not args_valid:
            _emit_and_exit("deny", _DENY_RECEIPT_REASON)
        last_decision, last_reason = "deny", _DENY_RECEIPT_REASON
        for cand_dir in data_dirs:
            last_decision, last_reason = _evaluate_start_print(tool_args, cand_dir)
            if last_decision == "force_ask":
                break
        _emit_and_exit(last_decision, last_reason)

    if tool_name == "bambu_control_print":
        if not args_valid:
            _emit_and_exit("deny", "SAFETY BLOCK: Malformed arguments in bambu_control_print tool call.")
        decision, reason = _evaluate_control_print(tool_args)
        _emit_and_exit(decision, reason)

    _emit_and_exit("allow", "Non-actuation tool allowed.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        _emit_and_exit("deny", "SAFETY BLOCK: Unexpected internal error in PreToolUse hardware safety hook.")
