"""Shared pure-stdlib opaque-box test utilities for Bambu Lab E2E Tiers 1–4.

STRICT INVARIANTS:
- Zero ``bambu_runtime`` or internal plugin imports.
- Zero third-party Python package imports (100% Python 3.12 stdlib so this module loads
  identically under ``/opt/pipx/venvs/pytest/bin/python`` and ``/opt/pyenv/shims/python3``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET
import zipfile
import zlib

# ---------------------------------------------------------------------------
# Canonical Workspace & Public Plugin Entrypoint Paths
# ---------------------------------------------------------------------------

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = WORKSPACE_ROOT / "plugins" / "bambu-lab"
PLUGINS_JSON_PATH = WORKSPACE_ROOT / ".agents" / "plugins.json"

PLUGIN_JSON_PATH = PLUGIN_ROOT / "plugin.json"
MCP_CONFIG_PATH = PLUGIN_ROOT / "mcp_config.json"
HOOKS_JSON_PATH = PLUGIN_ROOT / "hooks.json"
LOGO_SVG_PATH = PLUGIN_ROOT / "assets" / "logo.svg"
AGENTS_MD_PATH = PLUGIN_ROOT / "rules" / "AGENTS.md"

MCP_SERVER_SCRIPT = PLUGIN_ROOT / "scripts" / "bambu_mcp_server.py"
SAFETY_HOOK_SCRIPT = PLUGIN_ROOT / "scripts" / "pre_print_safety_hook.py"
INSTALL_GLOBAL_SCRIPT = PLUGIN_ROOT / "scripts" / "install_global.sh"
LOCAL_BRIDGE_SCRIPT = (
    PLUGIN_ROOT / "skills" / "bambu-printer-connect" / "scripts" / "bambu_local_bridge.py"
)
PROFILES_BBL_DIR = (
    PLUGIN_ROOT / "skills" / "bambu-dfm-and-slicing" / "resources" / "profiles" / "BBL"
)

CANONICAL_14_TOOLS: tuple[str, ...] = (
    "bambu_setup_environment",
    "bambu_configure_printer",
    "bambu_discover_printers",
    "bambu_get_printer_state",
    "bambu_capture_camera_snapshot",
    "bambu_generate_parametric_cad",
    "bambu_blender_headless_build",
    "bambu_ingest_and_verify_model",
    "bambu_auto_slice_and_audit",
    "bambu_render_ui_preview",
    "bambu_start_print",
    "bambu_control_print",
    "bambu_export_offline_3mf",
    "bambu_record_print_outcome",
)

CANONICAL_10_PRINTABILITY_CHECK_IDS: tuple[str, ...] = (
    "non_empty_clean",
    "manifold_watertight",
    "positive_volume",
    "unit_scale_sanity",
    "build_envelope_fit",
    "bed_adhesion_stability",
    "overhang_and_bridges",
    "min_wall_thickness",
    "assembly_clearance",
    "multicolor_3mf_extruders",
)

CANONICAL_8_PART_INTENTS: tuple[str, ...] = (
    "draft",
    "standard",
    "structural",
    "fine_detail",
    "flexible_tpu",
    "high_temp_engineering",
    "watertight_container",
    "multi_color_batch",
)


# ---------------------------------------------------------------------------
# Host Python Resolver (Avoids /opt/pipx/venvs/pytest/bin/python Split)
# ---------------------------------------------------------------------------


def resolve_host_python() -> str:
    """Resolve the host/project Python 3 interpreter for launching plugin subprocesses.

    NEVER returns ``/opt/pipx/venvs/pytest/bin/python`` (which is ``sys.executable`` when
    running under pipx ``pytest`` and intentionally lacks project runtime libraries).
    """
    override = os.environ.get("BAMBU_E2E_PYTHON", "").strip()
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override

    venv_py = WORKSPACE_ROOT / ".venv" / "bin" / "python3"
    if venv_py.is_file() and os.access(venv_py, os.X_OK):
        return str(venv_py)

    which_py = shutil.which("python3")
    if which_py and not which_py.startswith("/opt/pipx/venvs/"):
        return which_py

    pyenv_shim = "/opt/pyenv/shims/python3"
    if os.path.isfile(pyenv_shim) and os.access(pyenv_shim, os.X_OK):
        return pyenv_shim

    return "/usr/bin/python3"


def allocate_ephemeral_tcp_port() -> int:
    """Allocate an available ephemeral loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_subprocess_env(
    data_dir: str | Path | None = None,
    env_overrides: dict[str, str] | None = None,
    include_plugin_data_env: bool = True,
) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if data_dir is not None and include_plugin_data_env:
        env["PLUGIN_DATA"] = str(data_dir)
    env["PLUGIN_ROOT"] = str(PLUGIN_ROOT)
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = str(v)
    return env


# ---------------------------------------------------------------------------
# Deterministic --cli Subprocess Tool Runner
# ---------------------------------------------------------------------------


@dataclass
class CliResult:
    """Structured result from ``bambu_mcp_server.py --cli <tool_name>``."""

    tool_name: str
    returncode: int
    stdout: str
    stderr: str
    payload: dict[str, Any] | None

    @property
    def ok(self) -> bool:
        return bool(isinstance(self.payload, dict) and self.payload.get("ok") is True)

    @property
    def result(self) -> dict[str, Any]:
        if not isinstance(self.payload, dict) or not isinstance(self.payload.get("result"), dict):
            raise AssertionError(
                f"CLI tool {self.tool_name!r} did not return a dict result "
                f"(rc={self.returncode}, stdout={self.stdout!r}, stderr={self.stderr!r})"
            )
        return self.payload["result"]


def run_cli_tool(
    tool_name: str,
    args_dict: dict[str, Any] | None = None,
    data_dir: str | Path | None = None,
    *,
    env_overrides: dict[str, str] | None = None,
    timeout: float = 90.0,
    script_path: str | Path | None = None,
    pass_data_dir_flag: bool = True,
    include_plugin_data_env: bool = True,
    raw_args_json: str | None = None,
) -> CliResult:
    """Execute ``bambu_mcp_server.py --cli <tool_name> --args-json '<json>'`` via subprocess."""
    target_script = Path(script_path) if script_path is not None else MCP_SERVER_SCRIPT
    assert target_script.is_file(), f"Missing MCP server entrypoint: {target_script}"

    args_json_str = (
        raw_args_json
        if raw_args_json is not None
        else json.dumps(args_dict or {}, separators=(",", ":"))
    )

    cmd = [resolve_host_python(), str(target_script)]
    if data_dir is not None and pass_data_dir_flag:
        cmd.extend(["--data-dir", str(data_dir)])
    cmd.extend(["--cli", tool_name, "--args-json", args_json_str])

    env = _build_subprocess_env(
        data_dir=data_dir,
        env_overrides=env_overrides,
        include_plugin_data_env=include_plugin_data_env,
    )
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(WORKSPACE_ROOT),
        timeout=timeout,
        check=False,
    )

    parsed: dict[str, Any] | None = None
    stripped = proc.stdout.strip()
    if stripped:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            parsed = None

    return CliResult(
        tool_name=tool_name,
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        payload=parsed,
    )


def assert_cli_ok(cli_res: CliResult, expected_tool: str | None = None) -> dict[str, Any]:
    """Assert exit code 0, ``ok == True``, zero tracebacks, and return ``payload['result']``."""
    assert "Traceback (most recent call last):" not in cli_res.stdout, (
        f"Raw Python traceback leaked to stdout for {cli_res.tool_name}: {cli_res.stdout}"
    )
    assert cli_res.returncode == 0, (
        f"Expected exit 0 for {cli_res.tool_name}, got rc={cli_res.returncode}\n"
        f"STDOUT: {cli_res.stdout}\nSTDERR: {cli_res.stderr}"
    )
    assert isinstance(cli_res.payload, dict), (
        f"Expected single JSON object on stdout for {cli_res.tool_name}, got: {cli_res.stdout!r}"
    )
    assert cli_res.payload.get("ok") is True, (
        f"Expected ok=True for {cli_res.tool_name}, got payload={cli_res.payload}"
    )
    tool_expected = expected_tool or cli_res.tool_name
    assert cli_res.payload.get("tool") == tool_expected, (
        f"Expected tool={tool_expected!r}, got {cli_res.payload.get('tool')!r}"
    )
    res = cli_res.payload.get("result")
    assert isinstance(res, dict), f"Expected dict 'result', got {type(res).__name__}"
    return res


def assert_cli_error(
    cli_res: CliResult,
    expected_exit: int = 2,
    expected_code_substr: str | None = None,
) -> dict[str, Any]:
    """Assert structured domain error (exit code 2, ``ok == False``, no raw traceback)."""
    assert "Traceback (most recent call last):" not in cli_res.stdout, (
        f"Unhandled Python traceback on stdout for {cli_res.tool_name}: {cli_res.stdout}"
    )
    assert "Traceback (most recent call last):" not in cli_res.stderr, (
        f"Unhandled Python traceback on stderr for {cli_res.tool_name}: {cli_res.stderr}"
    )
    assert cli_res.returncode == expected_exit, (
        f"Expected exit {expected_exit} for {cli_res.tool_name}, got rc={cli_res.returncode}\n"
        f"STDOUT: {cli_res.stdout}\nSTDERR: {cli_res.stderr}"
    )
    assert isinstance(cli_res.payload, dict), (
        f"Expected structured error JSON on stdout, got: {cli_res.stdout!r}"
    )
    assert cli_res.payload.get("ok") is False, f"Expected ok=False, got {cli_res.payload}"
    err_code = cli_res.payload.get("error_code")
    msg = cli_res.payload.get("message")
    assert isinstance(err_code, str) and len(err_code.strip()) > 0, (
        f"Missing non-empty error_code in {cli_res.payload}"
    )
    assert isinstance(msg, str) and len(msg.strip()) > 0, (
        f"Missing non-empty message in {cli_res.payload}"
    )
    if expected_code_substr is not None:
        assert expected_code_substr.upper() in err_code.upper(), (
            f"Expected {expected_code_substr!r} in error_code={err_code!r} (payload={cli_res.payload})"
        )
    return cli_res.payload


# ---------------------------------------------------------------------------
# MCP JSON-RPC 2.0 Stdio Session Client (NDJSON Framing)
# ---------------------------------------------------------------------------


class McpStdioClient:
    """Non-blocking newline-delimited JSON-RPC 2.0 MCP stdio client."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        script_path: str | Path | None = None,
        env_overrides: dict[str, str] | None = None,
        auto_initialize: bool = True,
        startup_timeout: float = 30.0,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.script_path = Path(script_path) if script_path is not None else MCP_SERVER_SCRIPT
        self.env_overrides = env_overrides
        self.auto_initialize = auto_initialize
        self.startup_timeout = startup_timeout

        self._proc: subprocess.Popen[str] | None = None
        self._rx_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._pending_by_id: dict[int | str, dict[str, Any]] = {}
        self.notifications: list[dict[str, Any]] = []
        self.server_requests: list[dict[str, Any]] = []
        self.stderr_lines: list[str] = []
        self.initialize_result: dict[str, Any] | None = None
        self._next_id = 1
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def stderr_text(self) -> str:
        return "".join(self.stderr_lines)

    def start(self) -> McpStdioClient:
        if self._proc is not None:
            return self
        assert self.script_path.is_file(), f"Missing MCP server script: {self.script_path}"
        cmd = [resolve_host_python(), str(self.script_path), "--data-dir", str(self.data_dir)]
        env = _build_subprocess_env(self.data_dir, self.env_overrides)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
            cwd=str(WORKSPACE_ROOT),
        )
        try:
            self._stdout_thread = threading.Thread(
                target=self._read_stdout_loop,
                name="McpStdioStdoutReader",
                daemon=True,
            )
            self._stderr_thread = threading.Thread(
                target=self._read_stderr_loop,
                name="McpStdioStderrReader",
                daemon=True,
            )
            self._stdout_thread.start()
            self._stderr_thread.start()

            if self.auto_initialize:
                self.initialize(timeout=self.startup_timeout)
        except BaseException:
            self.close()
            raise
        return self

    def _read_stdout_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for raw_line in self._proc.stdout:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped)
                except json.JSONDecodeError:
                    msg = {"_non_json_line": stripped}
                if isinstance(msg, dict):
                    self._rx_queue.put(msg)
        except Exception:
            pass
        finally:
            self._rx_queue.put(None)

    def _read_stderr_loop(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            for line in self._proc.stderr:
                self.stderr_lines.append(line)
        except Exception:
            pass

    def _send_frame(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("McpStdioClient process is not running")
        if self._proc.poll() is not None:
            raise RuntimeError(
                f"MCP server exited prematurely (rc={self._proc.returncode}):\n{self.stderr_text}"
            )
        encoded = json.dumps(payload, separators=(",", ":")) + "\n"
        self._proc.stdin.write(encoded)
        self._proc.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        frame: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            frame["params"] = params
        with self._lock:
            self._send_frame(frame)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            req_frame: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params if params is not None else {},
            }
            self._send_frame(req_frame)

        if req_id in self._pending_by_id:
            return self._pending_by_id.pop(req_id)

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting {timeout}s for MCP response to {method!r} (id={req_id}).\n"
                    f"STDERR:\n{self.stderr_text}"
                )
            try:
                frame = self._rx_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                if self._proc is not None and self._proc.poll() is not None:
                    raise RuntimeError(
                        f"MCP server exited (rc={self._proc.returncode}) during {method!r}.\n"
                        f"STDERR:\n{self.stderr_text}"
                    )
                continue

            if frame is None:
                rc = self._proc.poll() if self._proc is not None else None
                raise RuntimeError(
                    f"MCP stdout EOF while waiting for {method!r} (rc={rc}).\n"
                    f"STDERR:\n{self.stderr_text}"
                )

            if "_non_json_line" in frame:
                raise AssertionError(
                    f"Non-JSON line emitted on MCP stdio stdout: {frame['_non_json_line']!r}"
                )

            if "id" not in frame or frame["id"] is None:
                self.notifications.append(frame)
                continue

            # Server-to-client JSON-RPC request (e.g., 'ping' with string or integer ID)
            if "method" in frame and "result" not in frame and "error" not in frame:
                self.server_requests.append(frame)
                srv_method = frame.get("method")
                if srv_method == "ping":
                    srv_reply: dict[str, Any] = {
                        "jsonrpc": "2.0",
                        "id": frame["id"],
                        "result": {},
                    }
                else:
                    srv_reply = {
                        "jsonrpc": "2.0",
                        "id": frame["id"],
                        "error": {
                            "code": -32601,
                            "message": f"Method not found: {srv_method}",
                        },
                    }
                with self._lock:
                    try:
                        self._send_frame(srv_reply)
                    except Exception:
                        pass
                continue

            if "result" in frame or "error" in frame:
                resp_id = frame.get("id")
                if not isinstance(resp_id, bool) and resp_id == req_id:
                    return frame
                if isinstance(resp_id, (int, str)) and not isinstance(resp_id, bool):
                    self._pending_by_id[resp_id] = frame
                continue

            raise AssertionError(f"Invalid JSON-RPC 2.0 frame on MCP stdio stdout: {frame!r}")

    def initialize(self, timeout: float = 30.0) -> dict[str, Any]:
        resp = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "bambu-e2e-harness", "version": "1.0.0"},
            },
            timeout=timeout,
        )
        assert "error" not in resp, f"MCP initialize returned error: {resp}"
        result = resp.get("result")
        assert isinstance(result, dict), f"Invalid MCP initialize result: {resp}"
        self.notify("notifications/initialized")
        self.initialize_result = result
        return result

    def list_tools(self, timeout: float = 30.0) -> list[dict[str, Any]]:
        resp = self.request("tools/list", {}, timeout=timeout)
        assert "error" not in resp, f"MCP tools/list failed: {resp}"
        tools = resp.get("result", {}).get("tools")
        assert isinstance(tools, list), f"Expected tools list in tools/list, got: {resp}"
        return tools

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        """Call a tool via ``tools/call`` and normalize text/structured payloads."""
        resp = self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )
        if "error" in resp:
            return {
                "is_error": True,
                "raw": resp,
                "payload": resp["error"],
                "result": None,
            }

        res_block = resp.get("result", {})
        is_error = bool(res_block.get("isError", False))
        parsed_payload: Any = None

        content_list = res_block.get("content")
        if isinstance(content_list, list):
            for item in content_list:
                if isinstance(item, dict) and item.get("type") == "text":
                    txt = item.get("text", "")
                    if isinstance(txt, str) and txt.strip():
                        try:
                            parsed_payload = json.loads(txt)
                        except json.JSONDecodeError:
                            parsed_payload = {"raw_text": txt}
                        break

        if parsed_payload is None and "structuredContent" in res_block:
            parsed_payload = res_block["structuredContent"]

        inner_result: Any = parsed_payload
        if isinstance(parsed_payload, dict):
            if parsed_payload.get("ok") is False:
                is_error = True
            if "ok" in parsed_payload and "result" in parsed_payload:
                inner_result = parsed_payload["result"]

        return {
            "is_error": is_error,
            "raw": resp,
            "payload": parsed_payload,
            "result": inner_result,
        }

    def list_resources(self, timeout: float = 30.0) -> list[dict[str, Any]]:
        resp = self.request("resources/list", {}, timeout=timeout)
        assert "error" not in resp, f"MCP resources/list failed: {resp}"
        resources = resp.get("result", {}).get("resources")
        assert isinstance(resources, list), f"Expected resources list, got: {resp}"
        return resources

    def read_resource(self, uri: str, timeout: float = 30.0) -> list[dict[str, Any]]:
        resp = self.request("resources/read", {"uri": uri}, timeout=timeout)
        assert "error" not in resp, f"MCP resources/read({uri!r}) failed: {resp}"
        contents = resp.get("result", {}).get("contents")
        assert isinstance(contents, list), f"Expected contents list, got: {resp}"
        return contents

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        if self._stdout_thread is not None:
            self._stdout_thread.join(timeout=1.0)
            self._stdout_thread = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1.0)
            self._stderr_thread = None
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass

    def __enter__(self) -> McpStdioClient:
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# PreToolUse Hardware Safety Hook & Global Installer Subprocess Runners
# ---------------------------------------------------------------------------


def run_safety_hook(
    stdin_payload: dict[str, Any] | list[Any] | str | bytes,
    data_dir: str | Path,
    *,
    cwd: str | Path | None = None,
    env_overrides: dict[str, str] | None = None,
    script_path: str | Path | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any] | None, str, str]:
    """Execute ``pre_print_safety_hook.py`` returning ``(rc, parsed_json, stdout, stderr)``."""
    target_script = Path(script_path) if script_path is not None else SAFETY_HOOK_SCRIPT
    assert target_script.is_file(), f"Missing safety hook script: {target_script}"

    if isinstance(stdin_payload, bytes):
        raw_in = stdin_payload.decode("utf-8", errors="replace")
    elif isinstance(stdin_payload, str):
        raw_in = stdin_payload
    else:
        raw_in = json.dumps(stdin_payload)

    eff_cwd = Path(cwd) if cwd is not None else (PLUGIN_ROOT if PLUGIN_ROOT.is_dir() else WORKSPACE_ROOT)
    env = _build_subprocess_env(data_dir=data_dir, env_overrides=env_overrides)
    proc = subprocess.run(
        [resolve_host_python(), str(target_script)],
        input=raw_in,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(eff_cwd),
        env=env,
        timeout=timeout,
        check=False,
    )

    parsed: dict[str, Any] | None = None
    stripped = proc.stdout.strip()
    if stripped:
        try:
            val = json.loads(stripped)
            if isinstance(val, dict):
                parsed = val
        except json.JSONDecodeError:
            parsed = None

    return proc.returncode, parsed, proc.stdout, proc.stderr


def run_install_global(
    args_list: list[str],
    *,
    env_overrides: dict[str, str] | None = None,
    script_path: str | Path | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """Execute ``bash plugins/bambu-lab/scripts/install_global.sh <args>``."""
    target_script = Path(script_path) if script_path is not None else INSTALL_GLOBAL_SCRIPT
    assert target_script.is_file(), f"Missing global installer script: {target_script}"
    env = _build_subprocess_env(env_overrides=env_overrides)
    return subprocess.run(
        ["bash", str(target_script), *args_list],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(WORKSPACE_ROOT),
        env=env,
        timeout=timeout,
        check=False,
    )


# ---------------------------------------------------------------------------
# Standalone Local Bridge Daemon Subprocess Manager (F15)
# ---------------------------------------------------------------------------


class LocalBridgeDaemon:
    """Context manager launching standalone ``bambu_local_bridge.py`` against MockBambuP2SHarness."""

    def __init__(
        self,
        harness: Any,
        *,
        bridge_token: str = "brg_secret_token_998877",
        camera_protocol: str | None = None,
        printer_model: str | None = None,
        script_path: str | Path | None = None,
        port: int | None = None,
        startup_timeout: float = 8.0,
    ) -> None:
        self.harness = harness
        self.bridge_token = bridge_token
        self.printer_model = printer_model or harness.printer_model
        self.camera_protocol = camera_protocol or harness.infer_camera_protocol(self.printer_model)
        self.script_path = Path(script_path) if script_path is not None else LOCAL_BRIDGE_SCRIPT
        self.port = port or allocate_ephemeral_tcp_port()
        self.startup_timeout = startup_timeout

        self._proc: subprocess.Popen[str] | None = None
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._out_thread: threading.Thread | None = None
        self._err_thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def stdout_text(self) -> str:
        return "".join(self.stdout_lines)

    @property
    def stderr_text(self) -> str:
        return "".join(self.stderr_lines)

    def start(self) -> LocalBridgeDaemon:
        if self._proc is not None:
            return self
        assert self.script_path.is_file(), f"Missing local bridge script: {self.script_path}"

        py_bin = resolve_host_python()
        cam_port = self.harness.camera_port_for_protocol(self.camera_protocol)

        env = _build_subprocess_env(
            env_overrides={
                **self.harness.env_vars(camera_protocol=self.camera_protocol),
                "BAMBU_BRIDGE_HOST": "127.0.0.1",
                "BAMBU_BRIDGE_PORT": str(self.port),
                "BAMBU_BRIDGE_TOKEN": self.bridge_token,
                "BAMBU_PRINTER_IP": "127.0.0.1",
                "BAMBU_PRINTER_SERIAL": self.harness.serial,
                "BAMBU_PRINTER_MODEL": self.printer_model,
            }
        )

        # Probe --help to pass exact supported CLI arguments per PROJECT.md § 4 #2
        help_proc = subprocess.run(
            [py_bin, str(self.script_path), "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            timeout=10.0,
            check=False,
        )
        help_text = (help_proc.stdout or "") + "\n" + (help_proc.stderr or "")

        cmd = [py_bin, str(self.script_path)]
        candidate_flags: list[tuple[str, str]] = [
            ("--host", "127.0.0.1"),
            ("--port", str(self.port)),
            ("--printer-ip", "127.0.0.1"),
            ("--serial", str(self.harness.serial)),
            ("--printer-model", str(self.printer_model)),
            ("--ftps-port", str(self.harness.ftps_port)),
            ("--mqtt-port", str(self.harness.mqtt_port)),
            ("--camera-port", str(cam_port)),
        ]
        for flag, val in candidate_flags:
            if flag in help_text:
                cmd.extend([flag, val])

        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
            cwd=str(WORKSPACE_ROOT),
        )
        self._out_thread = threading.Thread(target=self._drain_out, daemon=True)
        self._err_thread = threading.Thread(target=self._drain_err, daemon=True)
        self._out_thread.start()
        self._err_thread.start()

        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(
                    f"bambu_local_bridge.py exited prematurely (rc={self._proc.returncode}):\n"
                    f"STDOUT:\n{self.stdout_text}\nSTDERR:\n{self.stderr_text}"
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return self
            except OSError:
                time.sleep(0.05)

        self.stop()
        raise TimeoutError(
            f"bambu_local_bridge.py failed to listen on 127.0.0.1:{self.port} within "
            f"{self.startup_timeout}s.\nSTDOUT:\n{self.stdout_text}\nSTDERR:\n{self.stderr_text}"
        )

    def _drain_out(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for ln in self._proc.stdout:
                self.stdout_lines.append(ln)
        except Exception:
            pass

    def _drain_err(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            for ln in self._proc.stderr:
                self.stderr_lines.append(ln)
        except Exception:
            pass

    def stop(self) -> None:
        if self._proc is None:
            return
        self._proc.terminate()
        try:
            self._proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=2.0)
        if self._out_thread is not None:
            self._out_thread.join(timeout=1.0)
        if self._err_thread is not None:
            self._err_thread.join(timeout=1.0)
        self._proc = None

    def __enter__(self) -> LocalBridgeDaemon:
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Pure-Stdlib Synthetic 3D Geometry Builders (STL, OBJ, PLY, GLB, 3MF, SCAD)
# ---------------------------------------------------------------------------

Point3D = tuple[float, float, float]
Triangle3D = tuple[Point3D, Point3D, Point3D]


def _triangle_normal(v0: Point3D, v1: Point3D, v2: Point3D) -> Point3D:
    ux, uy, uz = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    vx, vy, vz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag > 1e-12:
        return (nx / mag, ny / mag, nz / mag)
    return (0.0, 0.0, 0.0)


def compute_mesh_signed_volume_and_manifold(triangles: list[Triangle3D]) -> tuple[float, bool]:
    """Compute signed enclosed volume and exact half-edge 2-manifold watertightness."""
    vol6 = 0.0
    directed_edges: dict[tuple[Point3D, Point3D], int] = {}
    for v0, v1, v2 in triangles:
        # det([v0, v1, v2])
        vol6 += (
            v0[0] * (v1[1] * v2[2] - v1[2] * v2[1])
            - v0[1] * (v1[0] * v2[2] - v1[2] * v2[0])
            + v0[2] * (v1[0] * v2[1] - v1[1] * v2[0])
        )
        for a, b in ((v0, v1), (v1, v2), (v2, v0)):
            qa = (round(a[0], 6), round(a[1], 6), round(a[2], 6))
            qb = (round(b[0], 6), round(b[1], 6), round(b[2], 6))
            if qa == qb:
                return 0.0, False
            directed_edges[(qa, qb)] = directed_edges.get((qa, qb), 0) + 1

    is_manifold = len(triangles) >= 4 and all(
        cnt == 1 and directed_edges.get((b, a), 0) == 1
        for (a, b), cnt in directed_edges.items()
    )
    return vol6 / 6.0, is_manifold


def make_voxel_union_triangles(
    occupied_cells: set[tuple[int, int, int]],
    xs: list[float],
    ys: list[float],
    zs: list[float],
) -> list[Triangle3D]:
    """Build a 100% closed 2-manifold CCW triangle mesh from rectilinear grid cells."""
    tris: list[Triangle3D] = []
    for ix, iy, iz in sorted(occupied_cells):
        x0, x1 = float(xs[ix]), float(xs[ix + 1])
        y0, y1 = float(ys[iy]), float(ys[iy + 1])
        z0, z1 = float(zs[iz]), float(zs[iz + 1])

        if (ix - 1, iy, iz) not in occupied_cells:  # -X outward (-1, 0, 0)
            tris.append(((x0, y0, z0), (x0, y0, z1), (x0, y1, z1)))
            tris.append(((x0, y0, z0), (x0, y1, z1), (x0, y1, z0)))
        if (ix + 1, iy, iz) not in occupied_cells:  # +X outward (+1, 0, 0)
            tris.append(((x1, y0, z0), (x1, y1, z0), (x1, y1, z1)))
            tris.append(((x1, y0, z0), (x1, y1, z1), (x1, y0, z1)))
        if (ix, iy - 1, iz) not in occupied_cells:  # -Y outward (0, -1, 0)
            tris.append(((x0, y0, z0), (x1, y0, z0), (x1, y0, z1)))
            tris.append(((x0, y0, z0), (x1, y0, z1), (x0, y0, z1)))
        if (ix, iy + 1, iz) not in occupied_cells:  # +Y outward (0, +1, 0)
            tris.append(((x0, y1, z0), (x0, y1, z1), (x1, y1, z1)))
            tris.append(((x0, y1, z0), (x1, y1, z1), (x1, y1, z0)))
        if (ix, iy, iz - 1) not in occupied_cells:  # -Z outward (0, 0, -1)
            tris.append(((x0, y0, z0), (x0, y1, z0), (x1, y1, z0)))
            tris.append(((x0, y0, z0), (x1, y1, z0), (x1, y0, z0)))
        if (ix, iy, iz + 1) not in occupied_cells:  # +Z outward (0, 0, +1)
            tris.append(((x0, y0, z1), (x1, y0, z1), (x1, y1, z1)))
            tris.append(((x0, y0, z1), (x1, y1, z1), (x0, y1, z1)))

    return tris


def make_axis_aligned_box_triangles(
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
    ox: float = 0.0,
    oy: float = 0.0,
    oz: float = 0.0,
) -> list[Triangle3D]:
    """Return 12 CCW outward-wound triangles for box ``[ox, ox+sx] x [oy, oy+sy] x [oz, oz+sz]``."""
    return make_voxel_union_triangles(
        {(0, 0, 0)},
        [ox, ox + sx],
        [oy, oy + sy],
        [oz, oz + sz],
    )


def write_binary_stl_triangles(path: str | Path, triangles: list[Triangle3D]) -> Path:
    """Write a binary STL file from a list of 3D triangles."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    header = b"BambuLab E2E Binary STL".ljust(80, b"\x00")
    buf = bytearray(header)
    buf.extend(struct.pack("<I", len(triangles)))
    for v0, v1, v2 in triangles:
        nx, ny, nz = _triangle_normal(v0, v1, v2)
        buf.extend(
            struct.pack(
                "<12fH",
                nx,
                ny,
                nz,
                v0[0],
                v0[1],
                v0[2],
                v1[0],
                v1[1],
                v1[2],
                v2[0],
                v2[1],
                v2[2],
                0,
            )
        )
    out.write_bytes(bytes(buf))
    return out


def read_binary_stl_triangles(path: str | Path) -> list[Triangle3D]:
    """Parse a binary STL file from disk into a list of 3D vertex triangles."""
    raw = Path(path).read_bytes()
    assert len(raw) >= 84, f"Binary STL too short ({len(raw)} bytes): {path}"
    tri_count = struct.unpack("<I", raw[80:84])[0]
    assert len(raw) == 84 + tri_count * 50, (
        f"Binary STL size mismatch: expected {84 + tri_count * 50} bytes for {tri_count} triangles, "
        f"got {len(raw)} bytes in {path}"
    )
    tris: list[Triangle3D] = []
    offset = 84
    for _ in range(tri_count):
        vals = struct.unpack("<12fH", raw[offset : offset + 50])
        offset += 50
        v0: Point3D = (vals[3], vals[4], vals[5])
        v1: Point3D = (vals[6], vals[7], vals[8])
        v2: Point3D = (vals[9], vals[10], vals[11])
        tris.append((v0, v1, v2))
    return tris


def _apply_3mf_transform(
    tris: list[Triangle3D],
    matrix_str: str | None,
    unit_scale: float = 1.0,
) -> list[Triangle3D]:
    if not matrix_str:
        if abs(unit_scale - 1.0) < 1e-12:
            return list(tris)
        return [
            (
                (a[0] * unit_scale, a[1] * unit_scale, a[2] * unit_scale),
                (b[0] * unit_scale, b[1] * unit_scale, b[2] * unit_scale),
                (c[0] * unit_scale, c[1] * unit_scale, c[2] * unit_scale),
            )
            for a, b, c in tris
        ]
    parts = [float(x) for x in matrix_str.strip().split()]
    if len(parts) != 12:
        return _apply_3mf_transform(tris, None, unit_scale)
    m00, m01, m02, m10, m11, m12, m20, m21, m22, m30, m31, m32 = parts
    det3 = (
        m00 * (m11 * m22 - m12 * m21)
        - m01 * (m10 * m22 - m12 * m20)
        + m02 * (m10 * m21 - m11 * m20)
    )

    def _xf(p: Point3D) -> Point3D:
        x, y, z = p
        return (
            (m00 * x + m10 * y + m20 * z + m30) * unit_scale,
            (m01 * x + m11 * y + m21 * z + m31) * unit_scale,
            (m02 * x + m12 * y + m22 * z + m32) * unit_scale,
        )

    out: list[Triangle3D] = []
    for v0, v1, v2 in tris:
        p0, p1, p2 = _xf(v0), _xf(v1), _xf(v2)
        out.append((p0, p2, p1) if det3 < 0.0 else (p0, p1, p2))
    return out


def read_mesh_triangles(path: str | Path) -> list[Triangle3D]:
    """Read triangles in mm from a binary ``.stl``, ASCII ``.stl``, or ``.3mf`` mesh file."""
    p = Path(path)
    if p.suffix.lower().endswith("3mf") or zipfile.is_zipfile(p):
        unit_scales = {
            "micron": 0.001,
            "millimeter": 1.0,
            "centimeter": 10.0,
            "inch": 25.4,
            "foot": 304.8,
            "meter": 1000.0,
        }
        with zipfile.ZipFile(p, "r") as zf:
            model_names = [n for n in zf.namelist() if n.lower().endswith(".model")]
            if not model_names:
                return []
            # Parse all .model entries keyed by (archive_path, object_id)
            obj_meshes: dict[tuple[str, str], list[Triangle3D]] = {}
            obj_components: dict[tuple[str, str], list[tuple[str, str, str | None]]] = {}
            root_path = (
                "3D/3dmodel.model"
                if "3D/3dmodel.model" in model_names
                else model_names[0]
            )
            root_scale = 1.0
            build_items: list[tuple[str, str, str | None]] = []

            for mname in model_names:
                norm_mname = mname.lstrip("/")
                root_el = ET.fromstring(zf.read(mname))
                unit_name = str(root_el.attrib.get("unit", "millimeter")).strip().lower()
                m_scale = unit_scales.get(unit_name, 1.0)
                if mname == root_path:
                    root_scale = m_scale

                for obj_el in root_el.findall(".//{*}resources/{*}object"):
                    oid = str(obj_el.attrib.get("id", ""))
                    if not oid:
                        continue
                    mesh_el = obj_el.find("{*}mesh")
                    if mesh_el is not None:
                        verts: list[Point3D] = []
                        for v_el in mesh_el.findall("{*}vertices/{*}vertex"):
                            verts.append(
                                (
                                    float(v_el.attrib["x"]),
                                    float(v_el.attrib["y"]),
                                    float(v_el.attrib["z"]),
                                )
                            )
                        mtris: list[Triangle3D] = []
                        for t_el in mesh_el.findall("{*}triangles/{*}triangle"):
                            i0 = int(t_el.attrib["v1"])
                            i1 = int(t_el.attrib["v2"])
                            i2 = int(t_el.attrib["v3"])
                            if 0 <= i0 < len(verts) and 0 <= i1 < len(verts) and 0 <= i2 < len(verts):
                                mtris.append((verts[i0], verts[i1], verts[i2]))
                        obj_meshes[(norm_mname, oid)] = mtris

                    comps_el = obj_el.find("{*}components")
                    if comps_el is not None:
                        comp_list: list[tuple[str, str, str | None]] = []
                        for c_el in comps_el.findall("{*}component"):
                            c_oid = str(c_el.attrib.get("objectid", ""))
                            c_path = norm_mname
                            for attr_k, attr_v in c_el.attrib.items():
                                if attr_k == "path" or attr_k.endswith("}path"):
                                    c_path = str(attr_v).lstrip("/")
                            comp_list.append((c_path, c_oid, c_el.attrib.get("transform")))
                        obj_components[(norm_mname, oid)] = comp_list

                if mname == root_path:
                    for item_el in root_el.findall(".//{*}build/{*}item"):
                        b_oid = str(item_el.attrib.get("objectid", ""))
                        b_path = norm_mname
                        for attr_k, attr_v in item_el.attrib.items():
                            if attr_k == "path" or attr_k.endswith("}path"):
                                b_path = str(attr_v).lstrip("/")
                        build_items.append((b_path, b_oid, item_el.attrib.get("transform")))

            def _resolve_obj(mpath: str, oid: str, depth: int = 0) -> list[Triangle3D]:
                if depth > 8:
                    return []
                acc: list[Triangle3D] = list(obj_meshes.get((mpath, oid), []))
                for c_path, c_oid, c_xf in obj_components.get((mpath, oid), []):
                    sub = _resolve_obj(c_path, c_oid, depth + 1)
                    acc.extend(_apply_3mf_transform(sub, c_xf, 1.0))
                return acc

            final_tris: list[Triangle3D] = []
            if build_items:
                for b_path, b_oid, b_xf in build_items:
                    raw_obj_tris = _resolve_obj(b_path, b_oid)
                    final_tris.extend(_apply_3mf_transform(raw_obj_tris, b_xf, root_scale))
            else:
                for (_, _), mtris in obj_meshes.items():
                    final_tris.extend(_apply_3mf_transform(mtris, None, root_scale))
            return final_tris

    raw = p.read_bytes()
    if len(raw) >= 84:
        tri_count = struct.unpack("<I", raw[80:84])[0]
        if len(raw) == 84 + tri_count * 50:
            return read_binary_stl_triangles(p)

    # Fallback: ASCII STL
    text = raw.decode("utf-8", errors="replace")
    cur_verts: list[Point3D] = []
    ascii_tris: list[Triangle3D] = []
    for line in text.splitlines():
        s = line.strip()
        if s.lower().startswith("vertex "):
            toks = s.split()
            if len(toks) >= 4:
                cur_verts.append((float(toks[1]), float(toks[2]), float(toks[3])))
                if len(cur_verts) == 3:
                    ascii_tris.append((cur_verts[0], cur_verts[1], cur_verts[2]))
                    cur_verts.clear()
    return ascii_tris


def write_binary_stl_box(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
    ox: float = 0.0,
    oy: float = 0.0,
    oz: float = 0.0,
) -> Path:
    return write_binary_stl_triangles(
        path, make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz, ox=ox, oy=oy, oz=oz)
    )


def write_ascii_stl_box(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
    ox: float = 0.0,
    oy: float = 0.0,
    oz: float = 0.0,
    solid_name: str = "bambu_box",
) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tris = make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz, ox=ox, oy=oy, oz=oz)
    lines = [f"solid {solid_name}"]
    for v0, v1, v2 in tris:
        nx, ny, nz = _triangle_normal(v0, v1, v2)
        lines.append(f"  facet normal {nx:.6f} {ny:.6f} {nz:.6f}")
        lines.append("    outer loop")
        for vx, vy, vz in (v0, v1, v2):
            lines.append(f"      vertex {vx:.6f} {vy:.6f} {vz:.6f}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {solid_name}\n")
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def write_non_manifold_open_box_stl(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
    missing_triangles: int = 1,
) -> Path:
    """Write a box missing ``missing_triangles`` top faces (open non-watertight hole)."""
    tris = make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz)
    keep = max(1, len(tris) - max(1, missing_triangles))
    return write_binary_stl_triangles(path, tris[:keep])


def write_inverted_normals_box_stl(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
) -> Path:
    """Write a closed box with reversed winding (negative signed enclosed volume)."""
    tris = [(v0, v2, v1) for (v0, v1, v2) in make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz)]
    return write_binary_stl_triangles(path, tris)


def write_degenerate_stl(path: str | Path, mode: str = "collinear") -> Path:
    """Write an invalid/degenerate STL (``mode`` in ``{'collinear', 'nan', 'empty'}``)."""
    if mode == "empty":
        return write_binary_stl_triangles(path, [])
    if mode == "nan":
        nan = float("nan")
        tris: list[Triangle3D] = [
            ((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (nan, 10.0, 5.0)),
            ((0.0, 0.0, 0.0), (0.0, 10.0, 0.0), (10.0, 10.0, 0.0)),
        ]
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        buf = bytearray(b"Degenerate NaN STL".ljust(80, b"\x00"))
        buf.extend(struct.pack("<I", len(tris)))
        for v0, v1, v2 in tris:
            buf.extend(
                struct.pack(
                    "<12fH",
                    0.0,
                    0.0,
                    1.0,
                    v0[0],
                    v0[1],
                    v0[2],
                    v1[0],
                    v1[1],
                    v1[2],
                    v2[0],
                    v2[1],
                    v2[2],
                    0,
                )
            )
        out.write_bytes(bytes(buf))
        return out

    # Default: zero-area collinear line-segment triangles only
    collinear: list[Triangle3D] = [
        ((0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (10.0, 0.0, 0.0)),
        ((0.0, 0.0, 0.0), (0.0, 5.0, 0.0), (0.0, 10.0, 0.0)),
    ]
    return write_binary_stl_triangles(path, collinear)


def write_floating_two_islands_stl(path: str | Path) -> Path:
    """Write two disconnected boxes: one on z=0..10 and a second floating in mid-air at z=25..35."""
    lower = make_axis_aligned_box_triangles(20.0, 20.0, 10.0, oz=0.0)
    upper = make_axis_aligned_box_triangles(16.0, 16.0, 10.0, ox=2.0, oy=2.0, oz=25.0)
    return write_binary_stl_triangles(path, lower + upper)


def write_overhang_ledge_stl(
    path: str | Path,
    stem_w: float = 12.0,
    stem_d: float = 20.0,
    stem_h: float = 16.0,
    ledge_ext: float = 24.0,
    ledge_t: float = 5.0,
) -> Path:
    """Write a closed 2-manifold cantilevered L-ledge with a flat 90-deg horizontal overhang."""
    cells = {(0, 0, 0), (0, 0, 1), (1, 0, 1)}
    xs = [0.0, stem_w, stem_w + ledge_ext]
    ys = [0.0, stem_d]
    zs = [0.0, stem_h, stem_h + ledge_t]
    return write_binary_stl_triangles(path, make_voxel_union_triangles(cells, xs, ys, zs))


def write_thin_wall_stl(
    path: str | Path,
    thickness_mm: float = 0.50,
    length_mm: float = 24.0,
    height_mm: float = 14.0,
) -> Path:
    """Write a closed 2-manifold thin vertical fin on a stable base pad (flat bed contact >= 25 mm²)."""
    # Base pad: 24 x 12 x 2 mm (288 mm² bed contact), centered thin fin of thickness_mm rising 14 mm
    pad_w = 12.0
    fin_y0 = (pad_w - thickness_mm) / 2.0
    fin_y1 = fin_y0 + thickness_mm
    cells = {
        (0, 0, 0),
        (0, 1, 0),
        (0, 2, 0),
        (0, 1, 1),  # thin vertical wall rising from z=2 to z=2+height_mm
    }
    xs = [0.0, length_mm]
    ys = [0.0, fin_y0, fin_y1, pad_w]
    zs = [0.0, 2.0, 2.0 + height_mm]
    return write_binary_stl_triangles(path, make_voxel_union_triangles(cells, xs, ys, zs))


def _index_triangles(triangles: list[Triangle3D]) -> tuple[list[Point3D], list[tuple[int, int, int]]]:
    vert_map: dict[Point3D, int] = {}
    verts: list[Point3D] = []
    faces: list[tuple[int, int, int]] = []
    for v0, v1, v2 in triangles:
        idxs: list[int] = []
        for v in (v0, v1, v2):
            qv = (round(v[0], 6), round(v[1], 6), round(v[2], 6))
            if qv not in vert_map:
                vert_map[qv] = len(verts)
                verts.append(qv)
            idxs.append(vert_map[qv])
        faces.append((idxs[0], idxs[1], idxs[2]))
    return verts, faces


def write_wavefront_obj_box(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    verts, faces = _index_triangles(make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz))
    lines = ["# Bambu Lab E2E Wavefront OBJ"]
    for vx, vy, vz in verts:
        lines.append(f"v {vx:.6f} {vy:.6f} {vz:.6f}")
    for i0, i1, i2 in faces:
        lines.append(f"f {i0 + 1} {i1 + 1} {i2 + 1}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_ply_box(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    verts, faces = _index_triangles(make_axis_aligned_box_triangles(sx=sx, sy=sy, sz=sz))
    lines = [
        "ply",
        "format ascii 1.0",
        f"element vertex {len(verts)}",
        "property float x",
        "property float y",
        "property float z",
        f"element face {len(faces)}",
        "property list uchar int vertex_indices",
        "end_header",
    ]
    for vx, vy, vz in verts:
        lines.append(f"{vx:.6f} {vy:.6f} {vz:.6f}")
    for i0, i1, i2 in faces:
        lines.append(f"3 {i0} {i1} {i2}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_meter_scale_glb_box(
    path: str | Path,
    sx_m: float = 0.040,
    sy_m: float = 0.030,
    sz_m: float = 0.020,
    *,
    missing_triangles: int = 0,
    tilt_deg: float = 0.0,
) -> Path:
    """Write a binary glTF 2.0 ``.glb`` mesh in meter units (e.g. 0.04 m -> 40 mm)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    tris = make_axis_aligned_box_triangles(sx=sx_m, sy=sy_m, sz=sz_m)
    if missing_triangles > 0:
        tris = tris[: max(1, len(tris) - missing_triangles)]

    if abs(tilt_deg) > 1e-6:
        rad = math.radians(tilt_deg)
        ca, sa = math.cos(rad), math.sin(rad)

        def _rot(p: Point3D) -> Point3D:
            return (p[0], p[1] * ca - p[2] * sa, p[1] * sa + p[2] * ca)

        tris = [(_rot(a), _rot(b), _rot(c)) for (a, b, c) in tris]

    verts, faces = _index_triangles(tris)
    pos_bytes = bytearray()
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for vx, vy, vz in verts:
        pos_bytes.extend(struct.pack("<3f", vx, vy, vz))
        min_x, max_x = min(min_x, vx), max(max_x, vx)
        min_y, max_y = min(min_y, vy), max(max_y, vy)
        min_z, max_z = min(min_z, vz), max(max_z, vz)

    idx_bytes = bytearray()
    for i0, i1, i2 in faces:
        idx_bytes.extend(struct.pack("<3H", i0, i1, i2))
    while len(idx_bytes) % 4 != 0:
        idx_bytes.append(0)

    bin_chunk = bytes(pos_bytes) + bytes(idx_bytes)
    gltf_json = {
        "asset": {"version": "2.0", "generator": "bambu-e2e-harness"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "MeterScalePart"}],
        "meshes": [
            {
                "name": "MeterScaleMesh",
                "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "mode": 4}],
            }
        ],
        "buffers": [{"byteLength": len(bin_chunk)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {
                "buffer": 0,
                "byteOffset": len(pos_bytes),
                "byteLength": len(faces) * 6,
                "target": 34963,
            },
        ],
        "accessors": [
            {
                "bufferView": 0,
                "byteOffset": 0,
                "componentType": 5126,  # FLOAT
                "count": len(verts),
                "type": "VEC3",
                "min": [min_x, min_y, min_z],
                "max": [max_x, max_y, max_z],
            },
            {
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": 5123,  # UNSIGNED_SHORT
                "count": len(faces) * 3,
                "type": "SCALAR",
            },
        ],
    }

    json_bytes = json.dumps(gltf_json, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    glb = bytearray()
    glb.extend(struct.pack("<III", 0x46546C67, 2, total_len))
    glb.extend(struct.pack("<II", len(json_bytes), 0x4E4F534A))
    glb.extend(json_bytes)
    glb.extend(struct.pack("<II", len(bin_chunk), 0x004E4942))
    glb.extend(bin_chunk)
    out.write_bytes(bytes(glb))
    return out


def write_openscad_box(
    path: str | Path,
    sx: float = 20.0,
    sy: float = 20.0,
    sz: float = 10.0,
) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"cube([{sx}, {sy}, {sz}]);\n", encoding="utf-8")
    return out


def _mesh_xml_object_snippet(obj_id: int, name: str, triangles: list[Triangle3D], extra_attrs: str = "") -> str:
    verts, faces = _index_triangles(triangles)
    v_xml = "".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}"/>' for x, y, z in verts)
    t_xml = "".join(f'<triangle v1="{i0}" v2="{i1}" v3="{i2}"/>' for i0, i1, i2 in faces)
    return (
        f'<object id="{obj_id}" name="{name}" type="model"{extra_attrs}>'
        f"<mesh><vertices>{v_xml}</vertices><triangles>{t_xml}</triangles></mesh>"
        f"</object>"
    )


_3MF_CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '<Default Extension="config" ContentType="text/xml"/>'
    '<Default Extension="gcode" ContentType="text/x.gcode"/>'
    '<Default Extension="png" ContentType="image/png"/>'
    '<Default Extension="json" ContentType="application/json"/>'
    '<Default Extension="md5" ContentType="text/plain"/>'
    "</Types>"
)

_3MF_RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
    "</Relationships>"
)


def write_overlapping_assembly_3mf(path: str | Path, overlap_mm: float = 5.0) -> Path:
    """Write a 2-object ``.3mf`` assembly whose two 20x20x10 mm solids overlap by ``overlap_mm``."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    box1 = make_axis_aligned_box_triangles(20.0, 20.0, 10.0, ox=0.0, oy=0.0, oz=0.0)
    box2 = make_axis_aligned_box_triangles(20.0, 20.0, 10.0, ox=20.0 - overlap_mm, oy=0.0, oz=0.0)
    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        "<resources>"
        + _mesh_xml_object_snippet(1, "PartA", box1)
        + _mesh_xml_object_snippet(2, "PartB", box2)
        + "</resources>"
        '<build><item objectid="1"/><item objectid="2"/></build>'
        "</model>"
    )
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _3MF_CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _3MF_RELS_XML)
        zf.writestr("3D/3dmodel.model", model_xml)
    return out


def write_multicolor_3mf(
    path: str | Path,
    *,
    extruders: tuple[int, ...] = (1, 2),
    gap_mm: float = 2.0,
) -> Path:
    """Write a multi-object Bambu-style ``.3mf`` with 1-based ``extruder`` metadata tags."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    obj_xml_parts: list[str] = []
    build_items: list[str] = []
    settings_objs: list[str] = []

    for idx, ext_num in enumerate(extruders, start=1):
        ox = (idx - 1) * (16.0 + gap_mm)
        tris = make_axis_aligned_box_triangles(16.0, 16.0, 8.0, ox=ox, oy=0.0, oz=0.0)
        obj_xml_parts.append(
            _mesh_xml_object_snippet(idx, f"ColorBody_{idx}", tris, extra_attrs=f' pid="{ext_num}"')
        )
        build_items.append(f'<item objectid="{idx}"/>')
        settings_objs.append(
            f'  <object id="{idx}">\n'
            f'    <metadata key="name" value="ColorBody_{idx}"/>\n'
            f'    <metadata key="extruder" value="{ext_num}"/>\n'
            f"  </object>"
        )

    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f"<resources>{''.join(obj_xml_parts)}</resources>"
        f"<build>{''.join(build_items)}</build>"
        "</model>"
    )
    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
        + "\n".join(settings_objs)
        + "\n</config>\n"
    )
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _3MF_CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _3MF_RELS_XML)
        zf.writestr("3D/3dmodel.model", model_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
    return out


# ---------------------------------------------------------------------------
# Pure-Stdlib PNG Generator & Synthetic .gcode.3mf Builder + CLI Shims
# ---------------------------------------------------------------------------


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def write_synthetic_png(
    path: str | Path | None = None,
    width: int = 512,
    height: int = 512,
) -> bytes:
    """Encode a valid non-blank multi-color RGB PNG image using pure stdlib ``zlib`` + ``struct``."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # Filter type 0 (None)
        r_val = (y * 255) // max(1, height - 1)
        g_val = ((height - 1 - y) * 180 + 40) // max(1, height)
        row = bytearray(width * 3)
        for x in range(width):
            off = x * 3
            row[off] = r_val
            row[off + 1] = g_val
            row[off + 2] = (x * 255) // max(1, width - 1)
        # Draw a bright Bambu-green build-plate center rectangle for distinct pixel variance
        if height // 4 <= y <= (3 * height) // 4:
            x_start = width // 4
            x_end = (3 * width) // 4
            for x in range(x_start, x_end):
                off = x * 3
                row[off] = 0
                row[off + 1] = 174
                row[off + 2] = 66
        raw_rows.extend(row)

    compressed = zlib.compress(bytes(raw_rows), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )
    if path is not None:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png_bytes)
    return png_bytes


def build_synthetic_gcode_3mf(
    path: str | Path,
    *,
    printer_model: str = "Bambu Lab P2S",
    printer_model_id: str = "N7",
    nozzle_diameter_mm: float = 0.4,
    bed_type: str = "Textured PEI Plate",
    weight_g: float = 2.15,
    used_m: float = 0.71,
    prediction_s: int = 360,
    outside: str = "false",
    support_used: bool = False,
    nozzle_temp_c: int = 220,
    bed_temp_c: int = 55,
    filament_type: str = "PLA",
    filament_color: str = "#00AE42",
    filament_density: float = 1.26,
    max_z_height_mm: float = 10.0,
    bbox_xy: tuple[float, float, float, float] = (118.0, 118.0, 138.0, 138.0),
    mesh_triangles: list[Triangle3D] | None = None,
    printable_area: list[str] | None = None,
    printable_height: str | int | None = None,
    double_quotes_xml: bool = False,
    empty_weight: bool = False,
    include_plate_png: bool = True,
    corrupt_gcode_md5: bool = False,
) -> dict[str, Any]:
    """Construct a complete Bambu Studio ``.gcode.3mf`` archive (with optional 02.08 quirks/faults)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    tris = (
        list(mesh_triangles)
        if mesh_triangles
        else make_axis_aligned_box_triangles(
            sx=bbox_xy[2] - bbox_xy[0],
            sy=bbox_xy[3] - bbox_xy[1],
            sz=max_z_height_mm,
            ox=bbox_xy[0],
            oy=bbox_xy[1],
            oz=0.0,
        )
    )
    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f"<resources>{_mesh_xml_object_snippet(1, 'SlicedPart', tris)}</resources>"
        '<build><item objectid="1"/></build>'
        "</model>"
    )

    weight_fmt = f"{weight_g:.3f}" if 0 < weight_g < 1.0 else f"{weight_g:.2f}"
    used_m_fmt = f"{used_m:.4f}" if 0 < used_m < 0.1 else f"{used_m:.3f}"
    weight_attr = "" if empty_weight else weight_fmt
    fil_used_g_attr = "" if empty_weight else weight_fmt
    support_str = "true" if support_used else "false"

    slice_info_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        "  <header>\n"
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        '    <header_item key="X-BBL-Client-Version" value="02.08.00.50"/>\n'
        "  </header>\n"
        "  <plate>\n"
        '    <metadata key="index" value="1"/>\n'
        f'    <metadata key="printer_model_id" value="{printer_model_id}"/>\n'
        f'    <metadata key="nozzle_diameters" value="{nozzle_diameter_mm}"/>\n'
        f'    <metadata key="prediction" value="{prediction_s}"/>\n'
        f'    <metadata key="weight" value="{weight_attr}"/>\n'
        f'    <metadata key="outside" value="{outside}"/>\n'
        f'    <metadata key="support_used" value="{support_str}"/>\n'
        '    <object identify_id="1" name="SlicedPart" skipped="false"/>\n'
        f'    <filament id="1" tray_info_idx="GFA00" type="{filament_type}" '
        f'color="{filament_color}" used_m="{used_m_fmt}" used_g="{fil_used_g_attr}"/>\n'
        "  </plate>\n"
        "</config>\n"
    )

    preset_val = (
        f'""{printer_model} {nozzle_diameter_mm} nozzle""'
        if double_quotes_xml
        else f'"{printer_model} {nozzle_diameter_mm} nozzle"'
    )
    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="1">\n'
        '    <metadata key="name" value="SlicedPart"/>\n'
        '    <metadata key="extruder" value="1"/>\n'
        f"    <metadata key=\"printer_settings_id\" value={preset_val}/>\n"
        "  </object>\n"
        "  <plate>\n"
        '    <metadata key="plater_id" value="1"/>\n'
        '    <assemble_item object_id="1" instance_id="0"/>\n'
        "  </plate>\n"
        "</config>\n"
    )

    eff_printable_area = (
        list(printable_area)
        if printable_area
        else ["0x0", "256x0", "256x256", "0x256"]
    )
    eff_printable_height = str(printable_height) if printable_height is not None else "256"

    project_settings = {
        "printer_model": printer_model,
        "printer_settings_id": f"{printer_model} {nozzle_diameter_mm} nozzle",
        "nozzle_diameter": [str(nozzle_diameter_mm)],
        "printable_area": eff_printable_area,
        "printable_height": eff_printable_height,
        "curr_bed_type": bed_type,
        "bed_type": bed_type,
        "filament_type": [filament_type],
        "filament_density": [f"{filament_density:.2f}"],
        "filament_colour": [filament_color],
        "nozzle_temperature": [str(nozzle_temp_c)],
        "hot_plate_temp": [str(bed_temp_c)],
        "textured_plate_temp": [str(bed_temp_c)],
    }

    total_layers = max(1, int(round(max_z_height_mm / 0.2)))
    gcode_lines = [
        "; HEADER_BLOCK_START",
        "; generated by Bambu Studio 02.08.00.50",
        f"; total layer number: {total_layers}",
        f"; max_z_height: {max_z_height_mm:.2f}",
        f"; printer_model: {printer_model}",
        "; HEADER_BLOCK_END",
        "G90",
        "M83",
        f"M140 S{bed_temp_c}",
        f"M104 S{nozzle_temp_c}",
        f"M190 S{bed_temp_c}",
        f"M109 S{nozzle_temp_c}",
        "G28",
        f"G1 X{bbox_xy[0]:.2f} Y{bbox_xy[1]:.2f} Z0.20 F6000",
        f"G1 X{bbox_xy[2]:.2f} Y{bbox_xy[1]:.2f} E0.8000 F1800",
        f"G1 X{bbox_xy[2]:.2f} Y{bbox_xy[3]:.2f} E0.8000 F1800",
        f"G1 X{bbox_xy[0]:.2f} Y{bbox_xy[3]:.2f} E0.8000 F1800",
        f"G1 X{bbox_xy[0]:.2f} Y{bbox_xy[1]:.2f} E0.8000 F1800",
        f"G1 Z{max_z_height_mm:.2f} F1200",
        "M104 S0",
        "M140 S0",
        "M84",
        "",
    ]
    gcode_bytes = "\n".join(gcode_lines).encode("utf-8")
    real_md5 = hashlib.md5(gcode_bytes).hexdigest().upper()
    written_md5 = ("0" * 32 if real_md5 != "0" * 32 else "F" * 32) if corrupt_gcode_md5 else real_md5

    plate_json = {
        "plate_index": 1,
        "bbox_all": list(bbox_xy),
        "bbox_objects": [{"id": 1, "name": "SlicedPart", "bbox": list(bbox_xy)}],
        "filament_ids": [1],
        "filament_colors": [filament_color],
        "nozzle_diameter": nozzle_diameter_mm,
        "max_z_height": max_z_height_mm,
    }

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _3MF_CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _3MF_RELS_XML)
        zf.writestr("3D/3dmodel.model", model_xml)
        zf.writestr("Metadata/slice_info.config", slice_info_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", json.dumps(project_settings, indent=2))
        zf.writestr("Metadata/plate_1.gcode", gcode_bytes)
        zf.writestr("Metadata/plate_1.gcode.md5", written_md5 + "\n")
        zf.writestr("Metadata/plate_1.json", json.dumps(plate_json, indent=2))
        if include_plate_png:
            zf.writestr("Metadata/plate_1.png", write_synthetic_png(width=512, height=512))

    slice_sha256 = hashlib.sha256(out.read_bytes()).hexdigest()
    return {
        "gcode_3mf_path": str(out),
        "slice_sha256": slice_sha256,
        "gcode_md5": written_md5,
    }


def create_bambu_studio_cli_shim(
    bin_dir: str | Path,
    *,
    double_quotes_xml: bool = False,
    empty_weight: bool = False,
    include_plate_png: bool = True,
    corrupt_gcode_md5: bool = False,
    fail_result_json: bool = False,
    exit_code: int = 0,
    weight_g_override: float | None = None,
    used_m_override: float | None = None,
    prediction_s_override: int | None = None,
    outside_override: str | None = None,
    log_file: str | Path | None = None,
    binary_name: str = "bambu-studio",
) -> Path:
    """Create an executable ``bambu-studio`` (or ``orca-slicer``) CLI shim in ``bin_dir``."""
    bdir = Path(bin_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    shim_path = bdir / binary_name
    py_bin = resolve_host_python()
    helpers_file = str(Path(__file__).resolve())
    e2e_root = str(WORKSPACE_ROOT)
    log_str = str(log_file) if log_file is not None else ""

    script = f"""#!{py_bin}
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, {e2e_root!r})
from tests.e2e.helpers import (
    build_synthetic_gcode_3mf,
    compute_mesh_signed_volume_and_manifold,
    read_mesh_triangles,
)

argv = sys.argv[1:]
if "--version" in argv or "-v" in argv:
    print("BambuStudio-02.08.00.50")
    sys.exit(0)
if "--help" in argv or "-h" in argv:
    print("BambuStudio CLI --slice 0 --outputdir <dir> --export-3mf <file> --load-settings <json> --load-filaments <json>")
    sys.exit(0)

out_dir = None
export_3mf = None
loaded_settings = []
loaded_filaments = []
input_mesh_paths = []

_FLAGS_WITH_ARG = {{
    "--slice",
    "--debug",
    "--outputdir",
    "--export-3mf",
    "--load-settings",
    "--load-filaments",
    "--load-filament-ids",
    "--arrange",
    "--orient",
    "--curr-bed-type",
    "--uptodate",
    "--repetitions",
    "--ams-filament-ids",
    "--extruder-filaments",
    "--scale",
    "--rotate",
    "--rotate-x",
    "--rotate-y",
}}

i = 0
while i < len(argv):
    a = argv[i]
    if a == "--outputdir" and i + 1 < len(argv):
        out_dir = Path(argv[i + 1])
        i += 2
    elif a == "--export-3mf" and i + 1 < len(argv):
        export_3mf = argv[i + 1]
        i += 2
    elif a == "--load-settings" and i + 1 < len(argv):
        for p in argv[i + 1].split(";"):
            p = p.strip()
            if p and os.path.isfile(p):
                try:
                    loaded_settings.append(json.loads(Path(p).read_text(encoding="utf-8")))
                except Exception:
                    pass
        i += 2
    elif a == "--load-filaments" and i + 1 < len(argv):
        for p in argv[i + 1].split(";"):
            p = p.strip()
            if p and os.path.isfile(p):
                try:
                    loaded_filaments.append(json.loads(Path(p).read_text(encoding="utf-8")))
                except Exception:
                    pass
        i += 2
    elif a in _FLAGS_WITH_ARG and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
        # Only consume argv[i + 1] as flag value if it is not an existing .stl/.3mf mesh file
        nxt = argv[i + 1]
        if nxt.lower().endswith((".stl", ".3mf")) and os.path.isfile(nxt):
            i += 1
        else:
            i += 2
    else:
        if (
            not a.startswith("-")
            and a.lower().endswith((".stl", ".3mf"))
            and not a.lower().endswith(".gcode.3mf")
            and os.path.isfile(a)
        ):
            input_mesh_paths.append(a)
        i += 1

if {log_str!r}:
    Path({log_str!r}).parent.mkdir(parents=True, exist_ok=True)
    Path({log_str!r}).write_text(
        json.dumps({{"argv": argv, "settings": loaded_settings, "filaments": loaded_filaments, "inputs": input_mesh_paths}}, indent=2),
        encoding="utf-8",
    )

if out_dir is None:
    out_dir = Path.cwd()
out_dir.mkdir(parents=True, exist_ok=True)

result_payload = {{"return_code": 1 if {fail_result_json!r} else 0, "error_string": "slice_failed" if {fail_result_json!r} else ""}}
(out_dir / "result.json").write_text(json.dumps(result_payload), encoding="utf-8")

if {exit_code!r} != 0:
    sys.exit({exit_code!r})
if {fail_result_json!r}:
    sys.exit(0)

if export_3mf:
    target = Path(export_3mf) if os.path.isabs(export_3mf) else (out_dir / export_3mf)
else:
    target = out_dir / "output.gcode.3mf"

printer_model = "Bambu Lab P2S"
printer_model_id = "N7"
bed_type = "Textured PEI Plate"
nozzle = 0.4
fil_type = "PLA"
density = 1.26
nozzle_temp = 220
bed_temp = 55
support_used = False
printable_area = None
printable_height = None
bed_w = 256.0
bed_d = 256.0
bed_h = 256.0

for s in loaded_settings:
    if isinstance(s, dict):
        if "printer_model" in s and s["printer_model"]:
            printer_model = str(s["printer_model"])
        if "printer_model_id" in s and s["printer_model_id"]:
            printer_model_id = str(s["printer_model_id"])
        if "nozzle_diameter" in s and s["nozzle_diameter"]:
            nd = s["nozzle_diameter"]
            nozzle = float(nd[0] if isinstance(nd, list) else nd)
        if "curr_bed_type" in s and s["curr_bed_type"]:
            bed_type = str(s["curr_bed_type"])
        if str(s.get("enable_support", "0")) in ("1", "true", "True"):
            support_used = True
        if isinstance(s.get("printable_area"), list) and s["printable_area"]:
            printable_area = [str(pt) for pt in s["printable_area"]]
            xs_bed, ys_bed = [], []
            for pt in printable_area:
                if "x" in pt:
                    px, py = pt.split("x", 1)
                    try:
                        xs_bed.append(float(px))
                        ys_bed.append(float(py))
                    except Exception:
                        pass
            if xs_bed and ys_bed:
                bed_w = max(xs_bed) - min(xs_bed)
                bed_d = max(ys_bed) - min(ys_bed)
        if s.get("printable_height"):
            printable_height = str(s["printable_height"])
            try:
                bed_h = float(printable_height)
            except Exception:
                pass

for f in loaded_filaments:
    if isinstance(f, dict):
        ft = f.get("filament_type")
        if ft:
            fil_type = str(ft[0] if isinstance(ft, list) else ft)
        fd = f.get("filament_density")
        if fd:
            try:
                density = float(fd[0] if isinstance(fd, list) else fd)
            except Exception:
                pass
        nt = f.get("nozzle_temperature")
        if nt:
            try:
                nozzle_temp = int(float(nt[0] if isinstance(nt, list) else nt))
            except Exception:
                pass
        bt = f.get("textured_plate_temp") or f.get("hot_plate_temp")
        if bt:
            try:
                bed_temp = int(float(bt[0] if isinstance(bt, list) else bt))
            except Exception:
                pass

model_id_lookup = {{
    "bambu lab p2s": "N7",
    "bambu lab x1 carbon": "BL-P001",
    "bambu lab x1c": "BL-P001",
    "bambu lab x1e": "C13",
    "bambu lab p1s": "C12",
    "bambu lab p1p": "C11",
    "bambu lab a1": "N2S",
    "bambu lab a1 mini": "N1",
    "bambu lab h2s": "O1S",
    "bambu lab h2d": "O1D",
}}
if printer_model_id == "N7" and printer_model.lower() in model_id_lookup:
    printer_model_id = model_id_lookup[printer_model.lower()]

bbox_xy = (bed_w / 2.0 - 10.0, bed_d / 2.0 - 10.0, bed_w / 2.0 + 10.0, bed_d / 2.0 + 10.0)
max_z_height_mm = 10.0
weight_g = 2.15
used_m = 0.71
prediction_s = 360
outside_str = "false"
embedded_tris = None

if input_mesh_paths:
    raw_tris = []
    for mp in input_mesh_paths:
        try:
            raw_tris.extend(read_mesh_triangles(mp))
        except Exception:
            pass
    if raw_tris:
        all_pts = [pt for tri in raw_tris for pt in tri]
        min_x = min(p[0] for p in all_pts)
        max_x = max(p[0] for p in all_pts)
        min_y = min(p[1] for p in all_pts)
        max_y = max(p[1] for p in all_pts)
        min_z = min(p[2] for p in all_pts)
        max_z = max(p[2] for p in all_pts)
        sx = max(0.2, max_x - min_x)
        sy = max(0.2, max_y - min_y)
        sz = max(0.2, max_z - min_z)

        # Center mesh onto build plate with z_min == 0.0 (mimicking Bambu Studio import placement)
        cx, cy = bed_w / 2.0, bed_d / 2.0
        dx = cx - 0.5 * (min_x + max_x)
        dy = cy - 0.5 * (min_y + max_y)
        dz = -min_z
        embedded_tris = [
            (
                (a[0] + dx, a[1] + dy, a[2] + dz),
                (b[0] + dx, b[1] + dy, b[2] + dz),
                (c[0] + dx, c[1] + dy, c[2] + dz),
            )
            for a, b, c in raw_tris
        ]
        bbox_xy = (cx - 0.5 * sx, cy - 0.5 * sy, cx + 0.5 * sx, cy + 0.5 * sy)
        max_z_height_mm = sz
        if sx > bed_w or sy > bed_d or sz > bed_h:
            outside_str = "true"

        vol_mm3, _ = compute_mesh_signed_volume_and_manifold(embedded_tris)
        eff_vol_mm3 = abs(vol_mm3) if abs(vol_mm3) > 1e-6 else max(1.0, sx * sy * sz)
        eff_density = density if density > 0.1 else 1.25
        solid_mass_g = (eff_vol_mm3 / 1000.0) * eff_density
        weight_g = max(0.01, solid_mass_g * 0.42)
        used_m = weight_g / (2.405281875 * eff_density)
        prediction_s = max(1, int(round((weight_g / 22.0) * 3600.0)))

if {weight_g_override!r} is not None:
    weight_g = float({weight_g_override!r})
if {used_m_override!r} is not None:
    used_m = float({used_m_override!r})
if {prediction_s_override!r} is not None:
    prediction_s = int({prediction_s_override!r})
if {outside_override!r} is not None:
    outside_str = str({outside_override!r})

build_synthetic_gcode_3mf(
    target,
    printer_model=printer_model,
    printer_model_id=printer_model_id,
    nozzle_diameter_mm=nozzle,
    bed_type=bed_type,
    weight_g=weight_g,
    used_m=used_m,
    prediction_s=prediction_s,
    outside=outside_str,
    filament_type=fil_type,
    filament_density=density,
    nozzle_temp_c=nozzle_temp,
    bed_temp_c=bed_temp,
    support_used=support_used,
    max_z_height_mm=max_z_height_mm,
    bbox_xy=bbox_xy,
    mesh_triangles=embedded_tris,
    printable_area=printable_area,
    printable_height=printable_height,
    double_quotes_xml={double_quotes_xml!r},
    empty_weight={empty_weight!r},
    include_plate_png={include_plate_png!r},
    corrupt_gcode_md5={corrupt_gcode_md5!r},
)
sys.exit(0)
"""
    _ = helpers_file  # imported via sys.path.insert(0, WORKSPACE_ROOT)
    shim_path.write_text(script, encoding="utf-8")
    os.chmod(shim_path, 0o755)
    return shim_path


def create_blender_cli_shim(
    bin_dir: str | Path,
    *,
    exit_code: int = 0,
    write_valid_stl: bool = True,
    sx: float = 25.0,
    sy: float = 25.0,
    sz: float = 15.0,
    log_file: str | Path | None = None,
) -> Path:
    """Create an executable ``blender`` headless CLI shim in ``bin_dir``."""
    bdir = Path(bin_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    shim_path = bdir / "blender"
    py_bin = resolve_host_python()
    e2e_root = str(WORKSPACE_ROOT)
    log_str = str(log_file) if log_file is not None else ""

    script = f"""#!{py_bin}
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, {e2e_root!r})
from tests.e2e.helpers import write_binary_stl_box

argv = sys.argv[1:]
if "--version" in argv or "-v" in argv:
    print("Blender 4.2.0")
    sys.exit(0)

if {log_str!r}:
    Path({log_str!r}).parent.mkdir(parents=True, exist_ok=True)
    Path({log_str!r}).write_text(json.dumps({{"argv": argv}}, indent=2), encoding="utf-8")

if {exit_code!r} != 0:
    sys.stderr.write("Blender Python script execution failed\\n")
    sys.exit({exit_code!r})

if {write_valid_stl!r}:
    candidates = []
    # Check args after '--' and inside '--python <script>'
    for idx, tok in enumerate(argv):
        if tok.lower().endswith(".stl"):
            candidates.append(tok)
        if tok in ("-P", "--python") and idx + 1 < len(argv) and os.path.isfile(argv[idx + 1]):
            txt = Path(argv[idx + 1]).read_text(encoding="utf-8", errors="replace")
            for m in re.findall(r'["\\\'](/[^"\\\']+\\.stl)["\\\']', txt):
                candidates.append(m)
    for env_k, env_v in os.environ.items():
        if "STL" in env_k.upper() or "OUT" in env_k.upper():
            if env_v.lower().endswith(".stl"):
                candidates.append(env_v)
    for c in candidates:
        write_binary_stl_box(c, sx={sx!r}, sy={sy!r}, sz={sz!r})

sys.exit(0)
"""
    shim_path.write_text(script, encoding="utf-8")
    os.chmod(shim_path, 0o755)
    return shim_path


def create_gdrive_cli_shim(
    bin_dir: str | Path,
    *,
    exit_code: int = 0,
    file_id: str = "1BambuDriveMockId987654321",
    log_file: str | Path | None = None,
) -> Path:
    """Create an executable ``gdrive`` CLI shim in ``bin_dir`` for Air-Gap Drive export tests."""
    bdir = Path(bin_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    shim_path = bdir / "gdrive"
    py_bin = resolve_host_python()
    log_str = str(log_file) if log_file is not None else ""

    script = f"""#!{py_bin}
import json
from pathlib import Path
import sys

argv = sys.argv[1:]
if {log_str!r}:
    Path({log_str!r}).parent.mkdir(parents=True, exist_ok=True)
    Path({log_str!r}).write_text(json.dumps({{"argv": argv}}, indent=2), encoding="utf-8")

if {exit_code!r} != 0:
    sys.stderr.write("gdrive upload error: authentication or folder permission denied\\n")
    sys.exit({exit_code!r})

print(json.dumps({{
    "id": {file_id!r},
    "name": next((a for a in reversed(argv) if a.endswith(".3mf") or a.endswith(".stl")), "export.gcode.3mf"),
    "webViewLink": "https://drive.google.com/file/d/" + {file_id!r} + "/view",
}}))
sys.exit(0)
"""
    shim_path.write_text(script, encoding="utf-8")
    os.chmod(shim_path, 0o755)
    return shim_path


# ---------------------------------------------------------------------------
# Pure-Stdlib Binary Image Inspectors & Security / Immutability Guards
# ---------------------------------------------------------------------------


def inspect_png(path_or_bytes: str | Path | bytes) -> dict[str, Any]:
    """Validate PNG signature, IHDR dimensions, zlib IDAT decompression, and non-blank pixels."""
    raw = (
        path_or_bytes
        if isinstance(path_or_bytes, bytes)
        else Path(path_or_bytes).read_bytes()
    )
    assert raw.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid PNG file signature"

    pos = 8
    width = height = bit_depth = color_type = 0
    saw_ihdr = False
    saw_iend = False
    idat_chunks: list[bytes] = []

    while pos + 8 <= len(raw):
        clen = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + clen
        assert cdata_end + 4 <= len(raw), f"Truncated PNG chunk {ctype!r}"
        cdata = raw[cdata_start:cdata_end]
        pos = cdata_end + 4

        if ctype == b"IHDR":
            assert clen == 13, f"Invalid IHDR chunk length: {clen}"
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", cdata)
            saw_ihdr = True
        elif ctype == b"IDAT":
            idat_chunks.append(cdata)
        elif ctype == b"IEND":
            saw_iend = True
            break

    assert saw_ihdr and width > 0 and height > 0, "PNG missing valid IHDR"
    assert saw_iend, "PNG missing IEND chunk"
    assert idat_chunks, "PNG contains zero IDAT image data chunks"

    decompressed = zlib.decompress(b"".join(idat_chunks))
    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    channels = channels_by_type.get(color_type, 3)
    bytes_per_row = 1 + max(1, (width * channels * bit_depth + 7) // 8)
    assert len(decompressed) >= height * bytes_per_row, (
        f"Decompressed IDAT size {len(decompressed)} smaller than {height}x{bytes_per_row}"
    )

    # Sample unfiltered / pixel payload bytes across rows to prove non-blank rendering
    pixel_values: set[int] = set()
    step_y = max(1, height // 64)
    for row_idx in range(0, height, step_y):
        row_start = row_idx * bytes_per_row + 1
        row_slice = decompressed[row_start : row_start + bytes_per_row - 1]
        pixel_values.update(row_slice[:: max(1, len(row_slice) // 128)])

    is_non_blank = len(pixel_values) >= 4
    return {
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "decompressed_bytes": len(decompressed),
        "unique_sampled_values": len(pixel_values),
        "is_non_blank": is_non_blank,
    }


def inspect_jpeg(path_or_bytes: str | Path | bytes) -> dict[str, Any]:
    """Validate JPEG SOI/EOI markers, SOF0/SOF2 dimensions, and non-empty entropy data."""
    raw = (
        path_or_bytes
        if isinstance(path_or_bytes, bytes)
        else Path(path_or_bytes).read_bytes()
    )
    assert len(raw) > 32, f"JPEG buffer too small ({len(raw)} bytes)"
    assert raw.startswith(b"\xff\xd8"), "Missing JPEG SOI (0xFFD8)"
    assert raw.rstrip(b"\x00").endswith(b"\xff\xd9"), "Missing JPEG EOI (0xFFD9)"

    idx = 2
    n = len(raw)
    width = height = components = 0
    scan_bytes = 0

    while idx < n:
        if raw[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and raw[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = raw[idx]
        idx += 1
        if marker == 0xD9:
            break
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        assert idx + 2 <= n, "Truncated JPEG segment length"
        seg_len = struct.unpack(">H", raw[idx : idx + 2])[0]
        if marker == 0xDA:  # SOS
            sos_end = idx + seg_len
            eoi = raw.rfind(b"\xff\xd9")
            scan_bytes = max(0, eoi - sos_end)
            break
        seg = raw[idx + 2 : idx + seg_len]
        if marker in (0xC0, 0xC1, 0xC2) and len(seg) >= 6:
            height = struct.unpack(">H", seg[1:3])[0]
            width = struct.unpack(">H", seg[3:5])[0]
            components = seg[5]
        idx += seg_len

    assert width > 0 and height > 0, "JPEG missing valid SOF width/height"
    assert scan_bytes > 0, "JPEG has empty SOS entropy scan payload"
    return {
        "width": width,
        "height": height,
        "components": components,
        "scan_bytes": scan_bytes,
        "byte_length": len(raw),
    }


def assert_no_secret_leak(
    text_or_obj: Any,
    secrets: list[str] | tuple[str, ...],
    *,
    context: str = "",
) -> None:
    """Assert that none of the secret tokens (>= 4 chars) appear anywhere in ``text_or_obj``."""
    if isinstance(text_or_obj, Path):
        haystack = text_or_obj.read_text(encoding="utf-8", errors="replace")
    elif isinstance(text_or_obj, bytes):
        haystack = text_or_obj.decode("utf-8", errors="replace")
    elif isinstance(text_or_obj, str):
        haystack = text_or_obj
    else:
        haystack = json.dumps(text_or_obj, ensure_ascii=False, default=str)

    for sec in secrets:
        if not sec or len(sec) < 4:
            continue
        assert sec not in haystack, (
            f"Plaintext secret leaked{(' in ' + context) if context else ''}! "
            f"Found {sec[:2]}***({len(sec)} chars) inside output."
        )


@dataclass
class PluginRootSnapshot:
    """Verifies ``${PLUGIN_ROOT}`` immutability and zero runtime state pollution."""

    root: Path = PLUGIN_ROOT
    existed_at_start: bool = False
    file_digests: dict[str, str] = field(default_factory=dict)

    _FORBIDDEN_RUNTIME_NAMES: tuple[str, ...] = (
        "printers.json",
        "print_history.jsonl",
        "secrets",
        "receipts",
        "work",
        "druckdateien",
        "venv",
    )

    @classmethod
    def capture(cls, root: Path = PLUGIN_ROOT) -> PluginRootSnapshot:
        snap = cls(root=root, existed_at_start=root.is_dir())
        if snap.existed_at_start:
            snap.file_digests = cls._scan_digests(root)
        return snap

    @staticmethod
    def _scan_digests(root: Path) -> dict[str, str]:
        digests: dict[str, str] = {}
        if not root.is_dir():
            return digests
        for p in sorted(root.rglob("*")):
            if "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
                continue
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                try:
                    digests[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    pass
        return digests

    def assert_no_runtime_pollution(self) -> None:
        """Assert ``${PLUGIN_ROOT}`` has not accumulated any runtime mutable state directories/files."""
        if not self.root.is_dir():
            return
        for forbidden in self._FORBIDDEN_RUNTIME_NAMES:
            candidate = self.root / forbidden
            assert not candidate.exists(), (
                f"Immutable PLUGIN_ROOT violated: runtime state {candidate} created inside PLUGIN_ROOT!"
            )

    def assert_untouched(self) -> None:
        """Assert ``${PLUGIN_ROOT}`` files were neither mutated nor polluted during the test."""
        self.assert_no_runtime_pollution()
        if not self.existed_at_start:
            return
        current = self._scan_digests(self.root)
        added = sorted(set(current) - set(self.file_digests))
        removed = sorted(set(self.file_digests) - set(current))
        modified = sorted(
            k for k in set(current) & set(self.file_digests) if current[k] != self.file_digests[k]
        )
        assert not (added or removed or modified), (
            f"Immutable PLUGIN_ROOT modified during E2E test! "
            f"added={added}, removed={removed}, modified={modified}"
        )
