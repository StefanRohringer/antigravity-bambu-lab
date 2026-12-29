"""Multi-transport manager (`lan_direct`, `local_bridge`, `offline_3mf`, `cloud_readonly`), Air-Gap export, and `gedruckt` calibration."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import math
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..env_bootstrap import resolve_plugin_paths
from ..models import (
    DEFAULT_PRINTER_ID,
    TRANSPORT_MODES,
    ForensicSliceReceipt,
    PrintDispatchOptions,
    PrinterConfig,
    PrinterLiveState,
    PrintJobResult,
    PrintOutcomeRecord,
    parse_duration_seconds,
    parse_weight_grams,
)
from ..secret_store import (
    SecretStoreError,
    delete_secret,
    get_printer_credentials,
    load_printer_config,
    normalize_secret_key,
    save_printer_config,
    store_secret,
)
from ..slicer_pipeline.fleet_registry import resolve_printer_model_spec
from .camera_client import capture_printer_camera_snapshot
from .errors import TransportError
from .ftps_client import sanitize_remote_3mf_filename, upload_gcode_3mf_via_ftps
from .mqtt_client import (
    PLACEHOLDER_SERIAL,
    BambuMqttSession,
    build_control_print_mqtt_command,
    build_project_file_mqtt_command,
    parse_mqtt_print_dict_to_live_state,
    validate_ams_and_printer_preflight,
)
from .ssdp_discovery import probe_bambu_tls_printer

_SAFE_PART_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VALID_OUTCOME_STATUSES: frozenset[str] = frozenset(
    {"ok", "fehl", "success", "passed", "good", "done", "completed", "failed", "fail", "error", "fit_issue"}
)


def load_verified_receipt(slice_sha256: str, *, data_dir: str | Path | None = None) -> ForensicSliceReceipt:
    """Load `${PLUGIN_DATA}/receipts/<slice_sha256>.json` and re-verify on-disk `.gcode.3mf` SHA-256."""
    if not isinstance(slice_sha256, str) or not _SHA256_HEX_RE.fullmatch(slice_sha256.strip()):
        raise TransportError("INVALID_SLICE_SHA256", f"Invalid slice_sha256 {slice_sha256!r}: must be a 64-char hex SHA-256.")
    sha_norm = slice_sha256.strip().lower()
    paths = resolve_plugin_paths(data_dir, initialize=True)
    receipt_file = paths.receipts_dir / f"{sha_norm}.json"
    if not receipt_file.is_file():
        raise TransportError("RECEIPT_NOT_FOUND", f"No verified ForensicSliceReceipt found for slice_sha256={sha_norm}.")

    try:
        receipt = ForensicSliceReceipt.model_validate_json(receipt_file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise TransportError("CORRUPT_RECEIPT", f"Corrupt ForensicSliceReceipt JSON for {sha_norm}: {exc}") from exc

    if not hmac.compare_digest(receipt.slice_sha256, sha_norm) or receipt.checks_passed is not True:
        raise TransportError("UNVERIFIED_RECEIPT", f"Receipt {sha_norm} did not pass forensic checks.")

    gcode_path = Path(receipt.gcode_3mf_path)
    if not gcode_path.is_file():
        raise TransportError("TAMPERED_OR_MISSING_3MF", f"Verified .gcode.3mf file is missing on disk: {gcode_path}")

    actual_sha = hashlib.sha256(gcode_path.read_bytes()).hexdigest().lower()
    if not hmac.compare_digest(actual_sha, sha_norm):
        raise TransportError(
            "TAMPERED_3MF_DETECTED",
            f"SAFETY BLOCK: .gcode.3mf on disk no longer matches verified slice_sha256 ({actual_sha} != {sha_norm})!",
        )
    return receipt


def configure_printer_profile(
    *,
    printer_id: str = DEFAULT_PRINTER_ID,
    printer_model: str | None = None,
    transport_mode: str | None = None,
    printer_ip: str | None = None,
    serial: str | None = None,
    access_code_env: str | None = None,
    bridge_url: str | None = None,
    bridge_token_env: str = "BAMBU_BRIDGE_TOKEN",
    export_dir: str | None = None,
    ams_enabled: bool | None = None,
    nozzle_diameter_mm: float | None = None,
    ftps_port: int | None = None,
    mqtt_port: int | None = None,
    camera_port: int | None = None,
    rotate_access_code: bool = False,
    prompt_access_code_gui: bool = False,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and persist a redacted Bambu Lab printer profile + vault/rotate secrets (via env or local masked GUI)."""
    import os

    from .local_pairing import prompt_local_access_code_dialog, resolve_env_access_code

    try:
        norm_pid = normalize_secret_key(printer_id)
    except ValueError as exc:
        raise TransportError("INVALID_PRINTER_ID", str(exc)) from exc

    prior_cfg: dict[str, Any] = {}
    if rotate_access_code or prompt_access_code_gui:
        with contextlib.suppress(Exception):
            prior_cfg = load_printer_config(norm_pid, data_dir=data_dir, include_serial=True) or {}

    eff_printer_model = printer_model if (isinstance(printer_model, str) and printer_model.strip()) else str(prior_cfg.get("printer_model") or "Bambu Lab P2S")
    if transport_mode is not None:
        eff_mode_raw = transport_mode
    elif prior_cfg.get("transport_mode") in TRANSPORT_MODES:
        eff_mode_raw = str(prior_cfg["transport_mode"])
    elif prompt_access_code_gui and (printer_ip or prior_cfg.get("printer_ip")):
        eff_mode_raw = "lan_direct"
    else:
        eff_mode_raw = "offline_3mf"

    if not isinstance(eff_mode_raw, str) or eff_mode_raw.strip().lower() not in TRANSPORT_MODES:
        raise TransportError(
            "INVALID_TRANSPORT_MODE",
            f"Invalid transport_mode {eff_mode_raw!r}. Supported modes: {', '.join(TRANSPORT_MODES)}.",
        )
    mode_norm = eff_mode_raw.strip().lower()

    try:
        spec = resolve_printer_model_spec(eff_printer_model)
    except ValueError as exc:
        raise TransportError("UNKNOWN_PRINTER_MODEL", str(exc)) from exc

    eff_noz_raw = nozzle_diameter_mm if nozzle_diameter_mm is not None else prior_cfg.get("nozzle_diameter_mm", 0.4)
    if isinstance(eff_noz_raw, bool) or not isinstance(eff_noz_raw, (int, float)):
        raise TransportError("INVALID_NOZZLE_DIAMETER", "`nozzle_diameter_mm` must be a number.")
    noz_f = round(float(eff_noz_raw), 2)
    if all(abs(noz_f - sn) > 0.01 for sn in spec.supported_nozzles_mm):
        raise TransportError(
            "UNSUPPORTED_NOZZLE_DIAMETER",
            f"Nozzle diameter {noz_f} mm is not supported on {spec.canonical_name} (supported: {spec.supported_nozzles_mm}).",
        )

    exp_dir_str: str | None = None
    eff_export_raw = export_dir if export_dir is not None else prior_cfg.get("export_dir")
    if eff_export_raw is not None and str(eff_export_raw).strip():
        exp_p = Path(str(eff_export_raw).strip()).expanduser().resolve(strict=False)
        paths = resolve_plugin_paths(data_dir, initialize=True)
        if exp_p == paths.plugin_root or paths.plugin_root in exp_p.parents:
            raise TransportError("IMMUTABLE_PLUGIN_ROOT", "export_dir must not reside inside immutable PLUGIN_ROOT.")
        exp_p.mkdir(parents=True, exist_ok=True)
        exp_dir_str = str(exp_p)

    if rotate_access_code:
        try:
            delete_secret(f"{norm_pid}.access_code", data_dir=data_dir)
            delete_secret(f"{norm_pid}.lan_access_code", data_dir=data_dir)
        except SecretStoreError as exc:
            raise TransportError("SECRET_STORE_ERROR", str(exc)) from exc

    eff_ip = (
        printer_ip.strip()
        if isinstance(printer_ip, str) and printer_ip.strip()
        else (str(prior_cfg["printer_ip"]).strip() if prior_cfg.get("printer_ip") else None)
    )
    eff_serial = (
        serial.strip()
        if isinstance(serial, str) and serial.strip()
        else (str(prior_cfg["serial"]).strip() if prior_cfg.get("serial") else None)
    )
    eff_ams = bool(ams_enabled) if ams_enabled is not None else bool(prior_cfg.get("ams_enabled", True))
    eff_ac_env = (
        access_code_env.strip()
        if isinstance(access_code_env, str) and access_code_env.strip()
        else ("BAMBU_LAN_ACCESS_CODE" if prompt_access_code_gui else str(prior_cfg.get("access_code_env") or "BAMBU_LAN_ACCESS_CODE"))
    )

    cfg_payload: dict[str, Any] = {
        "printer_id": norm_pid,
        "printer_model": spec.canonical_name,
        "model_id": spec.model_id,
        "transport_mode": mode_norm,
        "printer_ip": eff_ip,
        "serial": eff_serial,
        "access_code_env": eff_ac_env,
        "bridge_url": (
            bridge_url.strip().rstrip("/")
            if isinstance(bridge_url, str) and bridge_url.strip()
            else (str(prior_cfg["bridge_url"]).strip() if prior_cfg.get("bridge_url") else None)
        ),
        "bridge_token_env": (bridge_token_env or "BAMBU_BRIDGE_TOKEN").strip(),
        "export_dir": exp_dir_str,
        "ams_enabled": eff_ams,
        "nozzle_diameter_mm": noz_f,
        "bed_type": spec.default_bed_type,
        "ftps_port": ftps_port if ftps_port is not None else prior_cfg.get("ftps_port"),
        "mqtt_port": mqtt_port if mqtt_port is not None else prior_cfg.get("mqtt_port"),
        "camera_port": camera_port if camera_port is not None else prior_cfg.get("camera_port"),
    }
    if (
        mode_norm == "lan_direct"
        and cfg_payload["printer_ip"]
        and (cfg_payload["serial"] is None or "*" in str(cfg_payload["serial"]))
        and (cfg_payload["printer_ip"] not in ("127.0.0.1", "localhost") or cfg_payload["mqtt_port"] is not None)
    ):
        try:
            probed = probe_bambu_tls_printer(
                cfg_payload["printer_ip"],
                port=cfg_payload["mqtt_port"] or 8883,
                timeout_seconds=0.8,
            )
            if probed is not None:
                cfg_payload["serial"] = probed[0]
        except Exception:
            pass

    pairing_method: str | None = None
    if prompt_access_code_gui:
        gui_code, pairing_method = prompt_local_access_code_dialog(
            printer_model=spec.canonical_name,
            printer_ip=eff_ip,
        )
        if gui_code:
            cfg_payload["access_code"] = gui_code
            cfg_payload["access_code_env"] = (
                access_code_env.strip()
                if isinstance(access_code_env, str) and access_code_env.strip()
                else "BAMBU_LAN_ACCESS_CODE"
            )

    if "access_code" not in cfg_payload:
        env_ac, _ = resolve_env_access_code(cfg_payload["access_code_env"], os.environ)
        if env_ac:
            cfg_payload["access_code"] = env_ac

    env_bt = os.environ.get(cfg_payload["bridge_token_env"], "").strip() or os.environ.get("BAMBU_BRIDGE_TOKEN", "").strip()
    if env_bt:
        cfg_payload["bridge_token"] = env_bt

    try:
        saved = save_printer_config(cfg_payload, printer_id=norm_pid, data_dir=data_dir)
    except SecretStoreError as exc:
        raise TransportError("SECRET_STORE_ERROR", str(exc)) from exc

    if pairing_method is not None:
        saved["pairing_dialog_status"] = pairing_method
    return saved


_LAN_AUTH_ERROR_CODES: frozenset[str] = frozenset(
    {"MQTT_AUTH_FAILED", "FTPS_AUTH_FAILED", "CAMERA_AUTH_FAILED"}
)


def _run_lan_with_code_rotation(
    cfg: PrinterConfig,
    creds: dict[str, str | None],
    data_dir: str | Path | None,
    operation_fn: Any,
) -> Any:
    """Execute `operation_fn(access_code)` with automatic hot-rotation across env vars."""
    import os

    from .local_pairing import resolve_env_access_code

    env_name = (cfg.access_code_env or "BAMBU_LAN_ACCESS_CODE").strip()
    env_code, _ = resolve_env_access_code(env_name, os.environ)
    primary_code = (creds.get("access_code") or "").strip() or (env_code or "")
    if not primary_code:
        raise TransportError(
            "MISSING_LAN_ACCESS_CODE",
            (
                "Missing Bambu LAN Access Code. On local Desktop (Linux/macOS), call "
                f"bambu_configure_printer(printer_id={cfg.printer_id!r}, prompt_access_code_gui=True) "
                "to enter the 8-character code in a masked native window with zero App restart "
                "(or run `python3 -B ~/.gemini/config/plugins/bambu-lab/scripts/bambu_mcp_server.py --set-access-code`; never paste in chat)."
            ),
        )
    try:
        return operation_fn(primary_code)
    except TransportError as exc:
        if exc.error_code not in _LAN_AUTH_ERROR_CODES:
            raise
        if env_code and env_code != primary_code:
            res = operation_fn(env_code)
            with contextlib.suppress(Exception):
                store_secret(f"{cfg.printer_id}.access_code", env_code, data_dir=data_dir)
            return res
        raise TransportError(
            exc.error_code,
            (
                f"{exc.message} If the 8-character LAN Access Code was changed on the Bambu printer touchscreen, "
                f"call bambu_configure_printer(printer_id={cfg.printer_id!r}, rotate_access_code=True, prompt_access_code_gui=True) "
                "to enter the new code in a masked window immediately with zero App restart."
            ),
        ) from exc


def _dict_to_printer_config(raw: dict[str, Any]) -> PrinterConfig:
    allowed = set(PrinterConfig.model_fields.keys())
    filtered = {k: v for k, v in raw.items() if k in allowed}
    return PrinterConfig.model_validate(filtered)


def _resolve_active_config(printer_id: str, data_dir: str | Path | None) -> tuple[PrinterConfig, dict[str, str | None]]:
    try:
        norm_pid = normalize_secret_key(printer_id)
        cfg_raw = load_printer_config(norm_pid, data_dir=data_dir, include_serial=True)
    except SecretStoreError as exc:
        raise TransportError("CORRUPT_PRINTER_CONFIG", str(exc)) from exc
    except ValueError as exc:
        raise TransportError("INVALID_PRINTER_ID", str(exc)) from exc

    if cfg_raw is None:
        if norm_pid != DEFAULT_PRINTER_ID:
            raise TransportError("PRINTER_NOT_CONFIGURED", f"Printer profile {printer_id!r} is not configured.")
        cfg = PrinterConfig(printer_id=DEFAULT_PRINTER_ID)
    else:
        cfg = _dict_to_printer_config(cfg_raw)

    try:
        creds = get_printer_credentials(norm_pid, data_dir=data_dir)
    except SecretStoreError as exc:
        raise TransportError("SECRET_STORE_ERROR", str(exc)) from exc
    return cfg, creds


def _bridge_http_request(
    cfg: PrinterConfig,
    creds: dict[str, str | None],
    method: str,
    endpoint: str,
    body_obj: dict[str, Any] | None = None,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    if not cfg.bridge_url:
        raise TransportError("MISSING_BRIDGE_URL", "bridge_url is required when transport_mode='local_bridge'.")
    token = (creds.get("bridge_token") or "").strip()
    url = f"{cfg.bridge_url.rstrip('/')}/{endpoint.lstrip('/')}"
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data: bytes | None = None
    if body_obj is not None:
        data = json.dumps(body_obj).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        if exc.code in (401, 403):
            raise TransportError(
                "BRIDGE_AUTH_FAILED",
                f"Local bridge returned HTTP {exc.code} Unauthorized (verify BAMBU_BRIDGE_TOKEN).",
            ) from exc
        try:
            err_doc = json.loads(err_body)
            if isinstance(err_doc, dict) and err_doc.get("message"):
                raise TransportError(str(err_doc.get("error_code") or "BRIDGE_REMOTE_ERROR"), str(err_doc["message"])) from exc
        except json.JSONDecodeError:
            pass
        raise TransportError("BRIDGE_HTTP_ERROR", f"Local bridge HTTP {exc.code} error on {endpoint}.") from exc
    except urllib.error.URLError as exc:
        raise TransportError("BRIDGE_UNREACHABLE", f"Unable to connect to local bridge at {cfg.bridge_url}.") from exc


def get_printer_live_state(
    printer_id: str = DEFAULT_PRINTER_ID,
    *,
    data_dir: str | Path | None = None,
) -> PrinterLiveState:
    """Query live printer state across `lan_direct`, `local_bridge`, `offline_3mf`, and `cloud_readonly`."""
    cfg, creds = _resolve_active_config(printer_id, data_dir)
    spec = resolve_printer_model_spec(cfg.printer_model)

    if cfg.transport_mode == "offline_3mf":
        paths = resolve_plugin_paths(data_dir, initialize=True)
        exp_dir = str(cfg.export_dir or paths.export_dir)
        return PrinterLiveState(
            printer_id=cfg.printer_id,
            connected=False,
            transport_mode="offline_3mf",
            printer_name=spec.canonical_name,
            printer_model=spec.canonical_name,
            model_id=spec.model_id,
            serial_masked=cfg.serial_masked,
            gcode_state="OFFLINE",
            stage_code=-1,
            stage_name="airgap_offline_3mf",
            developer_mode_ready=False,
            signature_required=False,
            guidance_message=f"Air-Gap offline_3mf mode active; verified .gcode.3mf plates export to {exp_dir}.",
        )

    if cfg.transport_mode == "cloud_readonly":
        has_tok = bool((creds.get("cloud_token") or "").strip())
        return PrinterLiveState(
            printer_id=cfg.printer_id,
            connected=has_tok,
            transport_mode="cloud_readonly",
            printer_name=spec.canonical_name,
            printer_model=spec.canonical_name,
            model_id=spec.model_id,
            serial_masked=cfg.serial_masked,
            gcode_state="IDLE" if has_tok else "OFFLINE",
            stage_code=-1,
            stage_name="cloud_readonly",
            developer_mode_ready=False,
            signature_required=True,
            guidance_message=(
                "Bambu Cloud read-only telemetry mode (post-2025 Bambu Cloud X.509 command signing blocks third-party "
                "cloud print starts; use lan_direct, local_bridge, or offline_3mf to print)."
            ),
        )

    if cfg.transport_mode == "local_bridge":
        doc = _bridge_http_request(cfg, creds, "GET", "/v1/state")
        state_payload = doc.get("state", doc)
        state = PrinterLiveState.model_validate(state_payload)
        state.transport_mode = "local_bridge"
        state.printer_id = cfg.printer_id
        return state

    # lan_direct
    host = cfg.effective_host()
    if not host:
        raise TransportError("MISSING_PRINTER_IP", f"Printer {cfg.printer_id!r} is in lan_direct mode without printer_ip.")

    def _query_lan_state(cur_code: str) -> PrinterLiveState:
        with BambuMqttSession(
            host=host,
            port=cfg.effective_mqtt_port(8883),
            serial=creds.get("serial") or cfg.serial or PLACEHOLDER_SERIAL,
            access_code=cur_code,
        ) as sess:
            merged_print, _ = sess.query_pushall_and_merge_deltas()
            eff_serial = sess.serial

        return parse_mqtt_print_dict_to_live_state(
            merged_print,
            printer_id=cfg.printer_id,
            printer_name=spec.canonical_name,
            printer_spec=spec,
            serial=creds.get("serial") or cfg.serial or (eff_serial if eff_serial != PLACEHOLDER_SERIAL else None),
            transport_mode="lan_direct",
        )

    return _run_lan_with_code_rotation(cfg, creds, data_dir, _query_lan_state)


def capture_camera_snapshot_for_printer(
    printer_id: str = DEFAULT_PRINTER_ID,
    output_path: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Capture live JPEG snapshot via `:322` RTSPS, `:6000` TLS binary, `local_bridge`, or clean `offline_3mf` notice."""
    cfg, creds = _resolve_active_config(printer_id, data_dir)
    spec = resolve_printer_model_spec(cfg.printer_model)
    paths = resolve_plugin_paths(data_dir, initialize=True)

    if output_path is not None and str(output_path).strip():
        out_p = Path(str(output_path).strip()).expanduser().resolve(strict=False)
    else:
        out_p = (paths.work_dir / f"camera_{cfg.printer_id}_snapshot.jpg").resolve(strict=False)
    if out_p == paths.plugin_root or paths.plugin_root in out_p.parents:
        raise TransportError("IMMUTABLE_PLUGIN_ROOT", "Camera snapshot output_path must not reside inside PLUGIN_ROOT.")

    if cfg.transport_mode in {"offline_3mf", "cloud_readonly"}:
        return {
            "available": False,
            "transport_mode": cfg.transport_mode,
            "printer_id": cfg.printer_id,
            "printer_model": spec.canonical_name,
            "protocol": spec.camera_protocol,
            "snapshot_path": None,
            "message": (
                f"Live LAN camera stream is unavailable in {cfg.transport_mode} mode; "
                "visually inspect the physical build plate before starting the print."
            ),
        }

    if cfg.transport_mode == "local_bridge":
        doc = _bridge_http_request(cfg, creds, "GET", "/v1/camera")
        b64_jpg = str(doc.get("jpeg_base64") or "")
        if not b64_jpg:
            raise TransportError("CORRUPT_CAMERA_FRAME", "Local bridge returned empty camera frame.")
        jpg_bytes = base64.b64decode(b64_jpg)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(jpg_bytes)
        return {
            "available": True,
            "transport_mode": "local_bridge",
            "printer_id": cfg.printer_id,
            "printer_model": spec.canonical_name,
            "protocol": doc.get("protocol", spec.camera_protocol),
            "snapshot_path": str(out_p),
            "width": doc.get("width", 0),
            "height": doc.get("height", 0),
            "bytes": len(jpg_bytes),
        }

    # lan_direct: optionally check MQTT ipcam.rtsp_url=="disable" first if MQTT port is reachable
    host = cfg.effective_host()
    if not host:
        raise TransportError("MISSING_PRINTER_IP", "Printer IP is required for LAN camera snapshot.")

    import os

    default_cam_port = 322 if spec.camera_protocol == "rtsps_322" else 6000
    if cfg.camera_port is not None:
        cam_port = cfg.camera_port
    else:
        proto_env_var = "BAMBU_RTSPS_PORT" if spec.camera_protocol == "rtsps_322" else "BAMBU_TLS_CAMERA_PORT"
        raw_proto_port = os.environ.get(proto_env_var, "").strip()
        if raw_proto_port.isascii() and raw_proto_port.isdigit() and 1 <= int(raw_proto_port) <= 65535:
            cam_port = int(raw_proto_port)
        else:
            cam_port = cfg.effective_camera_port(default_cam_port)

    def _capture_lan_cam(cur_code: str) -> dict[str, Any]:
        if spec.camera_protocol == "rtsps_322":
            try:
                with BambuMqttSession(
                    host=host,
                    port=cfg.effective_mqtt_port(8883),
                    serial=creds.get("serial") or cfg.serial or "01P00A000000000",
                    access_code=cur_code,
                    timeout_seconds=2.5,
                ) as sess:
                    _, ipcam_info = sess.query_pushall_and_merge_deltas(drain_window_s=0.06)
                    if str(ipcam_info.get("rtsp_url") or "").strip().lower() == "disable":
                        raise TransportError(
                            "CAMERA_LIVEVIEW_DISABLED",
                            f"{spec.canonical_name} reports ipcam.rtsp_url='disable'. Enable 'Settings -> LAN Only -> LAN Only Liveview' "
                            "(LAN Mode Liveview) on the printer touchscreen.",
                        )
            except TransportError as exc:
                if exc.error_code == "CAMERA_LIVEVIEW_DISABLED":
                    raise
                # If MQTT wasn't running during an isolated camera-only test, proceed directly to the camera port!

        cam_res = capture_printer_camera_snapshot(
            protocol=spec.camera_protocol,
            host=host,
            port=cam_port,
            access_code=cur_code,
            output_path=out_p,
        )
        return {
            "available": True,
            "transport_mode": "lan_direct",
            "printer_id": cfg.printer_id,
            "printer_model": spec.canonical_name,
            **cam_res,
        }

    return _run_lan_with_code_rotation(cfg, creds, data_dir, _capture_lan_cam)


def start_verified_print(
    options: PrintDispatchOptions,
    *,
    data_dir: str | Path | None = None,
) -> PrintJobResult:
    """Enforce defense-in-depth `human_confirmed == True` + receipt integrity + pre-flight checks, then dispatch print."""
    if options.human_confirmed is not True:
        raise TransportError(
            "HUMAN_CONFIRMATION_REQUIRED",
            "SAFETY BLOCK: bambu_start_print requires explicit `human_confirmed=True` after user approval of the Safety Card.",
        )

    receipt = load_verified_receipt(options.slice_sha256, data_dir=data_dir)
    cfg, creds = _resolve_active_config(options.printer_id, data_dir)
    spec = resolve_printer_model_spec(cfg.printer_model)

    if cfg.transport_mode == "cloud_readonly":
        raise TransportError(
            "CLOUD_PRINT_UNSUPPORTED",
            "transport_mode='cloud_readonly' supports telemetry only because post-2025 Bambu Cloud firmware enforces "
            "proprietary X.509 command signing. Switch to 'lan_direct', 'local_bridge', or 'offline_3mf'.",
        )

    if cfg.transport_mode == "offline_3mf":
        part_id = options.part_id or Path(receipt.gcode_3mf_path).name.split(".", 1)[0]
        exp_res = export_offline_3mf_bundle(
            slice_sha256=receipt.slice_sha256,
            part_id=part_id,
            version=1,
            export_dir=options.export_dir or cfg.export_dir,
            data_dir=data_dir,
        )
        return PrintJobResult(
            job_id=f"{part_id}_v1",
            dispatched=True,
            transport_mode="offline_3mf",
            printer_id=cfg.printer_id,
            printer_model=spec.canonical_name,
            model_id=spec.model_id,
            slice_sha256=receipt.slice_sha256,
            remote_path_or_export_path=exp_res["gcode_3mf_export_path"],
            use_ams=options.use_ams,
            status="exported_offline_3mf",
            message=f"Verified Air-Gap .gcode.3mf exported to {exp_res['gcode_3mf_export_path']}.",
        )

    if cfg.transport_mode == "local_bridge":
        gcode_b64 = base64.b64encode(Path(receipt.gcode_3mf_path).read_bytes()).decode("ascii")
        resp = _bridge_http_request(
            cfg,
            creds,
            "POST",
            "/v1/print",
            {
                "receipt": receipt.to_dict(),
                "gcode_3mf_base64": gcode_b64,
                "options": options.to_dict(),
            },
            timeout=45.0,
        )
        job_payload = resp.get("job", resp)
        job_res = PrintJobResult.model_validate(job_payload)
        job_res.transport_mode = "local_bridge"
        job_res.printer_id = cfg.printer_id
        return job_res

    # lan_direct: 1) MQTT pre-flight check FIRST -> 2) FTPS upload -> 3) MQTT print.project_file
    host = cfg.effective_host()
    if not host:
        raise TransportError("MISSING_PRINTER_IP", "printer_ip is required for lan_direct printing.")
    serial = creds.get("serial") or cfg.serial or PLACEHOLDER_SERIAL

    def _dispatch_lan_print(cur_code: str) -> PrintJobResult:
        with BambuMqttSession(
            host=host,
            port=cfg.effective_mqtt_port(8883),
            serial=serial,
            access_code=cur_code,
        ) as mqtt_pre:
            eff_serial = mqtt_pre.serial
            merged_pre, _ = mqtt_pre.query_pushall_and_merge_deltas()
            live_state = parse_mqtt_print_dict_to_live_state(
                merged_pre,
                printer_id=cfg.printer_id,
                printer_name=spec.canonical_name,
                printer_spec=spec,
                serial=eff_serial,
                transport_mode="lan_direct",
            )
            mapped_slots, ams_map2 = validate_ams_and_printer_preflight(
                live_state=live_state,
                receipt=receipt,
                use_ams=options.use_ams,
                ams_slot_mapping=options.ams_slot_mapping,
            )

        raw_sdcard = merged_pre.get("sdcard")
        sdcard_present: bool | None = raw_sdcard if isinstance(raw_sdcard, bool) else None
        remote_name = sanitize_remote_3mf_filename(Path(receipt.gcode_3mf_path).name)
        upload_info = upload_gcode_3mf_via_ftps(
            host=host,
            port=cfg.effective_ftps_port(990),
            access_code=cur_code,
            local_gcode_3mf_path=Path(receipt.gcode_3mf_path),
            remote_filename=remote_name,
            sdcard_present=sdcard_present,
        )

        project_cmd = build_project_file_mqtt_command(
            printer_spec=spec,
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
            remote_path=str(upload_info["remote_path"]),
        )

        with BambuMqttSession(
            host=host,
            port=cfg.effective_mqtt_port(8883),
            serial=eff_serial,
            access_code=cur_code,
        ) as mqtt_pub:
            mqtt_pub.publish_json(project_cmd, qos=1)

        p_inner = project_cmd["print"]
        return PrintJobResult(
            job_id=f"job_{receipt.slice_sha256[:10]}",
            dispatched=True,
            transport_mode="lan_direct",
            printer_id=cfg.printer_id,
            printer_model=spec.canonical_name,
            model_id=spec.model_id,
            slice_sha256=receipt.slice_sha256,
            remote_path_or_export_path=str(upload_info["remote_path"]),
            project_file_url=str(p_inner["url"]),
            ams_mapping=p_inner.get("ams_mapping"),
            ams_mapping2=p_inner.get("ams_mapping2"),
            use_ams=options.use_ams,
            status="dispatched",
            message=f"Uploaded {remote_name} via Implicit FTPS and started print on {spec.canonical_name}.",
        )

    return _run_lan_with_code_rotation(cfg, creds, data_dir, _dispatch_lan_print)


def control_active_print(
    action: str,
    printer_id: str = DEFAULT_PRINTER_ID,
    value: str | int | list[int] | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Execute QoS-1 print control (`pause`, `resume`, `stop`, `set_speed`, `light_on`, `light_off`, `skip_objects`)."""
    mqtt_cmd, qos = build_control_print_mqtt_command(action, value)
    cfg, creds = _resolve_active_config(printer_id, data_dir)

    if cfg.transport_mode == "cloud_readonly":
        raise TransportError(
            "CLOUD_CONTROL_UNSUPPORTED",
            "transport_mode='cloud_readonly' cannot send control commands; switch to 'lan_direct' or 'local_bridge'.",
        )
    if cfg.transport_mode == "offline_3mf":
        raise TransportError(
            "OFFLINE_MODE_NO_LIVE_CONTROL",
            "transport_mode='offline_3mf' is Air-Gap file mode with no live network printer connection.",
        )

    if cfg.transport_mode == "local_bridge":
        return _bridge_http_request(
            cfg,
            creds,
            "POST",
            "/v1/control",
            {"action": action.strip().lower(), "value": value},
        )

    host = cfg.effective_host()
    if not host:
        raise TransportError("MISSING_PRINTER_IP", "printer_ip is required for lan_direct control.")
    serial = creds.get("serial") or cfg.serial or "01P00A000000000"

    def _publish_lan_control(cur_code: str) -> dict[str, Any]:
        with BambuMqttSession(
            host=host,
            port=cfg.effective_mqtt_port(8883),
            serial=serial,
            access_code=cur_code,
        ) as sess:
            sess.publish_json(mqtt_cmd, qos=qos)

        return {
            "printer_id": cfg.printer_id,
            "transport_mode": "lan_direct",
            "action": action.strip().lower(),
            "value": value,
            "qos": qos,
            "dispatched": True,
        }

    return _run_lan_with_code_rotation(cfg, creds, data_dir, _publish_lan_control)


def _launch_local_bambu_studio(gcode_3mf_path: Path, data_dir: str | Path | None) -> dict[str, Any]:
    """Open an exported `.gcode.3mf` detached in local Bambu Studio (or OrcaSlicer fallback) on Linux/macOS."""
    import os
    import sys

    from ..env_bootstrap import discover_binaries

    bins = discover_binaries(data_dir)
    slicer_bin = bins.get("bambu-studio") or bins.get("orca-slicer")
    if sys.platform == "darwin":
        for app_path in (Path("/Applications/Bambu Studio.app"), Path("/Applications/BambuStudio.app")):
            if app_path.exists():
                try:
                    subprocess.Popen(
                        ["open", "-a", str(app_path), str(gcode_3mf_path)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return {"opened": True, "binary": str(app_path)}
                except OSError as exc:
                    return {"opened": False, "reason": f"macOS open failed: {exc}"}

    if not slicer_bin:
        return {"opened": False, "reason": "Local Bambu Studio / OrcaSlicer binary not found."}

    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return {"opened": False, "binary": str(slicer_bin), "reason": "No local GUI DISPLAY/WAYLAND_DISPLAY detected."}

    try:
        subprocess.Popen(
            [str(slicer_bin), str(gcode_3mf_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"opened": True, "binary": str(slicer_bin)}
    except OSError as exc:
        return {"opened": False, "binary": str(slicer_bin), "reason": str(exc)}


def build_bambu_connect_import_url(gcode_3mf_path: Path, display_name: str | None = None) -> str:
    """Build official Bambu Connect URL (`bambu-connect://import-file?path=...&name=...&version=1.0.0`)."""
    import urllib.parse

    abs_p = str(gcode_3mf_path.resolve(strict=False))
    raw_name = display_name if (isinstance(display_name, str) and display_name.strip()) else gcode_3mf_path.name
    for suf in (".gcode.3mf", ".3mf"):
        if raw_name.lower().endswith(suf):
            raw_name = raw_name[: -len(suf)]
            break
    clean_name = raw_name.strip() or "Model"
    enc_path = urllib.parse.quote(abs_p, safe="")
    enc_name = urllib.parse.quote(clean_name, safe="")
    return f"bambu-connect://import-file?path={enc_path}&name={enc_name}&version=1.0.0"


def _launch_bambu_connect_url(connect_url: str) -> dict[str, Any]:
    """Dispatch `bambu-connect://import-file?...` via OS URL handler (macOS `open` / Linux `xdg-open`)."""
    import sys

    opener = shutil.which("open") if sys.platform == "darwin" else shutil.which("xdg-open")
    if not opener:
        return {
            "opened": False,
            "url": connect_url,
            "reason": "No desktop URL handler found (Bambu Connect currently supports macOS 13+ & Windows; on Linux use open_in_bambu_studio=True or lan_direct Developer Mode).",
        }
    try:
        proc = subprocess.Popen(
            [opener, connect_url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"opened": True, "opener": opener, "pid": proc.pid, "url": connect_url}
    except OSError as exc:
        return {"opened": False, "opener": opener, "url": connect_url, "reason": str(exc)}


def export_offline_3mf_bundle(
    slice_sha256: str,
    part_id: str,
    version: int = 1,
    export_dir: str | Path | None = None,
    upload_gdrive_folder_id: str | None = None,
    open_in_bambu_studio: bool = False,
    open_in_bambu_connect: bool = False,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Export verified `<part_id>_v<version>.gcode.3mf` (+ `.stl`) into `druckdateien/` (Air-Gap / Bambu Studio / Bambu Connect handoff)."""
    if not isinstance(part_id, str) or not part_id.strip():
        raise TransportError("INVALID_PART_ID", "`part_id` must be a non-empty identifier (e.g. 'P007').")
    clean_pid = part_id.strip()
    if ".." in clean_pid or "/" in clean_pid or "\\" in clean_pid or not _SAFE_PART_ID_RE.fullmatch(clean_pid):
        raise TransportError(
            "INVALID_PART_ID",
            f"Invalid part_id {part_id!r}: path traversal and special characters are prohibited.",
        )

    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise TransportError("INVALID_VERSION", f"`version` must be an integer >= 1 (got {version!r}).")

    receipt = load_verified_receipt(slice_sha256, data_dir=data_dir)
    paths = resolve_plugin_paths(data_dir, initialize=True)

    if export_dir is not None and str(export_dir).strip():
        target_dir = Path(str(export_dir).strip()).expanduser().resolve(strict=False)
    else:
        cfg_raw = load_printer_config(DEFAULT_PRINTER_ID, data_dir=data_dir)
        cfg_exp = cfg_raw.get("export_dir") if isinstance(cfg_raw, dict) else None
        target_dir = Path(str(cfg_exp)).resolve(strict=False) if cfg_exp else paths.export_dir

    if target_dir == paths.plugin_root or paths.plugin_root in target_dir.parents:
        raise TransportError("IMMUTABLE_PLUGIN_ROOT", "export_dir must not reside inside immutable PLUGIN_ROOT.")
    target_dir.mkdir(parents=True, exist_ok=True)

    src_3mf = Path(receipt.gcode_3mf_path)
    dst_3mf = target_dir / f"{clean_pid}_v{version}.gcode.3mf"
    shutil.copy2(src_3mf, dst_3mf)

    # Pair accompanying `<stem>.stl` (or extract `.stl` from `3D/3dmodel.model`) into `druckdateien/<part_id>_v<version>.stl`
    dst_stl = target_dir / f"{clean_pid}_v{version}.stl"
    src_dir = src_3mf.parent
    stem_base = src_3mf.name[:-10] if src_3mf.name.lower().endswith(".gcode.3mf") else src_3mf.stem
    cand_stls = [src_dir / f"{stem_base}.stl", *sorted(src_dir.glob("*.stl"))]
    copied_stl = False
    for cs in cand_stls:
        if cs.is_file():
            shutil.copy2(cs, dst_stl)
            copied_stl = True
            break
    if not copied_stl:
        from ..cad_pipeline.mesh_io import read_3mf_parts, write_binary_stl
        import trimesh

        parts_3mf, _ = read_3mf_parts(dst_3mf)
        comb = trimesh.util.concatenate([p.mesh for p in parts_3mf])
        write_binary_stl(comb, dst_stl)

    gdrive_result: dict[str, Any] | None = None
    if upload_gdrive_folder_id is not None and str(upload_gdrive_folder_id).strip():
        folder_id = str(upload_gdrive_folder_id).strip()
        gdrive_bin = shutil.which("gdrive")
        if not gdrive_bin:
            raise TransportError("GDRIVE_CLI_NOT_FOUND", "gdrive CLI was not found on PATH for Drive folder upload.")
        proc = subprocess.run(
            [gdrive_bin, "files", "upload", "--parent", folder_id, str(dst_3mf)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60.0,
            check=False,
        )
        if proc.returncode != 0:
            err_msg = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[:400]
            raise TransportError("GDRIVE_UPLOAD_FAILED", f"gdrive upload to folder {folder_id!r} failed: {err_msg}")
        gdrive_result = {"uploaded": True, "folder_id": folder_id, "output": (proc.stdout or "").strip()[:300]}

    connect_url = build_bambu_connect_import_url(dst_3mf, f"{clean_pid}_v{version}")
    out_doc: dict[str, Any] = {
        "part_id": clean_pid,
        "version": version,
        "slice_sha256": receipt.slice_sha256,
        "export_dir": str(target_dir),
        "gcode_3mf_export_path": str(dst_3mf),
        "stl_export_path": str(dst_stl),
        "bambu_connect_url": connect_url,
        "printer_model": receipt.printer_model,
        "estimated_weight_g": receipt.estimated_weight_g,
        "estimated_time_s": receipt.estimated_time_s,
        "gdrive": gdrive_result,
    }
    if open_in_bambu_studio:
        out_doc["bambu_studio_launch"] = _launch_local_bambu_studio(dst_3mf, data_dir)
    if open_in_bambu_connect:
        out_doc["bambu_connect_launch"] = _launch_bambu_connect_url(connect_url)
    return out_doc


def record_empirical_print_outcome(
    job_id: str,
    status: str,
    actual_weight_g: float | str | None = None,
    actual_duration_str: str | None = None,
    failure_mode: str | None = None,
    dimensional_delta_mm: float | None = None,
    slice_sha256: str | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Record `gedruckt ok/fehl` outcome to `print_history.jsonl`, update calibration multipliers, and advise fixes."""
    if not isinstance(job_id, str) or not job_id.strip():
        raise TransportError("INVALID_JOB_ID", "`job_id` must be a non-empty string.")
    if not isinstance(status, str) or status.strip().lower() not in _VALID_OUTCOME_STATUSES:
        raise TransportError(
            "INVALID_OUTCOME_STATUS",
            f"Invalid outcome status {status!r}. Expected 'ok' or 'fehl' (or 'success'/'failed'/'fit_issue').",
        )
    norm_status = status.strip().lower()

    parsed_w: float | None = None
    if actual_weight_g is not None:
        try:
            w_val = parse_weight_grams(actual_weight_g)
            parsed_w = float(w_val)
        except (TypeError, ValueError) as exc:
            raise TransportError("INVALID_WEIGHT", f"Unparseable actual_weight_g {actual_weight_g!r}: {exc}") from exc
        if not math.isfinite(parsed_w) or parsed_w <= 0.0:
            raise TransportError("INVALID_WEIGHT", f"`actual_weight_g` must be > 0 grams (got {actual_weight_g!r}).")

    parsed_time_s: int | None = None
    if actual_duration_str is not None and str(actual_duration_str).strip():
        try:
            parsed_time_s = parse_duration_seconds(actual_duration_str)
        except ValueError as exc:
            raise TransportError("INVALID_DURATION", f"Unparseable actual_duration_str {actual_duration_str!r}: {exc}") from exc
        if parsed_time_s is None or parsed_time_s <= 0:
            raise TransportError("INVALID_DURATION", f"`actual_duration_str` must represent > 0 seconds (got {actual_duration_str!r}).")

    if dimensional_delta_mm is not None:
        if isinstance(dimensional_delta_mm, bool) or not isinstance(dimensional_delta_mm, (int, float)) or not math.isfinite(float(dimensional_delta_mm)):
            raise TransportError("INVALID_DIMENSIONAL_DELTA", "`dimensional_delta_mm` must be a finite float.")

    paths = resolve_plugin_paths(data_dir, initialize=True)
    est_weight_g: float | None = None
    est_time_s: int | None = None
    printer_model = "Bambu Lab P2S"
    filament_type = "PLA"

    if slice_sha256 is not None and str(slice_sha256).strip():
        sha_clean = str(slice_sha256).strip().lower()
        r_file = paths.receipts_dir / f"{sha_clean}.json"
        if r_file.is_file():
            try:
                rec_doc = ForensicSliceReceipt.model_validate_json(r_file.read_text(encoding="utf-8"))
                est_weight_g = rec_doc.estimated_weight_g
                est_time_s = rec_doc.estimated_time_s
                printer_model = rec_doc.printer_model
                if rec_doc.filaments:
                    filament_type = rec_doc.filaments[0].filament_type
            except Exception:
                pass

    succeeded = norm_status in {"ok", "success", "passed", "good", "done", "completed"}
    advice: list[str] = []
    rec_overrides: dict[str, Any] = {}
    fm = (failure_mode or "").strip().lower()

    if not succeeded or fm or (dimensional_delta_mm is not None and abs(float(dimensional_delta_mm)) >= 0.05):
        if "adhesion" in fm or "warp" in fm or "detach" in fm or (not succeeded and not fm):
            advice.append(
                "Bed Adhesion Fix: Clean Textured PEI plate with warm dish soap / IPA, enable 5-8mm outer brim "
                "(brim_type='outer_only', brim_width='6'), raise initial bed temperature by +5C, and slow initial_layer_speed to 35 mm/s."
            )
            rec_overrides.update({"brim_type": "outer_only", "brim_width": "6", "initial_layer_speed": "35"})
        if "fit" in fm or "dimension" in fm or (dimensional_delta_mm is not None and abs(float(dimensional_delta_mm)) >= 0.02):
            delta_f = float(dimensional_delta_mm or -0.20)
            comp = round(-delta_f, 3)
            advice.append(
                f"Dimensional Clearance Fix: Observed delta {delta_f:+.3f} mm -> adjust mating CAD hole/clearance parameter by "
                f"{comp:+.3f} mm (or set xy_hole_compensation='{comp:+.3f}' in slicer overrides)."
            )
            rec_overrides["xy_hole_compensation"] = f"{comp:.3f}"
        if "overhang" in fm or "spaghetti" in fm or "support" in fm:
            advice.append(
                "Overhang / Support Fix: Enable tree supports (enable_support=True, support_type='tree(auto)'), "
                "add 45-degree CAD chamfers beneath ledges, or re-orient part with auto_orient=True."
            )
            rec_overrides.update({"enable_support": "1", "support_type": "tree(auto)"})
        if "string" in fm or "ooze" in fm:
            advice.append("Stringing Fix: Dry filament spool in AMS 2 Pro / dryer and reduce nozzle temperature by 5-10C.")

    record = PrintOutcomeRecord(
        job_id=job_id.strip(),
        status=norm_status,
        succeeded=succeeded,
        slice_sha256=slice_sha256.strip().lower() if isinstance(slice_sha256, str) and slice_sha256.strip() else None,
        printer_model=printer_model,
        filament_type=filament_type,
        estimated_weight_g=est_weight_g,
        actual_weight_g=parsed_w,
        estimated_time_s=est_time_s,
        actual_time_s=parsed_time_s,
        actual_duration_str=actual_duration_str,
        failure_mode=failure_mode,
        dimensional_delta_mm=float(dimensional_delta_mm) if dimensional_delta_mm is not None else None,
        remediation_advice=advice,
        recommended_overrides=rec_overrides,
        history_file_path=str(paths.history_file),
    )

    line_dict = record.to_dict()
    if record.actual_time_s is not None:
        line_dict["duration_minutes"] = round(record.actual_time_s / 60.0, 2)

    with paths.history_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line_dict) + "\n")

    # Compute running empirical calibration averages across all successful history entries with paired estimates
    w_ratios: list[float] = []
    t_ratios: list[float] = []
    try:
        for raw_ln in paths.history_file.read_text(encoding="utf-8").splitlines():
            if not raw_ln.strip():
                continue
            item = json.loads(raw_ln)
            if item.get("succeeded") is True:
                if item.get("actual_weight_g") and item.get("estimated_weight_g"):
                    w_ratios.append(float(item["weight_calibration_factor"]))
                if item.get("actual_time_s") and item.get("estimated_time_s"):
                    t_ratios.append(float(item["time_calibration_factor"]))
    except Exception:
        pass

    avg_w_mult = round(sum(w_ratios) / len(w_ratios), 4) if w_ratios else record.weight_calibration_factor
    avg_t_mult = round(sum(t_ratios) / len(t_ratios), 4) if t_ratios else record.time_calibration_factor

    line_dict["running_weight_calibration_multiplier"] = avg_w_mult
    line_dict["running_time_calibration_multiplier"] = avg_t_mult
    line_dict["history_sample_count"] = max(len(w_ratios), len(t_ratios), 1 if succeeded else 0)
    return line_dict
