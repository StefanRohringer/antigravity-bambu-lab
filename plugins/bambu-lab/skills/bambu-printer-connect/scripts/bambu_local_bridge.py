#!/usr/bin/env python3
"""Standalone zero-dependency Local LAN Bridge daemon for remote Antigravity sessions -> Bambu Lab printer."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
from typing import Any

# Enforce zero-bytecode immutability inside ${PLUGIN_ROOT} before any local package import.
sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

MAX_BRIDGE_BODY_BYTES: int = 256 * 1024 * 1024
_BOOT_UNEXPANDED_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")


def _clean_boot_path(val: str | Path | None) -> str | None:
    if val is None:
        return None
    s = os.fspath(val).strip()
    if not s or "${" in s or _BOOT_UNEXPANDED_VAR_RE.search(s):
        return None
    return s


def _is_exec_file(path: Path) -> bool:
    try:
        return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))
    except OSError:
        return False


def _canonical_exe_no_leaf_deref(path: str | Path) -> str:
    """Resolve parent directory symlinks without dereferencing the leaf `python3` symlink inside a venv."""
    p = Path(path).expanduser()
    try:
        parent_res = p.parent.resolve(strict=False)
    except OSError:
        parent_res = Path(os.path.abspath(str(p.parent)))
    return str(parent_res / p.name)


def _is_already_running_venv(venv_dir: Path, venv_py: Path) -> bool:
    try:
        if Path(sys.prefix).resolve(strict=False) == venv_dir.resolve(strict=False):
            return True
    except OSError:
        pass
    return _canonical_exe_no_leaf_deref(venv_py) == _canonical_exe_no_leaf_deref(sys.executable)


def _preparse_bridge_data_dir(argv: list[str]) -> Path:
    cli_val: str | None = None
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--data-dir" and i + 1 < n:
            cli_val = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--data-dir="):
            cli_val = tok.split("=", 1)[1]
        i += 1

    chosen = (
        _clean_boot_path(cli_val)
        or _clean_boot_path(os.environ.get("PLUGIN_DATA"))
        or _clean_boot_path(os.environ.get("ANTIGRAVITY_PLUGIN_DATA"))
    )
    if chosen is not None:
        return Path(chosen).expanduser()
    return Path.home() / ".local" / "share" / "antigravity-bambu-lab"


def _maybe_reexec_into_plugin_venv(argv: list[str]) -> None:
    """Use `${PLUGIN_DATA}/venv` when available; otherwise run natively on 100% pure Python stdlib."""
    if (
        "-h" in argv[1:]
        or "--help" in argv[1:]
        or os.environ.get("_BAMBU_BRIDGE_REEXEC") == "1"
        or os.environ.get("BAMBU_DISABLE_VENV_REEXEC") == "1"
    ):
        return

    raw_bambu_py = _clean_boot_path(os.environ.get("BAMBU_PYTHON"))
    if raw_bambu_py is not None:
        bambu_py = Path(raw_bambu_py).expanduser()
        if _is_exec_file(bambu_py):
            maybe_venv = bambu_py.parent.parent
            try:
                is_venv = (maybe_venv / "pyvenv.cfg").is_file()
            except OSError:
                is_venv = False
            already = (
                _is_already_running_venv(maybe_venv, bambu_py)
                if is_venv
                else (_canonical_exe_no_leaf_deref(bambu_py) == _canonical_exe_no_leaf_deref(sys.executable))
            )
            if not already:
                os.execve(
                    str(bambu_py),
                    [str(bambu_py), "-B", *argv],
                    {**os.environ, "_BAMBU_BRIDGE_REEXEC": "1", "PYTHONDONTWRITEBYTECODE": "1"},
                )
            return

    try:
        data_dir = _preparse_bridge_data_dir(argv[1:])
        venv_dir = data_dir / "venv"
        cands = (
            (venv_dir / "Scripts" / "python.exe", venv_dir / "Scripts" / "python3.exe")
            if os.name == "nt"
            else (venv_dir / "bin" / "python3", venv_dir / "bin" / "python")
        )
        for cand in cands:
            if _is_exec_file(cand):
                if not _is_already_running_venv(venv_dir, cand):
                    os.execve(
                        str(cand),
                        [str(cand), "-B", *argv],
                        {**os.environ, "_BAMBU_BRIDGE_REEXEC": "1", "PYTHONDONTWRITEBYTECODE": "1"},
                    )
                return
    except OSError:
        return


if __name__ == "__main__":
    _maybe_reexec_into_plugin_venv(sys.argv)

# Locate `bambu_runtime` whether invoked from plugin source tree or an installed global copy
_THIS_FILE = Path(__file__).resolve()
_PLUGIN_ROOT = _THIS_FILE.parents[3]
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from bambu_runtime.env_bootstrap import _clean_path_value, resolve_plugin_paths  # noqa: E402
from bambu_runtime.models import (  # noqa: E402
    FilamentSlotRequirement,
    ForensicSliceReceipt,
    PrintDispatchOptions,
    PrintJobResult,
)
from bambu_runtime.secret_store import redact_secrets  # noqa: E402
from bambu_runtime.transports.camera_client import capture_printer_camera_snapshot  # noqa: E402
from bambu_runtime.transports.errors import TransportError  # noqa: E402
from bambu_runtime.transports.ftps_client import (  # noqa: E402
    sanitize_remote_3mf_filename,
    upload_gcode_3mf_via_ftps,
)
from bambu_runtime.transports.mqtt_client import (  # noqa: E402
    BambuMqttSession,
    build_control_print_mqtt_command,
    build_project_file_mqtt_command,
    parse_mqtt_print_dict_to_live_state,
    validate_ams_and_printer_preflight,
)


def _load_resolve_printer_model_spec() -> Any:
    try:
        from bambu_runtime.slicer_pipeline.fleet_registry import resolve_printer_model_spec as fn

        return fn
    except ModuleNotFoundError:
        import bambu_runtime  # noqa: F401

        fleet_path = _SCRIPTS_DIR / "bambu_runtime" / "slicer_pipeline" / "fleet_registry.py"
        pkg_name = "bambu_runtime.slicer_pipeline"
        mod_name = "bambu_runtime.slicer_pipeline.fleet_registry"
        pkg_stub: types.ModuleType | None = None
        if pkg_name not in sys.modules:
            pkg_stub = types.ModuleType(pkg_name)
            pkg_stub.__path__ = [str(fleet_path.parent)]  # type: ignore[attr-defined]
            pkg_stub.__package__ = pkg_name
            sys.modules[pkg_name] = pkg_stub
        try:
            spec = importlib.util.spec_from_file_location(mod_name, fleet_path)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Cannot load fleet_registry from {fleet_path}")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            if pkg_stub is not None and sys.modules.get(pkg_name) is pkg_stub:
                sys.modules.pop(pkg_name, None)
        return mod.resolve_printer_model_spec


resolve_printer_model_spec = _load_resolve_printer_model_spec()


def _int_from_arg_or_env(arg_val: int | None, env_name: str, default: int) -> int:
    if arg_val is not None:
        return int(arg_val)
    raw = os.environ.get(env_name, "").strip()
    if raw.isascii() and raw.isdigit():
        return int(raw)
    return default


def _resolve_bridge_work_dir(
    work_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> Path:
    explicit_wd = _clean_path_value(work_dir) or _clean_path_value(os.environ.get("BAMBU_BRIDGE_WORK_DIR"))
    if explicit_wd is not None:
        return Path(explicit_wd).expanduser().resolve(strict=False)

    if (
        _clean_path_value(data_dir) is not None
        or _clean_path_value(os.environ.get("PLUGIN_DATA")) is not None
        or _clean_path_value(os.environ.get("ANTIGRAVITY_PLUGIN_DATA")) is not None
    ):
        return resolve_plugin_paths(data_dir, initialize=False).work_dir

    env_tmp = _clean_path_value(os.environ.get("TMPDIR"))
    if env_tmp is not None:
        tmp_resolved = Path(env_tmp).expanduser().resolve(strict=False)
        root_tmp = Path("/" + "tmp").resolve(strict=False)
        if tmp_resolved != root_tmp and root_tmp not in tmp_resolved.parents:
            return tmp_resolved / "bambu_bridge_work"

    return resolve_plugin_paths(None, initialize=False).work_dir


class BridgeConfig:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        bridge_token: str,
        printer_ip: str,
        serial: str,
        access_code: str,
        printer_model: str,
        ftps_port: int,
        mqtt_port: int,
        camera_port: int,
        work_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.bridge_token = bridge_token
        self.printer_ip = printer_ip
        self.serial = serial
        self.access_code = access_code
        self.printer_spec = resolve_printer_model_spec(printer_model)
        self.ftps_port = ftps_port
        self.mqtt_port = mqtt_port
        self.camera_port = camera_port
        self.data_dir = data_dir
        self.work_dir = _resolve_bridge_work_dir(work_dir, data_dir)

    def secrets_to_redact(self) -> list[str]:
        return [s for s in (self.bridge_token, self.access_code) if s and len(s) >= 4]


def create_bridge_http_server(cfg: BridgeConfig) -> ThreadingHTTPServer:
    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Suppress default unredacted HTTP logs on stderr
            return

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            safe_payload = redact_secrets(payload, cfg.secrets_to_redact(), data_dir=cfg.data_dir)
            body = (json.dumps(safe_payload) + "\n").encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_bearer(self) -> bool:
            auth_hdr = self.headers.get("Authorization", "").strip()
            expected = f"Bearer {cfg.bridge_token}"
            if not cfg.bridge_token or not hmac.compare_digest(auth_hdr, expected):
                self._send_json(
                    401,
                    {"ok": False, "error_code": "BRIDGE_UNAUTHORIZED", "message": "Invalid or missing Bearer token."},
                )
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/v1/health":
                self._send_json(200, {"ok": True, "printer_model": cfg.printer_spec.canonical_name})
                return

            if not self._check_bearer():
                return

            try:
                if self.path == "/v1/state":
                    with BambuMqttSession(
                        host=cfg.printer_ip,
                        port=cfg.mqtt_port,
                        serial=cfg.serial,
                        access_code=cfg.access_code,
                    ) as sess:
                        merged, _ = sess.query_pushall_and_merge_deltas()
                    state = parse_mqtt_print_dict_to_live_state(
                        merged,
                        printer_id="bridge",
                        printer_name=cfg.printer_spec.canonical_name,
                        printer_spec=cfg.printer_spec,
                        serial=cfg.serial,
                        transport_mode="local_bridge",
                    )
                    self._send_json(200, {"ok": True, "state": state.to_dict()})
                    return

                if self.path == "/v1/camera":
                    cfg.work_dir.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix="bambu_bridge_cam_", dir=str(cfg.work_dir)) as tmp_d:
                        snap_file = Path(tmp_d) / "snapshot.jpg"
                        cam_res = capture_printer_camera_snapshot(
                            protocol=cfg.printer_spec.camera_protocol,
                            host=cfg.printer_ip,
                            port=cfg.camera_port,
                            access_code=cfg.access_code,
                            output_path=snap_file,
                        )
                        b64 = base64.b64encode(snap_file.read_bytes()).decode("ascii")
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "protocol": cam_res["protocol"],
                            "width": cam_res["width"],
                            "height": cam_res["height"],
                            "jpeg_base64": b64,
                        },
                    )
                    return

                self._send_json(404, {"ok": False, "error_code": "NOT_FOUND", "message": f"Unknown endpoint {self.path!r}"})
            except TransportError as exc:
                self._send_json(400, {"ok": False, "error_code": exc.error_code, "message": exc.message})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error_code": "BRIDGE_INTERNAL_ERROR", "message": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_bearer():
                return

            raw_cl = self.headers.get("Content-Length")
            if raw_cl is None:
                c_len = 0
            else:
                cl_s = raw_cl.strip()
                if not (cl_s.isascii() and cl_s.isdigit()):
                    self.close_connection = True
                    self._send_json(
                        400,
                        {
                            "ok": False,
                            "error_code": "INVALID_CONTENT_LENGTH",
                            "message": f"Invalid Content-Length header {raw_cl!r}.",
                        },
                    )
                    return
                c_len = int(cl_s)

            if c_len > MAX_BRIDGE_BODY_BYTES:
                self.close_connection = True
                self._send_json(
                    413,
                    {
                        "ok": False,
                        "error_code": "PAYLOAD_TOO_LARGE",
                        "message": (
                            f"Request Content-Length ({c_len} bytes) exceeds 256 MiB limit "
                            f"({MAX_BRIDGE_BODY_BYTES} bytes)."
                        ),
                    },
                )
                return

            raw_body = self.rfile.read(c_len) if c_len > 0 else b"{}"
            try:
                doc = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    400,
                    {"ok": False, "error_code": "INVALID_JSON_BODY", "message": f"Invalid UTF-8 JSON body: {exc}"},
                )
                return
            if not isinstance(doc, dict):
                self._send_json(
                    400,
                    {"ok": False, "error_code": "INVALID_JSON_BODY", "message": "Request body must be a JSON object."},
                )
                return

            try:
                if self.path == "/v1/print":
                    receipt = ForensicSliceReceipt.model_validate(doc["receipt"])
                    if receipt.filaments and any(isinstance(f, dict) for f in receipt.filaments):
                        receipt.filaments = [
                            FilamentSlotRequirement.model_validate(f) if isinstance(f, dict) else f
                            for f in receipt.filaments
                        ]
                    options = PrintDispatchOptions.model_validate(doc["options"])
                    if options.human_confirmed is not True or receipt.checks_passed is not True:
                        raise TransportError(
                            "SAFETY_GATE_REJECTED",
                            "Bridge requires human_confirmed=True and checks_passed=True.",
                        )

                    gcode_bytes = base64.b64decode(doc["gcode_3mf_base64"])
                    actual_sha = hashlib.sha256(gcode_bytes).hexdigest().lower()
                    if not hmac.compare_digest(actual_sha, receipt.slice_sha256):
                        raise TransportError(
                            "TAMPERED_3MF_DETECTED",
                            "Bridge detected SHA-256 mismatch on uploaded .gcode.3mf payload!",
                        )

                    with BambuMqttSession(
                        host=cfg.printer_ip,
                        port=cfg.mqtt_port,
                        serial=cfg.serial,
                        access_code=cfg.access_code,
                    ) as mqtt_pre:
                        merged_pre, _ = mqtt_pre.query_pushall_and_merge_deltas()
                        live_state = parse_mqtt_print_dict_to_live_state(
                            merged_pre,
                            printer_id="bridge",
                            printer_name=cfg.printer_spec.canonical_name,
                            printer_spec=cfg.printer_spec,
                            serial=cfg.serial,
                            transport_mode="local_bridge",
                        )
                        mapped_slots, ams_map2 = validate_ams_and_printer_preflight(
                            live_state=live_state,
                            receipt=receipt,
                            use_ams=options.use_ams,
                            ams_slot_mapping=options.ams_slot_mapping,
                        )

                    remote_name = sanitize_remote_3mf_filename(Path(receipt.gcode_3mf_path).name)
                    cfg.work_dir.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix="bambu_bridge_job_", dir=str(cfg.work_dir)) as tmp_d:
                        staged_3mf = Path(tmp_d) / remote_name
                        staged_3mf.write_bytes(gcode_bytes)
                        up_info = upload_gcode_3mf_via_ftps(
                            host=cfg.printer_ip,
                            port=cfg.ftps_port,
                            access_code=cfg.access_code,
                            local_gcode_3mf_path=staged_3mf,
                            remote_filename=remote_name,
                        )

                    proj_cmd = build_project_file_mqtt_command(
                        printer_spec=cfg.printer_spec,
                        receipt=receipt,
                        remote_filename=remote_name,
                        use_ams=options.use_ams,
                        mapped_global_slots=mapped_slots,
                        ams_mapping2=ams_map2,
                        bed_leveling=options.bed_leveling,
                        flow_cali=options.flow_cali,
                        timelapse=options.timelapse,
                        vibration_cali=options.vibration_cali,
                        layer_inspect=options.layer_inspect,
                    )
                    with BambuMqttSession(
                        host=cfg.printer_ip,
                        port=cfg.mqtt_port,
                        serial=cfg.serial,
                        access_code=cfg.access_code,
                    ) as mqtt_pub:
                        mqtt_pub.publish_json(proj_cmd, qos=1)

                    p_inner = proj_cmd["print"]
                    job = PrintJobResult(
                        job_id=f"bridge_job_{receipt.slice_sha256[:10]}",
                        dispatched=True,
                        transport_mode="local_bridge",
                        printer_id=options.printer_id,
                        printer_model=cfg.printer_spec.canonical_name,
                        model_id=cfg.printer_spec.model_id,
                        slice_sha256=receipt.slice_sha256,
                        remote_path_or_export_path=str(up_info["remote_path"]),
                        project_file_url=str(p_inner["url"]),
                        ams_mapping=p_inner.get("ams_mapping"),
                        ams_mapping2=p_inner.get("ams_mapping2"),
                        use_ams=options.use_ams,
                        status="dispatched",
                        message=f"Bridge uploaded {remote_name} via FTPS and dispatched MQTT project_file.",
                    )
                    self._send_json(200, {"ok": True, "job": job.to_dict()})
                    return

                if self.path == "/v1/control":
                    act = str(doc.get("action") or "")
                    val = doc.get("value")
                    mqtt_cmd, qos = build_control_print_mqtt_command(act, val)
                    with BambuMqttSession(
                        host=cfg.printer_ip,
                        port=cfg.mqtt_port,
                        serial=cfg.serial,
                        access_code=cfg.access_code,
                    ) as sess:
                        sess.publish_json(mqtt_cmd, qos=qos)
                    self._send_json(
                        200,
                        {"ok": True, "transport_mode": "local_bridge", "action": act, "value": val, "qos": qos, "dispatched": True},
                    )
                    return

                self._send_json(404, {"ok": False, "error_code": "NOT_FOUND", "message": f"Unknown endpoint {self.path!r}"})
            except TransportError as exc:
                self._send_json(400, {"ok": False, "error_code": exc.error_code, "message": exc.message})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error_code": "BRIDGE_INTERNAL_ERROR", "message": str(exc)})

    return ThreadingHTTPServer((cfg.host, cfg.port), BridgeHandler)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bambu_local_bridge.py",
        description="Authenticated Zero-Dependency Local LAN HTTP-to-FTPS/MQTT/Camera Relay for Antigravity Bambu Lab Plugin.",
    )
    parser.add_argument("--host", default=None, help="Bind host address (default: BAMBU_BRIDGE_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind TCP port (default: BAMBU_BRIDGE_PORT or 18880, or 0 for ephemeral)")
    parser.add_argument("--token", default=None, help="Bridge Bearer token (defaults to BAMBU_BRIDGE_TOKEN env var)")
    parser.add_argument("--printer-ip", default=None, help="Target Bambu printer LAN IP (defaults to BAMBU_PRINTER_IP or 127.0.0.1)")
    parser.add_argument("--serial", default=None, help="Target Bambu printer 15-char Serial Number (defaults to BAMBU_SERIAL / BAMBU_PRINTER_SERIAL)")
    parser.add_argument("--access-code", default=None, help="Target Bambu 8-char LAN Access Code (defaults to BAMBU_LAN_ACCESS_CODE)")
    parser.add_argument("--printer-model", default=None, help="Target Bambu printer model (default: BAMBU_PRINTER_MODEL or 'Bambu Lab P2S')")
    parser.add_argument("--ftps-port", type=int, default=None, help="FTPS port override (defaults to BAMBU_FTPS_PORT or 990)")
    parser.add_argument("--mqtt-port", type=int, default=None, help="MQTT port override (defaults to BAMBU_MQTT_PORT or 8883)")
    parser.add_argument("--camera-port", type=int, default=None, help="Camera port override (defaults to BAMBU_CAMERA_PORT or 322/6000)")
    parser.add_argument("--data-dir", default=None, help="Optional ${PLUGIN_DATA} directory override")
    parser.add_argument("--work-dir", default=None, help="Scoped temporary directory for staged camera/3MF transfers (defaults to ${PLUGIN_DATA}/work)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    model_str = (args.printer_model or os.environ.get("BAMBU_PRINTER_MODEL") or "Bambu Lab P2S").strip()
    spec = resolve_printer_model_spec(model_str)
    default_cam = 322 if spec.camera_protocol == "rtsps_322" else 6000

    token = (args.token or os.environ.get("BAMBU_BRIDGE_TOKEN") or "").strip()
    if not token:
        sys.stderr.write("ERROR: Bridge Bearer token required via BAMBU_BRIDGE_TOKEN env var or --token.\n")
        return 2

    bind_host = (args.host or os.environ.get("BAMBU_BRIDGE_HOST") or "127.0.0.1").strip()
    bind_port = _int_from_arg_or_env(args.port, "BAMBU_BRIDGE_PORT", 18880)
    printer_ip = (args.printer_ip or os.environ.get("BAMBU_PRINTER_IP") or "127.0.0.1").strip()
    serial = (
        args.serial
        or os.environ.get("BAMBU_SERIAL")
        or os.environ.get("BAMBU_PRINTER_SERIAL")
        or "01P00A000000000"
    ).strip()
    access_code = (args.access_code or os.environ.get("BAMBU_LAN_ACCESS_CODE") or "").strip()

    cfg = BridgeConfig(
        host=bind_host,
        port=bind_port,
        bridge_token=token,
        printer_ip=printer_ip,
        serial=serial,
        access_code=access_code,
        printer_model=spec.canonical_name,
        ftps_port=_int_from_arg_or_env(args.ftps_port, "BAMBU_FTPS_PORT", 990),
        mqtt_port=_int_from_arg_or_env(args.mqtt_port, "BAMBU_MQTT_PORT", 8883),
        camera_port=_int_from_arg_or_env(args.camera_port, "BAMBU_CAMERA_PORT", default_cam),
        work_dir=args.work_dir,
        data_dir=args.data_dir,
    )

    server = create_bridge_http_server(cfg)
    bound_host, bound_port = server.server_address[:2]
    sys.stdout.write(
        json.dumps(
            {
                "status": "listening",
                "bridge_url": f"http://{bound_host}:{bound_port}",
                "printer_model": cfg.printer_spec.canonical_name,
                "printer_ip": cfg.printer_ip,
            }
        )
        + "\n"
    )
    sys.stdout.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
