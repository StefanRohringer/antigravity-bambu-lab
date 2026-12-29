#!/usr/bin/env python3
"""Canonical Opaque-Box E2E Test Runner & Validator for the Bambu Lab Antigravity Plugin.

Modes:
  python3 tests/e2e/run_e2e.py [--tier {1,2,3,4,all}] [extra pytest args...]
  python3 tests/e2e/run_e2e.py --self-test-harness
  python3 tests/e2e/run_e2e.py --validate-suite
"""

from __future__ import annotations

import argparse
import ast
import base64
import ftplib
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from tests.e2e.helpers import (  # noqa: E402
    McpStdioClient,
    PluginRootSnapshot,
    assert_no_secret_leak,
    build_synthetic_gcode_3mf,
    compute_mesh_signed_volume_and_manifold,
    create_bambu_studio_cli_shim,
    create_blender_cli_shim,
    create_gdrive_cli_shim,
    inspect_jpeg,
    inspect_png,
    make_axis_aligned_box_triangles,
    read_binary_stl_triangles,
    read_mesh_triangles,
    resolve_host_python,
    write_ascii_stl_box,
    write_binary_stl_box,
    write_degenerate_stl,
    write_floating_two_islands_stl,
    write_inverted_normals_box_stl,
    write_meter_scale_glb_box,
    write_multicolor_3mf,
    write_non_manifold_open_box_stl,
    write_openscad_box,
    write_overhang_ledge_stl,
    write_overlapping_assembly_3mf,
    write_ply_box,
    write_synthetic_png,
    write_thin_wall_stl,
    write_wavefront_obj_box,
)
from tests.e2e.mock_bambu_harness import (  # noqa: E402
    DEFAULT_TEST_JPEG_BYTES,
    MockBambuP2SHarness,
    reassemble_rfc2435_rtp_jpeg,
)
from tests.e2e.mock_bambu_harness.mqtt_broker import (  # noqa: E402
    decode_mqtt_utf8,
    decode_mqtt_varint_from_buffer,
    encode_mqtt_utf8,
    encode_mqtt_varint,
)

E2E_ROOT = Path(__file__).resolve().parent
ALL_FEATURES: tuple[str, ...] = tuple(f"F{i}" for i in range(1, 17))

TIER_DIRS: dict[str, Path] = {
    "1": E2E_ROOT / "tier1_features",
    "2": E2E_ROOT / "tier2_boundaries",
    "3": E2E_ROOT / "tier3_combinations",
    "4": E2E_ROOT / "tier4_workflows",
}


# ---------------------------------------------------------------------------
# Pytest Binary / Command Resolution
# ---------------------------------------------------------------------------


def resolve_pytest_command() -> list[str]:
    """Resolve pytest invocation across pyenv Python and pipx pytest environments."""
    if importlib.util.find_spec("pytest") is not None:
        return [sys.executable, "-m", "pytest"]
    venv_pytest = WORKSPACE_ROOT / ".venv" / "bin" / "pytest"
    if venv_pytest.is_file() and os.access(venv_pytest, os.X_OK):
        return [str(venv_pytest)]
    which_pytest = shutil.which("pytest")
    if which_pytest:
        return [which_pytest]
    return ["/opt/pipx/bin/pytest"]


# ---------------------------------------------------------------------------
# 1. Static AST Opaque-Box, Pure-Stdlib & Anti-Vacuity Audit
# ---------------------------------------------------------------------------

_ALLOWED_TOP_LEVEL_IMPORTS: frozenset[str] = frozenset(
    set(sys.stdlib_module_names)
    | {
        "__future__",
        "pytest",
        "_pytest",
        "tests",
    }
)

_FORBIDDEN_IMPORT_SUBSTRINGS: tuple[str, ...] = (
    "bambu_runtime",
    "bambu_mcp_server",
    "pre_print_safety_hook",
    "bambu_local_bridge",
    "plugins.bambu",
)

_FORBIDDEN_PATH_OR_MOD_SUBSTRINGS: tuple[str, ...] = (
    *_FORBIDDEN_IMPORT_SUBSTRINGS,
    "plugins/bambu-lab",
    "plugins/bambu_lab",
    "plugins\\bambu-lab",
    "bambu-lab/scripts",
)

_FORBIDDEN_PLUGIN_PATH_VARS: frozenset[str] = frozenset({
    "PLUGIN_ROOT",
    "MCP_SERVER_SCRIPT",
    "SAFETY_HOOK_SCRIPT",
    "LOCAL_BRIDGE_SCRIPT",
})

_MEANINGFUL_ASSERT_HELPER_PREFIXES: tuple[str, ...] = (
    "assert_",
    "verify_",
    "check_",
)

_FORBIDDEN_SKIP_CALL_NAMES: frozenset[str] = frozenset({
    "pytest.skip",
    "skip",
    "pytest.xfail",
    "xfail",
    "pytest.importorskip",
    "importorskip",
    "_pytest.outcomes.skip",
    "_pytest.outcomes.xfail",
})

_FORBIDDEN_SKIP_DECORATOR_NAMES: frozenset[str] = frozenset({
    "pytest.mark.skip",
    "pytest.mark.skipif",
    "pytest.mark.xfail",
    "mark.skip",
    "mark.skipif",
    "mark.xfail",
    "skip",
    "skipif",
    "xfail",
    "unittest.skip",
    "unittest.skipIf",
    "unittest.skipUnless",
    "unittest.expectedFailure",
})


def _resolve_expr_dotted_name(
    expr: ast.AST,
    alias_map: dict[str, str] | None = None,
) -> str:
    """Recursively resolve a full dotted Name/Attribute chain (with optional import alias lookup)."""
    if isinstance(expr, ast.Name):
        if alias_map and expr.id in alias_map:
            return alias_map[expr.id]
        return expr.id
    if isinstance(expr, ast.Attribute):
        prefix = _resolve_expr_dotted_name(expr.value, alias_map)
        if prefix:
            return f"{prefix}.{expr.attr}"
        return expr.attr
    return ""


def _call_func_name(
    call_node: ast.Call,
    alias_map: dict[str, str] | None = None,
) -> str:
    return _resolve_expr_dotted_name(call_node.func, alias_map)


def _eval_const_str_expr(expr: ast.AST) -> str | None:
    """Evaluate a string constant or constant '+' string concatenation if statically known."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _eval_const_str_expr(expr.left)
        right = _eval_const_str_expr(expr.right)
        if left is not None and right is not None:
            return left + right
    return None


def _extract_all_string_fragments(expr: ast.AST) -> list[str]:
    """Collect all string literals and constant string concatenations inside ``expr``."""
    results: list[str] = []
    whole = _eval_const_str_expr(expr)
    if whole is not None:
        results.append(whole)
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if sub.value not in results:
                results.append(sub.value)
        elif isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Add):
            joined = _eval_const_str_expr(sub)
            if joined is not None and joined not in results:
                results.append(joined)
        elif isinstance(sub, ast.JoinedStr):
            lit_joined = "".join(
                part.value
                for part in sub.values
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
            )
            if lit_joined and lit_joined not in results:
                results.append(lit_joined)
    return results


def _is_pure_literal_expr(expr: ast.AST) -> bool:
    """Return True if ``expr`` consists solely of literal constants/containers/operators."""
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_pure_literal_expr(e) for e in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            k is not None and _is_pure_literal_expr(k) and _is_pure_literal_expr(v)
            for k, v in zip(expr.keys, expr.values)
        )
    if isinstance(expr, ast.UnaryOp):
        return _is_pure_literal_expr(expr.operand)
    if isinstance(expr, ast.BinOp):
        return _is_pure_literal_expr(expr.left) and _is_pure_literal_expr(expr.right)
    if isinstance(expr, ast.BoolOp):
        return all(_is_pure_literal_expr(v) for v in expr.values)
    if isinstance(expr, ast.Compare):
        return _is_pure_literal_expr(expr.left) and all(
            _is_pure_literal_expr(c) for c in expr.comparators
        )
    if isinstance(expr, ast.IfExp):
        return (
            _is_pure_literal_expr(expr.test)
            and _is_pure_literal_expr(expr.body)
            and _is_pure_literal_expr(expr.orelse)
        )
    return False


def _is_constant_or_tautology_assert(expr: ast.AST) -> bool:
    """Detect vacuous constant assertions (``assert True``, ``assert (1, 2)``, ``assert 1 == 1``)."""
    if _is_pure_literal_expr(expr):
        return True
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
        for branch in expr.values:
            if _is_pure_literal_expr(branch):
                try:
                    if bool(ast.literal_eval(branch)) is True:
                        return True
                except Exception:
                    return True
    if (
        isinstance(expr, ast.Compare)
        and len(expr.ops) == 1
        and len(expr.comparators) == 1
        and isinstance(expr.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
        and not any(isinstance(sub, ast.Call) for sub in ast.walk(expr.left))
        and ast.dump(expr.left) == ast.dump(expr.comparators[0])
    ):
        return True
    return False


def _audit_decorator_list(
    decorators: list[ast.expr],
    owner_name: str,
    rel_path: str,
    alias_map: dict[str, str] | None = None,
) -> list[str]:
    errors: list[str] = []
    for dec in decorators:
        target = dec.func if isinstance(dec, ast.Call) else dec
        resolved = _resolve_expr_dotted_name(target, alias_map)
        raw_name = _resolve_expr_dotted_name(target, None)
        for cand in {resolved, raw_name}:
            if cand in _FORBIDDEN_SKIP_DECORATOR_NAMES or cand.endswith(
                (".mark.skip", ".mark.skipif", ".mark.xfail")
            ):
                errors.append(
                    f"{rel_path}:{dec.lineno} {owner_name}: @{cand} decorator is prohibited "
                    f"(TEST_INFRA.md § 1 Rule 5: no silent failure masking)"
                )
                break
    return errors


def _audit_single_test_function(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    rel_path: str,
    alias_map: dict[str, str] | None = None,
) -> list[str]:
    errors: list[str] = []
    errors.extend(_audit_decorator_list(fn_node.decorator_list, fn_node.name, rel_path, alias_map))

    body = list(fn_node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]

    if not body:
        errors.append(f"{rel_path}:{fn_node.lineno} {fn_node.name}: empty docstring-only test stub")
        return errors

    def _is_noop(stmt: ast.stmt) -> bool:
        if isinstance(stmt, ast.Pass):
            return True
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            return True
        return False

    if all(_is_noop(s) for s in body):
        errors.append(f"{rel_path}:{fn_node.lineno} {fn_node.name}: vacuous pass/Ellipsis test stub")
        return errors

    meaningful_assert_count = 0
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Assert):
            if _is_constant_or_tautology_assert(node.test):
                errors.append(
                    f"{rel_path}:{node.lineno} {fn_node.name}: vacuous constant/tautology assert "
                    f"({ast.unparse(node.test)})"
                )
            else:
                meaningful_assert_count += 1
        elif isinstance(node, ast.Raise) and node.exc is not None:
            exc_expr = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            exc_name = _resolve_expr_dotted_name(exc_expr, alias_map)
            if exc_name in ("SkipTest", "unittest.SkipTest", "_pytest.outcomes.Skipped"):
                errors.append(
                    f"{rel_path}:{node.lineno} {fn_node.name}: raising {exc_name} is prohibited"
                )
        elif isinstance(node, ast.Call):
            resolved_cname = _call_func_name(node, alias_map)
            raw_cname = _call_func_name(node, None)
            if (
                resolved_cname in _FORBIDDEN_SKIP_CALL_NAMES
                or raw_cname in _FORBIDDEN_SKIP_CALL_NAMES
            ):
                errors.append(
                    f"{rel_path}:{node.lineno} {fn_node.name}: {resolved_cname or raw_cname}() is prohibited "
                    f"(no conditional or unconditional skips/xfails allowed)"
                )
                continue

            short_name = (resolved_cname or raw_cname).rsplit(".", 1)[-1]
            if resolved_cname in ("pytest.raises", "raises", "pytest.fail", "fail") or raw_cname in (
                "pytest.raises",
                "raises",
                "pytest.fail",
                "fail",
            ):
                meaningful_assert_count += 1
            elif short_name.startswith(_MEANINGFUL_ASSERT_HELPER_PREFIXES):
                meaningful_assert_count += 1

    if meaningful_assert_count == 0:
        errors.append(
            f"{rel_path}:{fn_node.lineno} {fn_node.name}: zero concrete assertions "
            f"(no assert, pytest.raises, or assert_* helper call)"
        )
    return errors


def run_ast_suite_audit(
    e2e_root: Path = E2E_ROOT,
    workspace_root: Path | None = None,
) -> list[str]:
    """Scan all ``tests/e2e/**/*.py`` files for opaque-box, stdlib-only, and non-vacuous rules."""
    eff_ws_root = workspace_root if workspace_root is not None else WORKSPACE_ROOT
    violations: list[str] = []
    py_files = sorted(e2e_root.rglob("*.py"))

    sys_path_mutators = frozenset({
        "sys.path.insert",
        "sys.path.append",
        "sys.path.extend",
        "path.insert",
        "path.append",
        "path.extend",
    })
    dynamic_importers = frozenset({
        "importlib.import_module",
        "import_module",
        "__import__",
        "builtins.__import__",
        "importlib.__import__",
        "runpy.run_module",
        "run_module",
    })
    spec_probes = frozenset({
        "importlib.util.find_spec",
        "util.find_spec",
        "find_spec",
    })
    file_loaders = frozenset({
        "importlib.util.spec_from_file_location",
        "util.spec_from_file_location",
        "spec_from_file_location",
        "importlib.machinery.SourceFileLoader",
        "machinery.SourceFileLoader",
        "SourceFileLoader",
        "runpy.run_path",
        "run_path",
    })

    for py_path in py_files:
        try:
            rel = py_path.relative_to(eff_ws_root).as_posix()
        except ValueError:
            rel = py_path.as_posix()
        source = py_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(py_path))
        except SyntaxError as exc:
            violations.append(f"{rel}:{exc.lineno}: SyntaxError: {exc.msg}")
            continue

        in_tier_dir = any(part.startswith("tier") for part in py_path.relative_to(e2e_root).parts)

        # Pass 1: Build import alias table and validate all static import statements
        alias_map: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name
                    local_name = alias.asname or mod.split(".", 1)[0]
                    if alias.asname:
                        alias_map[local_name] = mod
                    if any(bad in mod for bad in _FORBIDDEN_IMPORT_SUBSTRINGS):
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden internal white-box import {mod!r}"
                        )
                    top = mod.split(".", 1)[0]
                    if top not in _ALLOWED_TOP_LEVEL_IMPORTS:
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden non-stdlib third-party import {mod!r}"
                        )

            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if any(bad in mod for bad in _FORBIDDEN_IMPORT_SUBSTRINGS):
                    violations.append(
                        f"{rel}:{node.lineno}: forbidden internal white-box import from {mod!r}"
                    )
                for alias in node.names:
                    local_name = alias.asname or alias.name
                    if mod:
                        alias_map[local_name] = f"{mod}.{alias.name}"
                    if any(bad in alias.name for bad in _FORBIDDEN_IMPORT_SUBSTRINGS):
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden internal symbol import {alias.name!r}"
                        )
                if node.level == 0 and mod:
                    top = mod.split(".", 1)[0]
                    if top not in _ALLOWED_TOP_LEVEL_IMPORTS:
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden non-stdlib third-party import from {mod!r}"
                        )

        # Pass 2: Validate dynamic sys.path / importlib / __import__ / spec_from_file_location calls
        for node in ast.walk(tree):
            if isinstance(node, ast.AugAssign):
                t_name = _resolve_expr_dotted_name(node.target, alias_map)
                if t_name in ("sys.path", "path"):
                    for sval in _extract_all_string_fragments(node.value):
                        if any(bad in sval for bad in _FORBIDDEN_PATH_OR_MOD_SUBSTRINGS):
                            violations.append(
                                f"{rel}:{node.lineno}: forbidden internal path/module injection {sval!r}"
                            )
                    if any(
                        isinstance(sub, ast.Name) and sub.id in _FORBIDDEN_PLUGIN_PATH_VARS
                        for sub in ast.walk(node.value)
                    ):
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden internal PLUGIN_ROOT sys.path injection"
                        )

            elif isinstance(node, ast.Call):
                resolved_cname = _call_func_name(node, alias_map)
                raw_cname = _call_func_name(node, None)
                cnames = {resolved_cname, raw_cname}
                all_arg_exprs: list[ast.AST] = [
                    *node.args,
                    *(kw.value for kw in node.keywords if kw.value is not None),
                ]

                if cnames & sys_path_mutators:
                    for expr in all_arg_exprs:
                        for sval in _extract_all_string_fragments(expr):
                            if any(bad in sval for bad in _FORBIDDEN_PATH_OR_MOD_SUBSTRINGS):
                                violations.append(
                                    f"{rel}:{node.lineno}: forbidden internal path/module injection {sval!r}"
                                )
                        if any(
                            isinstance(sub, ast.Name) and sub.id in _FORBIDDEN_PLUGIN_PATH_VARS
                            for sub in ast.walk(expr)
                        ):
                            violations.append(
                                f"{rel}:{node.lineno}: forbidden internal PLUGIN_ROOT sys.path injection"
                            )

                elif cnames & (dynamic_importers | spec_probes):
                    for expr in all_arg_exprs:
                        for sval in _extract_all_string_fragments(expr):
                            if any(bad in sval for bad in _FORBIDDEN_PATH_OR_MOD_SUBSTRINGS):
                                violations.append(
                                    f"{rel}:{node.lineno}: forbidden internal path/module injection {sval!r}"
                                )

                    target_exprs: list[ast.AST] = []
                    if node.args:
                        target_exprs.append(node.args[0])
                    for kw in node.keywords:
                        if kw.arg in ("name", "package", "mod_name") and kw.value is not None:
                            target_exprs.append(kw.value)

                    if not target_exprs and (cnames & dynamic_importers):
                        violations.append(
                            f"{rel}:{node.lineno}: dynamic import {resolved_cname or raw_cname}() missing literal target"
                        )

                    for t_expr in target_exprs:
                        mod_target = _eval_const_str_expr(t_expr)
                        if mod_target is None:
                            if cnames & dynamic_importers:
                                violations.append(
                                    f"{rel}:{node.lineno}: forbidden non-literal dynamic import via "
                                    f"{resolved_cname or raw_cname}()"
                                )
                            continue
                        stripped = mod_target.lstrip(".")
                        top = stripped.split(".", 1)[0]
                        if top and top not in _ALLOWED_TOP_LEVEL_IMPORTS:
                            violations.append(
                                f"{rel}:{node.lineno}: forbidden non-stdlib third-party dynamic import "
                                f"{mod_target!r}"
                            )

                elif cnames & file_loaders:
                    if in_tier_dir:
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden dynamic file loader "
                            f"{resolved_cname or raw_cname}() in opaque-box E2E test"
                        )
                    for expr in all_arg_exprs:
                        for sval in _extract_all_string_fragments(expr):
                            if any(bad in sval for bad in _FORBIDDEN_PATH_OR_MOD_SUBSTRINGS):
                                violations.append(
                                    f"{rel}:{node.lineno}: forbidden internal path/module injection {sval!r}"
                                )
                        if any(
                            isinstance(sub, ast.Name) and sub.id in _FORBIDDEN_PLUGIN_PATH_VARS
                            for sub in ast.walk(expr)
                        ):
                            violations.append(
                                f"{rel}:{node.lineno}: forbidden internal plugin script loader injection"
                            )

        # Pass 3: Audit tier test classes, module-level pytestmark, and test_* functions
        if in_tier_dir:
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    if any(
                        isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
                    ):
                        for sub in ast.walk(node.value):
                            if isinstance(sub, (ast.Attribute, ast.Name, ast.Call)):
                                target = sub.func if isinstance(sub, ast.Call) else sub
                                dname = _resolve_expr_dotted_name(target, alias_map)
                                if dname in _FORBIDDEN_SKIP_DECORATOR_NAMES or dname.endswith(
                                    (".mark.skip", ".mark.skipif", ".mark.xfail")
                                ):
                                    violations.append(
                                        f"{rel}:{node.lineno}: pytestmark {dname} is prohibited"
                                    )
                                    break
                elif isinstance(node, ast.ClassDef):
                    violations.extend(
                        _audit_decorator_list(node.decorator_list, node.name, rel, alias_map)
                    )
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                    "test_"
                ):
                    violations.extend(_audit_single_test_function(node, rel, alias_map))

    return violations


# ---------------------------------------------------------------------------
# 2. Live Loopback Protocol & Helpers Self-Tests (--self-test-harness)
# ---------------------------------------------------------------------------


def _ftps_read_reply(ctrl_ssl: ssl.SSLSocket, buf: bytearray) -> tuple[int, str, bytearray]:
    lines: list[str] = []
    expected_code: str | None = None
    while True:
        while b"\n" not in buf:
            chunk = ctrl_ssl.recv(4096)
            if not chunk:
                raise RuntimeError("Unexpected EOF on FTPS control socket")
            buf.extend(chunk)
        raw_line, rest = bytes(buf).split(b"\n", 1)
        buf = bytearray(rest)
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
        lines.append(line)
        if len(line) >= 4 and line[:3].isdigit():
            if expected_code is None:
                if line[3] == " ":
                    return int(line[:3]), "\n".join(lines), buf
                expected_code = line[:3]
            elif line[:3] == expected_code and line[3] == " ":
                return int(line[:3]), "\n".join(lines), buf


def _ftps_cmd(ctrl_ssl: ssl.SSLSocket, cmd: str, buf: bytearray) -> tuple[int, str, bytearray]:
    ctrl_ssl.sendall((cmd + "\r\n").encode("utf-8"))
    return _ftps_read_reply(ctrl_ssl, buf)


def _parse_pasv_port(reply_text: str) -> int:
    start = reply_text.index("(") + 1
    end = reply_text.index(")", start)
    nums = [int(x.strip()) for x in reply_text[start:end].split(",")]
    return nums[4] * 256 + nums[5]


def _self_test_ftps(harness: MockBambuP2SHarness) -> None:
    assert harness.ftps is not None
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.verify_mode = ssl.CERT_REQUIRED
    client_ctx.check_hostname = True
    client_ctx.load_verify_locations(cafile=str(harness.cert_path))
    client_ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)

    with socket.create_connection(("127.0.0.1", harness.ftps_port), timeout=5.0) as raw_ctrl:
        with client_ctx.wrap_socket(raw_ctrl, server_hostname="127.0.0.1") as ctrl_ssl:
            rx = bytearray()
            code, _, rx = _ftps_read_reply(ctrl_ssl, rx)
            assert code == 220, f"Expected 220 FTPS banner, got {code}"

            # 1) Reject bad password (530)
            code, _, rx = _ftps_cmd(ctrl_ssl, "USER bblp", rx)
            assert code == 331
            code, _, rx = _ftps_cmd(ctrl_ssl, "PASS WRONG_CODE", rx)
            assert code == 530
            assert harness.ftps.auth_failures == 1

            # 2) Valid login (230) + PBSZ 0 + PROT P + CWD /cache
            code, _, rx = _ftps_cmd(ctrl_ssl, "USER bblp", rx)
            assert code == 331
            code, _, rx = _ftps_cmd(ctrl_ssl, f"PASS {harness.access_code}", rx)
            assert code == 230
            code, _, rx = _ftps_cmd(ctrl_ssl, "PBSZ 0", rx)
            assert code == 200
            code, _, rx = _ftps_cmd(ctrl_ssl, "PROT C", rx)
            assert code == 521
            code, _, rx = _ftps_cmd(ctrl_ssl, "PROT P", rx)
            assert code == 200
            code, _, rx = _ftps_cmd(ctrl_ssl, "TYPE I", rx)
            assert code == 200
            code, _, rx = _ftps_cmd(ctrl_ssl, "CWD /cache", rx)
            assert code == 250

            # 3) Attempt STOR WITHOUT TLS session reuse -> must reject with 522!
            code, pasv_msg, rx = _ftps_cmd(ctrl_ssl, "PASV", rx)
            assert code == 227
            dport1 = _parse_pasv_port(pasv_msg)
            with socket.create_connection(("127.0.0.1", dport1), timeout=5.0) as d_raw_bad:
                code, _, rx = _ftps_cmd(ctrl_ssl, "STOR rejected.gcode.3mf", rx)
                assert code == 150
                try:
                    with client_ctx.wrap_socket(d_raw_bad, server_hostname="127.0.0.1") as d_bad:
                        d_bad.sendall(b"SHOULD_BE_REJECTED")
                except OSError:
                    pass
                code, msg_522, rx = _ftps_read_reply(ctrl_ssl, rx)
                assert code == 522, f"Expected 522 session reuse rejection, got {code}: {msg_522}"
                assert harness.ftps.session_reuse_rejections == 1
                assert "/cache/rejected.gcode.3mf" not in harness.uploaded_files

            # 4) Multi-file 300 KB (307,200 bytes) TLS 1.3 STOR uploads WITH TLS session reuse
            #    and storbinary_no_unwrap (direct close without unwrap()) across PASV & EPSV!
            assert ctrl_ssl.version() == "TLSv1.3", (
                f"Expected default TLSv1.3 control channel, got {ctrl_ssl.version()!r}"
            )
            assert ctrl_ssl.session is not None, "Client SSLSocket lacks TLS session for reuse"
            target_size = 307_200  # 300 KB (>18 TLS records)
            for idx, pasv_verb in enumerate(("PASV", "PASV", "EPSV"), start=1):
                prefix = f"PK\x03\x04MOCK_300KB_GCODE_3MF_{idx}_".encode("ascii")
                payload = prefix + os.urandom(target_size - len(prefix))
                assert len(payload) == target_size
                expected_sha = hashlib.sha256(payload).hexdigest()
                fname = f"plate_300kb_{idx}.gcode.3mf"

                code, pasv_msg, rx = _ftps_cmd(ctrl_ssl, pasv_verb, rx)
                if pasv_verb == "PASV":
                    assert code == 227, f"Expected 227 PASV, got {code}: {pasv_msg}"
                    dport_ok = _parse_pasv_port(pasv_msg)
                else:
                    assert code == 229, f"Expected 229 EPSV, got {code}: {pasv_msg}"
                    p_start = pasv_msg.index("(|||") + 4
                    p_end = pasv_msg.index("|)", p_start)
                    dport_ok = int(pasv_msg[p_start:p_end])

                d_raw_ok = socket.create_connection(("127.0.0.1", dport_ok), timeout=5.0)
                code, _, rx = _ftps_cmd(ctrl_ssl, f"STOR {fname}", rx)
                assert code == 150
                d_ok = client_ctx.wrap_socket(
                    d_raw_ok,
                    server_hostname="127.0.0.1",
                    session=ctrl_ssl.session,
                )
                d_ok.sendall(payload)
                # Deliberately close WITHOUT d_ok.unwrap() to verify zero unread NewSessionTicket RST
                d_ok.close()
                code, msg_226, rx = _ftps_read_reply(ctrl_ssl, rx)
                assert code == 226, f"Expected 226 Transfer complete, got {code}: {msg_226}"
                stored = harness.uploaded_files.get(f"/cache/{fname}")
                assert stored is not None, f"Missing uploaded file /cache/{fname}"
                assert len(stored) == target_size, (
                    f"TLS 1.3 FTPS upload truncated: {len(stored)} != {target_size}"
                )
                assert hashlib.sha256(stored).hexdigest() == expected_sha
                assert stored == payload

                # Verify SIZE reports exact 307,200 bytes
                code, size_msg, rx = _ftps_cmd(ctrl_ssl, f"SIZE /cache/{fname}", rx)
                assert code == 213 and str(target_size) in size_msg

            # 5) Verify cloud_chroot_locked 550 behavior
            harness.ftps.cloud_chroot_locked = True
            code, _, rx = _ftps_cmd(ctrl_ssl, "CWD /sdcard", rx)
            assert code == 550
            harness.ftps.cloud_chroot_locked = False

            code, _, rx = _ftps_cmd(ctrl_ssl, "QUIT", rx)
            assert code == 221

    # 6) Also verify stdlib ftplib.FTP_TLS (Implicit + session reuse + no-unwrap STOR) 300 KB upload
    import io

    class _ImplicitReuseFTPS(ftplib.FTP_TLS):
        def connect(self, host: str = "", port: int = 0, timeout: float = -999, source_address: Any = None) -> str:
            if host:
                self.host = host
            if port > 0:
                self.port = port
            if timeout != -999:
                self.timeout = timeout
            self.sock = socket.create_connection((self.host, self.port), self.timeout, source_address)
            self.af = self.sock.family
            self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
            self.file = self.sock.makefile("r", encoding=self.encoding)
            self.welcome = self.getresp()
            return self.welcome

        def ntransfercmd(self, cmd: str, rest: Any = None) -> tuple[socket.socket, int | None]:
            conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
            if self._prot_p:
                ctrl_sess = getattr(self.sock, "session", None)
                conn = self.context.wrap_socket(
                    conn,
                    server_hostname=self.host,
                    session=ctrl_sess,
                )
            return conn, size

        def storbinary(self, cmd: str, fp: Any, blocksize: int = 32768, callback: Any = None, rest: Any = None) -> str:
            self.voidcmd("TYPE I")
            conn = self.transfercmd(cmd, rest)
            try:
                while True:
                    buf = fp.read(blocksize)
                    if not buf:
                        break
                    conn.sendall(buf)
                    if callback:
                        callback(buf)
            finally:
                conn.close()
            return self.voidresp()

    ftps_cli = _ImplicitReuseFTPS(context=client_ctx)
    ftps_cli.connect("127.0.0.1", harness.ftps_port, timeout=5.0)
    ftps_cli.login("bblp", harness.access_code)
    ftps_cli.prot_p()
    ftps_cli.cwd("/cache")
    ftplib_payload = b"PK\x03\x04FTPLIB_TLS13_300KB_" + os.urandom(307_200 - 23)
    assert len(ftplib_payload) == 307_200
    ftps_cli.storbinary("STOR ftplib_300kb.gcode.3mf", io.BytesIO(ftplib_payload))
    ftps_cli.quit()
    stored_ftplib = harness.uploaded_files.get("/cache/ftplib_300kb.gcode.3mf")
    assert stored_ftplib is not None and len(stored_ftplib) == 307_200
    assert stored_ftplib == ftplib_payload


def _mqtt_read_packet(tls_sock: ssl.SSLSocket, rx_buf: bytearray) -> tuple[int, bytes]:
    while True:
        if len(rx_buf) >= 2:
            try:
                rem_len, body_start = decode_mqtt_varint_from_buffer(rx_buf, 1)
            except IndexError:
                rem_len = -1
                body_start = -1
            if rem_len >= 0 and len(rx_buf) >= body_start + rem_len:
                b0 = rx_buf[0]
                body = bytes(rx_buf[body_start : body_start + rem_len])
                del rx_buf[: body_start + rem_len]
                return b0, body
        chunk = tls_sock.recv(16384)
        if not chunk:
            raise RuntimeError("Unexpected EOF on MQTT TLS socket")
        rx_buf.extend(chunk)


def _mqtt_build_connect(client_id: str, username: str, password: str) -> bytes:
    var_hdr = encode_mqtt_utf8("MQTT") + bytes([4, 0xC2]) + struct.pack(">H", 30)
    pw_raw = password.encode("utf-8")
    body = (
        var_hdr
        + encode_mqtt_utf8(client_id)
        + encode_mqtt_utf8(username)
        + struct.pack(">H", len(pw_raw))
        + pw_raw
    )
    return b"\x10" + encode_mqtt_varint(len(body)) + body


def _mqtt_send_publish(
    tls_sock: ssl.SSLSocket,
    topic: str,
    obj: dict[str, Any],
    qos: int = 1,
    packet_id: int = 1,
) -> None:
    raw_json = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    hdr = encode_mqtt_utf8(topic) + (struct.pack(">H", packet_id) if qos > 0 else b"")
    body = hdr + raw_json
    b0 = 0x30 | (qos << 1)
    tls_sock.sendall(bytes([b0]) + encode_mqtt_varint(len(body)) + body)


def _self_test_mqtt(harness: MockBambuP2SHarness) -> None:
    assert harness.mqtt is not None
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE

    # 1) Wrong password -> CONNACK 0x05
    with socket.create_connection(("127.0.0.1", harness.mqtt_port), timeout=5.0) as raw_bad:
        with client_ctx.wrap_socket(raw_bad, server_hostname="127.0.0.1") as tls_bad:
            tls_bad.sendall(_mqtt_build_connect("e2e-bad", "bblp", "BADPASS1"))
            rx_bad = bytearray()
            b0, body = _mqtt_read_packet(tls_bad, rx_bad)
            assert (b0 >> 4) == 2 and body == b"\x00\x05", f"Expected CONNACK 0x05, got {body!r}"
            assert harness.mqtt.auth_failures == 1

    # 2) Valid auth + PING + wildcard SUBSCRIBE + pushall + delta + DevMode + project_file + HMS
    with socket.create_connection(("127.0.0.1", harness.mqtt_port), timeout=5.0) as raw_ok:
        raw_ok.settimeout(5.0)
        with client_ctx.wrap_socket(raw_ok, server_hostname="127.0.0.1") as tls_ok:
            tls_ok.sendall(_mqtt_build_connect("e2e-ok", "bblp", harness.access_code))
            rx = bytearray()
            b0, body = _mqtt_read_packet(tls_ok, rx)
            assert (b0 >> 4) == 2 and body == b"\x00\x00"

            # PINGREQ -> PINGRESP
            tls_ok.sendall(b"\xC0\x00")
            b0, _ = _mqtt_read_packet(tls_ok, rx)
            assert (b0 >> 4) == 13

            # SUBSCRIBE wildcard device/+/report
            sub_body = struct.pack(">H", 10) + encode_mqtt_utf8("device/+/report") + b"\x01"
            tls_ok.sendall(b"\x82" + encode_mqtt_varint(len(sub_body)) + sub_body)
            b0, body = _mqtt_read_packet(tls_ok, rx)
            assert (b0 >> 4) == 9 and body == struct.pack(">H", 10) + b"\x01"

            # Queue partial delta frame after pushall & inject 64-bit HMS fault
            harness.inject_hms_fault(0x03002000, 0x00020001)
            harness.mqtt.queue_delta_after_pushall(
                {"nozzle_temper": 215.5, "mc_percent": 37},
                persistent=False,
            )
            req_topic = f"device/{harness.serial}/request"
            _mqtt_send_publish(
                tls_ok,
                req_topic,
                {"pushing": {"sequence_id": "100", "command": "pushall"}},
                qos=1,
                packet_id=11,
            )

            reports: list[dict[str, Any]] = []
            saw_puback = False
            while len(reports) < 2 or not saw_puback:
                b0, p_body = _mqtt_read_packet(tls_ok, rx)
                ptype = b0 >> 4
                if ptype == 4:
                    saw_puback = True
                elif ptype == 3:
                    qos = (b0 >> 1) & 0x03
                    t_name, pos = decode_mqtt_utf8(p_body, 0)
                    if qos > 0:
                        pid = struct.unpack(">H", p_body[pos : pos + 2])[0]
                        pos += 2
                        tls_ok.sendall(b"\x40\x02" + struct.pack(">H", pid))
                    assert t_name == f"device/{harness.serial}/report"
                    reports.append(json.loads(p_body[pos:].decode("utf-8")))

            full_print = reports[0]["print"]
            delta_print = reports[1]["print"]
            assert full_print["gcode_state"] == "IDLE"
            assert full_print["fun"] == "3EC18FFF9CFF"
            assert "ams" in full_print and full_print["hms"] == [
                {"attr": 0x03002000, "code": 0x00020001}
            ]
            assert delta_print["nozzle_temper"] == 215.5
            assert delta_print["mc_percent"] == 37
            assert "ams" not in delta_print, "Delta frame must omit unchanged keys like 'ams'"

            # Developer Mode OFF -> drops unsigned print.project_file, accepts signed 'header.sign'
            harness.set_developer_mode(False)
            _mqtt_send_publish(
                tls_ok,
                req_topic,
                {
                    "print": {
                        "sequence_id": "101",
                        "command": "project_file",
                        "url": "ftp:///cache/test.gcode.3mf",
                    }
                },
                qos=1,
                packet_id=12,
            )
            b0, _ = _mqtt_read_packet(tls_ok, rx)
            assert (b0 >> 4) == 4
            assert len(harness.unsigned_dropped_commands) == 1
            assert len(harness.received_project_files) == 0

            # Signed 'header.sign' (no leading space!) accepted even when Developer Mode is OFF
            _mqtt_send_publish(
                tls_ok,
                req_topic,
                {
                    "header": {"sign": "MOCK_BAMBU_CLOUD_RSA_SIG"},
                    "print": {
                        "sequence_id": "101b",
                        "command": "project_file",
                        "url": "ftp:///cache/signed_test.gcode.3mf",
                    },
                },
                qos=1,
                packet_id=120,
            )
            got_signed_running = False
            while not got_signed_running:
                b0, p_body = _mqtt_read_packet(tls_ok, rx)
                if (b0 >> 4) == 3:
                    qos = (b0 >> 1) & 0x03
                    _, pos = decode_mqtt_utf8(p_body, 0)
                    if qos > 0:
                        pos += 2
                    msg = json.loads(p_body[pos:].decode("utf-8"))
                    if msg.get("print", {}).get("gcode_state") == "RUNNING":
                        got_signed_running = True
            assert len(harness.received_project_files) == 1
            harness.mqtt.received_project_files.clear()
            harness.set_gcode_state("IDLE")

            # Developer Mode ON -> accepts print.project_file and pause/stop controls
            harness.set_developer_mode(True)
            _mqtt_send_publish(
                tls_ok,
                req_topic,
                {
                    "print": {
                        "sequence_id": "102",
                        "command": "project_file",
                        "url": "ftp:///cache/plate_ok.gcode.3mf",
                        "param": "Metadata/plate_1.gcode",
                        "subtask_name": "plate_ok",
                        "auto_bed_leveling": 1,
                        "extrude_cali_flag": 1,
                        "ams_mapping": [0],
                        "ams_mapping2": [{"ams_id": 0, "slot_id": 0}],
                    }
                },
                qos=1,
                packet_id=13,
            )
            got_running_delta = False
            while not got_running_delta:
                b0, p_body = _mqtt_read_packet(tls_ok, rx)
                if (b0 >> 4) == 3:
                    qos = (b0 >> 1) & 0x03
                    _, pos = decode_mqtt_utf8(p_body, 0)
                    if qos > 0:
                        pos += 2
                    msg = json.loads(p_body[pos:].decode("utf-8"))
                    if msg.get("print", {}).get("gcode_state") == "RUNNING":
                        got_running_delta = True

            assert len(harness.received_project_files) == 1
            assert harness.received_project_files[0]["_mqtt_qos"] == 1

            # Pause & Stop
            for pid, cmd_name, target_state in ((14, "pause", "PAUSE"), (15, "stop", "IDLE")):
                _mqtt_send_publish(
                    tls_ok,
                    req_topic,
                    {"print": {"sequence_id": str(100 + pid), "command": cmd_name}},
                    qos=1,
                    packet_id=pid,
                )
                reached = False
                while not reached:
                    b0, p_body = _mqtt_read_packet(tls_ok, rx)
                    if (b0 >> 4) == 3:
                        qos = (b0 >> 1) & 0x03
                        _, pos = decode_mqtt_utf8(p_body, 0)
                        if qos > 0:
                            pos += 2
                        msg = json.loads(p_body[pos:].decode("utf-8"))
                        if msg.get("print", {}).get("gcode_state") == target_state:
                            reached = True

            tls_ok.sendall(b"\xE0\x00")
    harness.clear_hms_faults()


def _rtsp_read_headers(tls_sock: ssl.SSLSocket, buf: bytearray) -> tuple[str, int, bytearray]:
    while b"\r\n\r\n" not in buf:
        chunk = tls_sock.recv(4096)
        if not chunk:
            raise RuntimeError("EOF reading RTSP response headers")
        buf.extend(chunk)
    raw_hdr, rest = bytes(buf).split(b"\r\n\r\n", 1)
    buf = bytearray(rest)
    hdr_text = raw_hdr.decode("utf-8", errors="replace")
    status_code = int(hdr_text.splitlines()[0].split()[1])
    content_len = 0
    for ln in hdr_text.splitlines()[1:]:
        if ln.lower().startswith("content-length:"):
            content_len = int(ln.split(":", 1)[1].strip())
    while len(buf) < content_len:
        chunk = tls_sock.recv(4096)
        if not chunk:
            raise RuntimeError("EOF reading RTSP body")
        buf.extend(chunk)
    del buf[:content_len]
    return hdr_text, status_code, buf


def _self_test_cameras_and_ssdp(harness: MockBambuP2SHarness) -> None:
    assert harness.rtsps is not None and harness.tls6000 is not None and harness.ssdp is not None
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE

    # A) Raw TLS :6000 camera server: wrong password rejected + valid 80-byte auth returns JPEG
    with socket.create_connection(("127.0.0.1", harness.tls6000_port), timeout=5.0) as raw_bad:
        with client_ctx.wrap_socket(raw_bad, server_hostname="127.0.0.1") as tls_bad:
            bad_pkt = struct.pack(
                "<IIII32s32s",
                0x40,
                0x3000,
                0,
                0,
                b"bblp".ljust(32, b"\x00"),
                b"WRONGKEY".ljust(32, b"\x00"),
            )
            tls_bad.sendall(bad_pkt)
            data = tls_bad.recv(64)
            assert data == b"", f"Expected immediate EOF on bad :6000 auth, got {len(data)} bytes"
            assert harness.tls6000.auth_failures == 1

    with socket.create_connection(("127.0.0.1", harness.tls6000_port), timeout=5.0) as raw_ok:
        with client_ctx.wrap_socket(raw_ok, server_hostname="127.0.0.1") as tls_ok:
            good_pkt = struct.pack(
                "<IIII32s32s",
                0x40,
                0x3000,
                0,
                0,
                b"bblp".ljust(32, b"\x00"),
                harness.access_code.encode("ascii").ljust(32, b"\x00"),
            )
            tls_ok.sendall(good_pkt)
            rx6000 = bytearray()
            while len(rx6000) < 16:
                rx6000.extend(tls_ok.recv(4096))
            jpg_len, itrack, flags, reserved = struct.unpack("<IIII", rx6000[:16])
            assert (itrack, flags, reserved) == (0, 1, 0)
            assert jpg_len == len(DEFAULT_TEST_JPEG_BYTES)
            while len(rx6000) < 16 + jpg_len:
                rx6000.extend(tls_ok.recv(4096))
            jpg_frame = bytes(rx6000[16 : 16 + jpg_len])
            info6000 = inspect_jpeg(jpg_frame)
            assert info6000["width"] == 64 and info6000["height"] == 48

    # B) RTSPS :322 server: 401 challenge/bad-auth + pure-stdlib multi-fragment RTP/JPEG capture
    base_uri = f"rtsps://127.0.0.1:{harness.rtsps_port}/streaming/live/1"
    bad_b64 = base64.b64encode(b"bblp:WRONGPASS").decode("ascii")
    good_b64 = base64.b64encode(f"bblp:{harness.access_code}".encode("ascii")).decode("ascii")

    with socket.create_connection(("127.0.0.1", harness.rtsps_port), timeout=5.0) as raw_rtsp:
        raw_rtsp.settimeout(5.0)
        with client_ctx.wrap_socket(raw_rtsp, server_hostname="127.0.0.1") as tls_rtsp:
            rbuf = bytearray()
            # 1. Unauthenticated challenge -> 401
            tls_rtsp.sendall(f"OPTIONS {base_uri} RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode("ascii"))
            _, sc, rbuf = _rtsp_read_headers(tls_rtsp, rbuf)
            assert sc == 401

            # 2. Explicit wrong Basic auth -> 401 & auth_failures incremented
            tls_rtsp.sendall(
                (
                    f"OPTIONS {base_uri} RTSP/1.0\r\n"
                    f"CSeq: 2\r\n"
                    f"Authorization: Basic {bad_b64}\r\n\r\n"
                ).encode("ascii")
            )
            _, sc, rbuf = _rtsp_read_headers(tls_rtsp, rbuf)
            assert sc == 401 and harness.rtsps.auth_failures == 1

            # 3. Valid Basic auth OPTIONS -> DESCRIBE -> SETUP -> PLAY -> multi-fragment RTP/JPEG
            for cseq, verb, extra_hdr in (
                (3, "OPTIONS", ""),
                (4, "DESCRIBE", "Accept: application/sdp\r\n"),
                (
                    5,
                    "SETUP",
                    "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n",
                ),
                (6, "PLAY", "Session: 12345678\r\n"),
            ):
                uri = f"{base_uri}/trackID=0" if verb == "SETUP" else base_uri
                req = (
                    f"{verb} {uri} RTSP/1.0\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Authorization: Basic {good_b64}\r\n"
                    f"{extra_hdr}\r\n"
                )
                tls_rtsp.sendall(req.encode("ascii"))
                _, sc, rbuf = _rtsp_read_headers(tls_rtsp, rbuf)
                assert sc == 200, f"RTSP {verb} failed with status {sc}"

            # Read interleaved RTP packets until marker bit M=1 completes frame 1
            rtp_fragments: list[bytes] = []
            while True:
                while len(rbuf) < 4:
                    rbuf.extend(tls_rtsp.recv(4096))
                assert rbuf[0] == 0x24, f"Expected '$' (0x24) interleaved magic, got {rbuf[0]:#x}"
                ch = rbuf[1]
                pkt_len = struct.unpack(">H", rbuf[2:4])[0]
                while len(rbuf) < 4 + pkt_len:
                    rbuf.extend(tls_rtsp.recv(4096))
                rtp_pkt = bytes(rbuf[4 : 4 + pkt_len])
                del rbuf[: 4 + pkt_len]
                if ch == 0:
                    rtp_fragments.append(rtp_pkt)
                    if rtp_pkt[1] & 0x80:  # RTP Marker bit M=1
                        break

            assert len(rtp_fragments) >= 2, (
                f"Expected multi-fragment RFC 2435 RTP/JPEG (>=2 packets), got {len(rtp_fragments)}"
            )
            reassembled = reassemble_rfc2435_rtp_jpeg(rtp_fragments)
            rtsp_jpg_info = inspect_jpeg(reassembled)
            assert rtsp_jpg_info["width"] == 64 and rtsp_jpg_info["height"] == 48

    # C) Live PyAV interoperability verification when 'av' is installed in resolve_host_python()
    host_py = resolve_host_python()
    av_probe = subprocess.run(
        [host_py, "-c", "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('av') else 1)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10.0,
        check=False,
    )
    if av_probe.returncode == 0:
        pyav_code = (
            "import av\n"
            f"url_ok = 'rtsps://bblp:{harness.access_code}@127.0.0.1:{harness.rtsps_port}/streaming/live/1'\n"
            "opts = {'rtsp_transport': 'tcp', 'tls_verify': '0', 'stimeout': '5000000'}\n"
            "container = av.open(url_ok, options=opts)\n"
            "frame = next(container.decode(video=0))\n"
            "arr = frame.to_ndarray(format='rgb24')\n"
            "container.close()\n"
            "assert arr.shape == (48, 64, 3), f'Unexpected PyAV frame shape: {arr.shape}'\n"
            "assert int(arr.max()) > int(arr.min()) + 50, 'Decoded PyAV frame appears blank'\n"
            f"url_bad = 'rtsps://bblp:WRONG_CODE@127.0.0.1:{harness.rtsps_port}/streaming/live/1'\n"
            "rejected = False\n"
            "try:\n"
            "    av.open(url_bad, options=dict(opts)).close()\n"
            "except Exception:\n"
            "    rejected = True\n"
            "assert rejected, 'PyAV must fail when RTSPS password is wrong'\n"
        )
        av_run = subprocess.run(
            [host_py, "-c", pyav_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15.0,
            check=False,
        )
        assert av_run.returncode == 0, (
            f"PyAV av.open(rtsps://...) self-test failed (rc={av_run.returncode}):\n"
            f"STDOUT: {av_run.stdout}\nSTDERR: {av_run.stderr}"
        )

    # D) UDP SSDP M-SEARCH discovery verification
    msearch = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: 239.255.255.250:{harness.ssdp_port}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 1\r\n"
        "ST: urn:bambulab-com:device:3dprinter:1\r\n\r\n"
    ).encode("utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as usock:
        usock.settimeout(3.0)
        usock.sendto(msearch, ("127.0.0.1", harness.ssdp_port))
        resp_bytes, _ = usock.recvfrom(4096)
        resp_txt = resp_bytes.decode("utf-8", errors="replace")
        assert "HTTP/1.1 200 OK" in resp_txt
        assert f"USN: {harness.serial}" in resp_txt
        assert "Location: 127.0.0.1" in resp_txt
        assert "DevModel.bambu.com: N7" in resp_txt
        assert "DevModel.bambulab.com: N7" in resp_txt


def _self_test_mqtt_stalled_teardown() -> None:
    """Verify stalled pre-TLS and pre-CONNECT MQTT client sockets tear down cleanly with 0 leaked threads."""
    baseline_thread_ids = {t.ident for t in threading.enumerate()}
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE

    stalled_raw: socket.socket | None = None
    stalled_tls_raw: socket.socket | None = None
    stalled_tls: ssl.SSLSocket | None = None
    active_raw: socket.socket | None = None
    active_tls: ssl.SSLSocket | None = None

    h = MockBambuP2SHarness().start()
    try:
        # 1) Raw TCP connection that stalls BEFORE TLS ClientHello
        stalled_raw = socket.create_connection(("127.0.0.1", h.mqtt_port), timeout=5.0)
        # 2) TLS connection that sends partial 3-byte CONNECT frame and stalls pre-CONNECT
        stalled_tls_raw = socket.create_connection(("127.0.0.1", h.mqtt_port), timeout=5.0)
        stalled_tls = client_ctx.wrap_socket(stalled_tls_raw, server_hostname="127.0.0.1")
        stalled_tls.sendall(b"\x10\x20\x00")
        # 3) Fully authenticated MQTT client session
        active_raw = socket.create_connection(("127.0.0.1", h.mqtt_port), timeout=5.0)
        active_tls = client_ctx.wrap_socket(active_raw, server_hostname="127.0.0.1")
        active_tls.sendall(_mqtt_build_connect("e2e-active", "bblp", h.access_code))
        _mqtt_read_packet(active_tls, bytearray())

        time.sleep(0.05)
        t0 = time.monotonic()
        h.stop()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.2, f"MockBambuP2SHarness.stop() stalled for {elapsed:.2f}s"

        leaked = [
            t.name
            for t in threading.enumerate()
            if t.ident not in baseline_thread_ids and t.is_alive()
        ]
        assert not leaked, f"Leaked background threads after harness.stop() with stalled clients: {leaked}"
    finally:
        h.stop()
        for s in (stalled_tls, stalled_tls_raw, stalled_raw, active_tls, active_raw):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


def _triangle_area_and_unit_normal(
    v0: tuple[float, float, float],
    v1: tuple[float, float, float],
    v2: tuple[float, float, float],
) -> tuple[float, tuple[float, float, float]]:
    ux, uy, uz = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    vx, vy, vz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag <= 1e-12:
        return 0.0, (0.0, 0.0, 0.0)
    return 0.5 * mag, (nx / mag, ny / mag, nz / mag)


def _assert_gcode_3mf_forensic_plausibility(g3mf_path: Path, expected_vol_mm3: float) -> None:
    mesh_tris = read_mesh_triangles(g3mf_path)
    vol_mm3, is_man = compute_mesh_signed_volume_and_manifold(mesh_tris)
    assert is_man is True, f"Embedded 3D/3dmodel.model is not 2-manifold in {g3mf_path}"
    assert abs(vol_mm3 - expected_vol_mm3) < 1.0, (
        f"Embedded 3MF volume {vol_mm3:.2f} != expected {expected_vol_mm3:.2f}"
    )

    with zipfile.ZipFile(g3mf_path, "r") as zf:
        sinfo_root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        proj_cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))

    density = float(proj_cfg["filament_density"][0])
    plate_el = sinfo_root.find(".//plate")
    assert plate_el is not None
    meta_map = {
        m.attrib["key"]: m.attrib.get("value", "")
        for m in plate_el.findall("metadata")
        if "key" in m.attrib
    }
    fil_el = plate_el.find("filament")
    assert fil_el is not None
    used_m = float(fil_el.attrib["used_m"])
    weight_raw = meta_map.get("weight", "").strip()
    weight_g = float(weight_raw) if weight_raw else (used_m * 2.405281875 * 1.24)
    pred_s = int(meta_map["prediction"])

    solid_mass_g = (vol_mm3 / 1000.0) * density
    mass_ratio = weight_g / solid_mass_g
    assert 0.25 <= mass_ratio <= 1.10, (
        f"Forensic weight/solid-mass ratio {mass_ratio:.3f} outside [0.25, 1.10] "
        f"(weight_g={weight_g}, solid_mass_g={solid_mass_g})"
    )
    throughput_g_per_h = weight_g / (pred_s / 3600.0)
    assert 2.0 <= throughput_g_per_h <= 60.0, (
        f"Forensic throughput {throughput_g_per_h:.2f} g/h outside [2.0, 60.0]"
    )


def _self_test_helpers() -> None:
    host_py = resolve_host_python()
    assert not host_py.startswith("/opt/pipx/venvs/pytest"), (
        f"resolve_host_python() must never return pipx pytest python, got {host_py}"
    )
    assert os.path.isfile(host_py) and os.access(host_py, os.X_OK)

    vol, manifold = compute_mesh_signed_volume_and_manifold(
        make_axis_aligned_box_triangles(20.0, 15.0, 10.0)
    )
    assert manifold is True and abs(vol - 3000.0) < 1e-3

    with tempfile.TemporaryDirectory(prefix="bambu_e2e_selftest_") as tmp:
        tdir = Path(tmp)
        assert write_binary_stl_box(tdir / "box.stl").stat().st_size == 84 + 12 * 50
        assert "endsolid" in write_ascii_stl_box(tdir / "ascii.stl").read_text(encoding="utf-8")
        assert write_non_manifold_open_box_stl(tdir / "open.stl").stat().st_size == 84 + 11 * 50
        assert write_inverted_normals_box_stl(tdir / "inv.stl").stat().st_size == 84 + 12 * 50
        assert write_degenerate_stl(tdir / "deg.stl", mode="collinear").is_file()
        assert write_floating_two_islands_stl(tdir / "islands.stl").stat().st_size == 84 + 24 * 50

        # Strict 2-manifold, volume, z_min==0.0 & overhang/fin geometry audit on multi-cell STL builders
        ledge_path = write_overhang_ledge_stl(tdir / "ledge.stl")
        ledge_tris = read_binary_stl_triangles(ledge_path)
        ledge_vol, ledge_manifold = compute_mesh_signed_volume_and_manifold(ledge_tris)
        assert ledge_manifold is True, "write_overhang_ledge_stl must be strict 2-manifold"
        assert abs(ledge_vol - 7440.0) < 1e-2, f"Expected ledge volume 7440.0, got {ledge_vol}"
        assert abs(min(pt[2] for tri in ledge_tris for pt in tri)) < 1e-6
        overhang_down_area = 0.0
        for tri in ledge_tris:
            area, (_, _, nz) = _triangle_area_and_unit_normal(*tri)
            if min(pt[2] for pt in tri) > 0.1 and nz < -0.99:
                overhang_down_area += area
        assert abs(overhang_down_area - 480.0) < 1e-2, (
            f"Expected 480.0 mm^2 horizontal -Z overhang underside face, got {overhang_down_area}"
        )

        thin_path = write_thin_wall_stl(tdir / "thin.stl", thickness_mm=0.5)
        thin_tris = read_binary_stl_triangles(thin_path)
        thin_vol, thin_manifold = compute_mesh_signed_volume_and_manifold(thin_tris)
        assert thin_manifold is True, "write_thin_wall_stl must be strict 2-manifold"
        assert abs(thin_vol - 744.0) < 1e-2, f"Expected thin wall volume 744.0, got {thin_vol}"
        assert abs(min(pt[2] for tri in thin_tris for pt in tri)) < 1e-6
        fin_neg_y: set[float] = set()
        fin_pos_y: set[float] = set()
        for tri in thin_tris:
            _, (_, ny, _) = _triangle_area_and_unit_normal(*tri)
            if max(pt[2] for pt in tri) > 2.5:
                if ny < -0.99:
                    fin_neg_y.add(round(tri[0][1], 4))
                elif ny > 0.99:
                    fin_pos_y.add(round(tri[0][1], 4))
        assert fin_neg_y == {5.75} and fin_pos_y == {6.25}, (
            f"Expected opposing 0.50mm fin walls at y=5.75 & y=6.25, got {fin_neg_y} vs {fin_pos_y}"
        )

        assert write_wavefront_obj_box(tdir / "box.obj").is_file()
        assert write_ply_box(tdir / "box.ply").is_file()
        assert write_openscad_box(tdir / "box.scad").is_file()

        glb_p = write_meter_scale_glb_box(tdir / "part.glb", missing_triangles=1, tilt_deg=15.0)
        glb_raw = glb_p.read_bytes()
        magic, ver, total_len = struct.unpack("<III", glb_raw[:12])
        assert magic == 0x46546C67 and ver == 2 and total_len == len(glb_raw)

        ov_3mf = write_overlapping_assembly_3mf(tdir / "overlap.3mf")
        mc_3mf = write_multicolor_3mf(tdir / "multi.3mf", extruders=(1, 2))
        for archive in (ov_3mf, mc_3mf):
            with zipfile.ZipFile(archive, "r") as zf:
                assert zf.testzip() is None
                assert "3D/3dmodel.model" in zf.namelist()

        png_path = tdir / "preview.png"
        write_synthetic_png(png_path, width=512, height=512)
        png_meta = inspect_png(png_path)
        assert png_meta["width"] == 512 and png_meta["height"] == 512
        assert png_meta["is_non_blank"] is True

        # Verify default build_synthetic_gcode_3mf forensic mass & flow plausibility (4000 mm^3)
        clean_g3mf = build_synthetic_gcode_3mf(tdir / "clean_default.gcode.3mf")
        _assert_gcode_3mf_forensic_plausibility(Path(clean_g3mf["gcode_3mf_path"]), 4000.0)

        g3mf_info = build_synthetic_gcode_3mf(
            tdir / "test_0208.gcode.3mf",
            double_quotes_xml=True,
            empty_weight=True,
            include_plate_png=True,
        )
        _assert_gcode_3mf_forensic_plausibility(Path(g3mf_info["gcode_3mf_path"]), 4000.0)
        with zipfile.ZipFile(g3mf_info["gcode_3mf_path"], "r") as zf:
            assert zf.testzip() is None
            assert "Metadata/plate_1.gcode" in zf.namelist()
            assert "Metadata/plate_1.png" in zf.namelist()

        # Verify CLI shims execute cleanly under resolve_host_python() and scale mass to input STL!
        bin_dir = tdir / "bin"
        slicer_log = tdir / "slicer_log.json"
        shim = create_bambu_studio_cli_shim(
            bin_dir,
            double_quotes_xml=True,
            empty_weight=False,
            include_plate_png=False,
            log_file=slicer_log,
        )
        large_box_stl = write_binary_stl_box(tdir / "large_60x50x30.stl", sx=60.0, sy=50.0, sz=30.0)
        out_slice = tdir / "shim_out"
        for in_mesh, exp_vol, out_name in (
            (ledge_path, 7440.0, "ledge_sliced.gcode.3mf"),
            (thin_path, 744.0, "thin_sliced.gcode.3mf"),
            (large_box_stl, 90000.0, "large_sliced.gcode.3mf"),
        ):
            proc = subprocess.run(
                [
                    str(shim),
                    "--slice",
                    "0",
                    "--outputdir",
                    str(out_slice),
                    "--export-3mf",
                    out_name,
                    str(in_mesh),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15.0,
                check=False,
            )
            assert proc.returncode == 0, f"CLI shim failed: {proc.stderr}"
            _assert_gcode_3mf_forensic_plausibility(out_slice / out_name, exp_vol)
        assert (out_slice / "result.json").is_file()
        assert slicer_log.is_file()

        blender_shim = create_blender_cli_shim(bin_dir)
        b_ver = subprocess.run(
            [str(blender_shim), "--version"],
            stdout=subprocess.PIPE,
            text=True,
            timeout=10.0,
            check=False,
        )
        assert b_ver.returncode == 0 and "Blender 4." in b_ver.stdout

        gdrive_shim = create_gdrive_cli_shim(bin_dir)
        g_up = subprocess.run(
            [str(gdrive_shim), "files", "upload", "part.gcode.3mf"],
            stdout=subprocess.PIPE,
            text=True,
            timeout=10.0,
            check=False,
        )
        assert g_up.returncode == 0 and "1BambuDriveMockId" in g_up.stdout

        assert_no_secret_leak({"msg": "[REDACTED]"}, ["A7K9P2Q4", "brg_secret_token"])
        PluginRootSnapshot.capture().assert_no_runtime_pollution()


def _self_test_mcp_stdio_client() -> None:
    """Verify McpStdioClient startup-timeout process cleanup and interleaved string-ID server pings."""
    with tempfile.TemporaryDirectory(prefix="bambu_e2e_mcp_selftest_") as tmp:
        tdir = Path(tmp)
        data_dir = tdir / "plugin_data"
        data_dir.mkdir(parents=True, exist_ok=True)

        # 1) Hung initialize server (even ignoring SIGTERM) MUST NOT leak an orphan child process!
        pid_file = tdir / "hung_server.pid"
        hung_script = tdir / "hung_mcp_server.py"
        hung_script.write_text(
            "import os, pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
            "sys.stdout.flush()\n"
            "time.sleep(60.0)\n",
            encoding="utf-8",
        )
        timed_out = False
        try:
            with McpStdioClient(
                data_dir=data_dir,
                script_path=hung_script,
                startup_timeout=0.35,
            ):
                pass
        except TimeoutError:
            timed_out = True
        assert timed_out, "Expected TimeoutError when MCP server hangs during initialize"
        assert pid_file.is_file(), "Hung dummy MCP server never wrote its PID file"
        hung_pid = int(pid_file.read_text(encoding="utf-8").strip())
        pid_alive = True
        try:
            os.kill(hung_pid, 0)
        except ProcessLookupError:
            pid_alive = False
        except PermissionError:
            pid_alive = True
        assert not pid_alive, f"Orphan child MCP server PID {hung_pid} leaked after startup timeout!"

        # 2) Interleaved notifications + string-ID server 'ping' + colliding int-ID server 'ping'
        ping_script = tdir / "interleaved_ping_mcp_server.py"
        ping_script.write_text(
            "import json, sys\n"
            "def send(obj):\n"
            "    sys.stdout.write(json.dumps(obj, separators=(',', ':')) + '\\n')\n"
            "    sys.stdout.flush()\n"
            "for raw in sys.stdin:\n"
            "    s = raw.strip()\n"
            "    if not s:\n"
            "        continue\n"
            "    msg = json.loads(s)\n"
            "    m = msg.get('method')\n"
            "    if m == 'initialize':\n"
            "        send({'jsonrpc': '2.0', 'id': msg['id'], 'result': {"
            "'protocolVersion': '2025-03-26', 'capabilities': {}, "
            "'serverInfo': {'name': 'mock', 'version': '1.0'}}})\n"
            "    elif m == 'tools/list':\n"
            "        req_id = msg['id']\n"
            "        send({'jsonrpc': '2.0', 'method': 'notifications/message', 'params': {'data': 'n1'}})\n"
            "        send({'jsonrpc': '2.0', 'id': 'srv-ping-1', 'method': 'ping', 'params': {}})\n"
            "        pong1 = json.loads(sys.stdin.readline().strip())\n"
            "        assert pong1.get('id') == 'srv-ping-1' and 'result' in pong1\n"
            "        send({'jsonrpc': '2.0', 'id': req_id, 'method': 'ping', 'params': {}})\n"
            "        pong2 = json.loads(sys.stdin.readline().strip())\n"
            "        assert pong2.get('id') == req_id and 'result' in pong2\n"
            "        send({'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': [{'name': 'bambu_setup_environment'}]}})\n",
            encoding="utf-8",
        )
        with McpStdioClient(data_dir=data_dir, script_path=ping_script, startup_timeout=5.0) as client:
            tools = client.list_tools(timeout=5.0)
            assert len(tools) == 1 and tools[0]["name"] == "bambu_setup_environment"
            assert [r["id"] for r in client.server_requests] == ["srv-ping-1", 2]
            assert len(client.notifications) == 1


def _self_test_ast_scanner() -> None:
    """Verify run_ast_suite_audit passes on live tests/e2e and catches all anti-cheat bypasses."""
    live_violations = run_ast_suite_audit()
    assert not live_violations, f"Live tests/e2e AST audit failed: {live_violations}"

    bad_cases: list[tuple[str, str]] = [
        (
            "test_sys_path_insert.py",
            "import sys\nsys.path.insert(0, '/home/antigravity/plugins/bambu-lab/scripts/bambu_runtime')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_sys_path_append.py",
            "import sys\nsys.path.append('/home/antigravity/plugins/bambu-lab')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_from_importlib_alias.py",
            "from importlib import import_module\nimport_module('bambu_runtime')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_importlib_kwarg.py",
            "import importlib\nimportlib.import_module(name='bambu_mcp_server')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_dynamic_third_party.py",
            "from importlib import import_module as im\nim('trimesh')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_dunder_import_pil.py",
            "__import__('PIL')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_spec_from_file.py",
            "from importlib.util import spec_from_file_location\n"
            "spec_from_file_location('m', '/home/antigravity/plugins/bambu-lab/scripts/pre_print_safety_hook.py')\n"
            "def test_x():\n    x = 1\n    assert x == 1\n",
        ),
        (
            "test_conditional_skip.py",
            "import pathlib, pytest\n"
            "def test_cond():\n"
            "    p = pathlib.Path('/nonexistent')\n"
            "    if not p.exists():\n"
            "        pytest.skip('missing')\n"
            "    assert p.is_file()\n",
        ),
        (
            "test_decorator_skip.py",
            "import pytest\n"
            "@pytest.mark.skip(reason='not implemented')\n"
            "def test_dec():\n    x = 2\n    assert x == 2\n",
        ),
        (
            "test_class_decorator_skipif.py",
            "import pytest\n"
            "@pytest.mark.skipif(True, reason='skip class')\n"
            "class TestSkipped:\n"
            "    def test_m(self):\n        x = 3\n        assert x == 3\n",
        ),
        (
            "test_tautology_tuple.py",
            "def test_tup():\n    assert (1, 2)\n",
        ),
        (
            "test_tautology_eq.py",
            "def test_eq():\n    assert 1 == 1\n    assert 'a' == 'a'\n",
        ),
    ]

    with tempfile.TemporaryDirectory(prefix="bambu_e2e_ast_selftest_") as tmp:
        fake_ws = Path(tmp)
        fake_e2e = fake_ws / "tests" / "e2e"
        fake_t1 = fake_e2e / "tier1_features"
        fake_t1.mkdir(parents=True, exist_ok=True)

        # Clean test file must yield 0 violations
        clean_file = fake_t1 / "test_clean.py"
        clean_file.write_text(
            "import json\n"
            "def test_valid():\n"
            "    data = json.loads('{\"ok\": true}')\n"
            "    assert data['ok'] is True\n",
            encoding="utf-8",
        )
        assert run_ast_suite_audit(e2e_root=fake_e2e, workspace_root=fake_ws) == []
        clean_file.unlink()

        for fname, code in bad_cases:
            fpath = fake_t1 / fname
            fpath.write_text(code, encoding="utf-8")
            errs = run_ast_suite_audit(e2e_root=fake_e2e, workspace_root=fake_ws)
            assert errs, f"AST scanner FAILED to catch anti-cheat case {fname}!\nCode:\n{code}"
            fpath.unlink()


def run_harness_self_test() -> None:
    """Execute end-to-end live loopback self-tests of MockBambuP2SHarness and helpers.py."""
    print("[SELF-TEST] Starting MockBambuP2SHarness live loopback protocol verification...")
    with MockBambuP2SHarness() as harness:
        print(
            f"[SELF-TEST] Bound ephemeral ports: FTPS={harness.ftps_port}, "
            f"MQTT={harness.mqtt_port}, RTSPS={harness.rtsps_port}, "
            f"TLS6000={harness.tls6000_port}, SSDP={harness.ssdp_port}"
        )
        _self_test_ftps(harness)
        print(
            "[SELF-TEST] Implicit FTPS (:990-style, 300KB multi-STOR TLS 1.3 reuse 522/226, no-unwrap): PASS"
        )
        _self_test_mqtt(harness)
        print("[SELF-TEST] TLS MQTT 3.1.1 (:8883-style, auth, pushall+delta, DevMode+sign, HMS): PASS")
        _self_test_cameras_and_ssdp(harness)
        print("[SELF-TEST] RTSPS (:322 RTP/JPEG + PyAV), TLS (:6000 binary), & UDP SSDP: PASS")
    _self_test_mqtt_stalled_teardown()
    print("[SELF-TEST] Stalled pre-TLS / pre-CONNECT MQTT socket teardown (0 thread leaks): PASS")
    _self_test_helpers()
    print("[SELF-TEST] Pure-stdlib 3D 2-manifold geometry, plausible .gcode.3mf & CLI shims: PASS")
    _self_test_mcp_stdio_client()
    print("[SELF-TEST] McpStdioClient startup timeout cleanup & string-ID server ping interleaving: PASS")
    _self_test_ast_scanner()
    print("[SELF-TEST] Hardened AST anti-cheat, dynamic-import, pytest.skip & tautology scanner: PASS")


# ---------------------------------------------------------------------------
# 3. Suite Collection & Coverage Matrix Validator (--validate-suite)
# ---------------------------------------------------------------------------


def _collect_tier_items() -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    pytest_cmd = resolve_pytest_command()
    tier_paths = [str(TIER_DIRS[k]) for k in ("1", "2", "3", "4")]

    with tempfile.NamedTemporaryFile(
        prefix="bambu_e2e_collect_", suffix=".json", delete=False
    ) as tf:
        collect_json_path = Path(tf.name)

    try:
        env = dict(os.environ)
        env["BAMBU_E2E_COLLECT_JSON"] = str(collect_json_path)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [*pytest_cmd, "--collect-only", "--strict-markers", "-q", *tier_paths],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(WORKSPACE_ROOT),
            env=env,
            timeout=60.0,
            check=False,
        )
        # Pytest exit code 0 = collected tests; exit code 5 = 0 tests collected (no syntax/import error)
        if proc.returncode not in (0, 5):
            errors.append(
                f"pytest --collect-only failed with exit code {proc.returncode}:\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
            return [], errors

        raw_txt = collect_json_path.read_text(encoding="utf-8").strip()
        items: list[dict[str, Any]] = json.loads(raw_txt) if raw_txt else []
        return items, errors
    finally:
        try:
            collect_json_path.unlink(missing_ok=True)
        except OSError:
            pass


def run_validate_suite() -> int:
    """Run AST anti-cheat audit, live harness self-test, and tier/feature coverage matrix check."""
    print("=" * 78)
    print("BAMBU LAB OPAQUE-BOX E2E SUITE VALIDATOR (--validate-suite)")
    print("=" * 78)

    # 1. Static AST audit
    ast_errors = run_ast_suite_audit()
    if ast_errors:
        print(f"[FAIL] Static AST audit found {len(ast_errors)} violation(s):")
        for err in ast_errors:
            print(f"  - {err}")
        return 1
    print("[PASS] Static AST audit: 0 bambu_runtime imports, 0 3rd-party imports, 0 vacuous tests.")

    # 2. Live loopback protocol harness self-test
    try:
        run_harness_self_test()
    except Exception as exc:
        print(f"[FAIL] Harness live protocol self-test failed: {exc}")
        return 1

    # 3. Pytest collection & marker histogram audit
    items, collect_errors = _collect_tier_items()
    if collect_errors:
        for err in collect_errors:
            print(f"[FAIL] {err}")
        return 1

    seen_nodeids: set[str] = set()
    duplicate_nodeids: list[str] = []
    marker_errors: list[str] = []

    tier_totals: dict[str, int] = {"tier1": 0, "tier2": 0, "tier3": 0, "tier4": 0}
    feature_by_tier: dict[str, dict[str, int]] = {
        feat: {"tier1": 0, "tier2": 0, "tier3": 0, "tier4": 0} for feat in ALL_FEATURES
    }
    valid_feature_set = set(ALL_FEATURES)

    dir_to_expected_tier = {
        "tier1_features": "tier1",
        "tier2_boundaries": "tier2",
        "tier3_combinations": "tier3",
        "tier4_workflows": "tier4",
    }

    for rec in items:
        nodeid = str(rec.get("nodeid", ""))
        fpath = str(rec.get("path", ""))
        tiers = list(rec.get("tiers", []))
        feats = list(rec.get("features", []))

        if nodeid in seen_nodeids:
            duplicate_nodeids.append(nodeid)
        seen_nodeids.add(nodeid)

        expected_tier: str | None = None
        for dname, tmark in dir_to_expected_tier.items():
            if f"/{dname}/" in fpath or f"/{dname}/" in f"/{nodeid}":
                expected_tier = tmark
                break

        if len(tiers) != 1 or (expected_tier is not None and tiers[0] != expected_tier):
            marker_errors.append(
                f"{nodeid}: expected marker @pytest.mark.{expected_tier}, found tiers={tiers}"
            )
            continue

        t_key = tiers[0]
        tier_totals[t_key] += 1

        if not feats:
            marker_errors.append(f"{nodeid}: missing @pytest.mark.feature('F1'..'F16') marker")
            continue

        for fk in feats:
            if fk not in valid_feature_set:
                marker_errors.append(f"{nodeid}: invalid feature ID {fk!r} (expected F1..F16)")
            else:
                feature_by_tier[fk][t_key] += 1

    print("\nFeature / Tier Coverage Matrix:")
    print("-" * 68)
    print(f"{'Feature':<10} | {'Tier 1 (>=5)':>13} | {'Tier 2 (>=5)':>13} | {'Tier 3':>8} | {'Tier 4':>8} | {'Touchpts':>8}")
    print("-" * 68)
    for feat in ALL_FEATURES:
        row = feature_by_tier[feat]
        tp = row["tier1"] + row["tier2"] + row["tier3"] + row["tier4"]
        print(
            f"{feat:<10} | {row['tier1']:>13} | {row['tier2']:>13} | "
            f"{row['tier3']:>8} | {row['tier4']:>8} | {tp:>8}"
        )
    print("-" * 68)
    total_unique = len(seen_nodeids)
    print(
        f"{'TOTAL':<10} | {tier_totals['tier1']:>13} | {tier_totals['tier2']:>13} | "
        f"{tier_totals['tier3']:>8} | {tier_totals['tier4']:>8} | {total_unique:>8}"
    )
    print("-" * 68)

    threshold_failures: list[str] = []
    if duplicate_nodeids:
        threshold_failures.append(f"Duplicate pytest node IDs: {duplicate_nodeids}")
    threshold_failures.extend(marker_errors)

    if tier_totals["tier1"] < 80:
        threshold_failures.append(f"Tier 1 total {tier_totals['tier1']} < 80 minimum")
    if tier_totals["tier2"] < 80:
        threshold_failures.append(f"Tier 2 total {tier_totals['tier2']} < 80 minimum")
    if tier_totals["tier3"] < 16:
        threshold_failures.append(f"Tier 3 total {tier_totals['tier3']} < 16 minimum")
    if tier_totals["tier4"] < 8:
        threshold_failures.append(f"Tier 4 total {tier_totals['tier4']} < 8 minimum")
    if total_unique < 184:
        threshold_failures.append(f"Total distinct E2E tests {total_unique} < 184 minimum")

    low_t1 = [f for f in ALL_FEATURES if feature_by_tier[f]["tier1"] < 5]
    if low_t1:
        threshold_failures.append(
            "Tier 1 per-feature minimum (< 5) unmet for: "
            + ", ".join(f"{f}={feature_by_tier[f]['tier1']}" for f in low_t1)
        )
    low_t2 = [f for f in ALL_FEATURES if feature_by_tier[f]["tier2"] < 5]
    if low_t2:
        threshold_failures.append(
            "Tier 2 per-feature minimum (< 5) unmet for: "
            + ", ".join(f"{f}={feature_by_tier[f]['tier2']}" for f in low_t2)
        )

    if threshold_failures:
        print(f"\n[FAIL] Suite coverage threshold check ({total_unique}/184 tests collected):")
        for msg in threshold_failures:
            print(f"  - {msg}")
        return 1

    print(f"\n[PASS] All E2E suite validation checks passed ({total_unique} distinct tests)!")
    return 0


# ---------------------------------------------------------------------------
# 4. Standard Tier Execution Mode (--tier {1,2,3,4,all})
# ---------------------------------------------------------------------------


def run_selected_tiers(tier: str, passthrough_args: list[str]) -> int:
    pytest_cmd = resolve_pytest_command()
    if tier == "all":
        targets = [str(TIER_DIRS[k]) for k in ("1", "2", "3", "4")]
        tier5_dir = E2E_ROOT / "tier5_adversarial"
        if tier5_dir.is_dir() and any(tier5_dir.glob("test_*.py")):
            targets.append(str(tier5_dir))
    else:
        targets = [str(TIER_DIRS[tier])]

    cmd = [*pytest_cmd, "--strict-markers", "-v", *targets, *passthrough_args]
    print(f"[RUN_E2E] Executing: {' '.join(cmd)}")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(cmd, cwd=str(WORKSPACE_ROOT), env=env, check=False)
    if proc.returncode == 5:
        print("[RUN_E2E] ERROR: 0 tests collected (pytest exit code 5). Failing gate!", file=sys.stderr)
        return 1
    return 0 if proc.returncode == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Canonical Opaque-Box E2E Test Suite Runner for Bambu Lab Plugin"
    )
    parser.add_argument(
        "--tier",
        choices=("1", "2", "3", "4", "all"),
        default="all",
        help="Select E2E tier to execute (default: all)",
    )
    parser.add_argument(
        "--self-test-harness",
        action="store_true",
        help="Run live loopback protocol self-tests of MockBambuP2SHarness and helpers.py",
    )
    parser.add_argument(
        "--validate-suite",
        action="store_true",
        help="Run static AST audit, live harness self-test, and tier/feature coverage checks",
    )
    args, extra = parser.parse_known_args(argv)

    if args.self_test_harness:
        run_harness_self_test()
        return 0
    if args.validate_suite:
        return run_validate_suite()
    return run_selected_tiers(args.tier, extra)


if __name__ == "__main__":
    sys.exit(main())
