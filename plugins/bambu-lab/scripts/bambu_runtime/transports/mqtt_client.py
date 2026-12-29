"""Bambu Lab LAN TLS MQTT v3.1.1 (`:8883`) client: `pushall` + delta merge, DevMode bitmask, AMS pre-flight, `project_file`, QoS-1 control, and 64-bit HMS decoder."""

from __future__ import annotations

import json
import socket
import ssl
import struct
import time
import uuid
from typing import Any

from ..models import (
    EXTERNAL_SPOOL_TRAY_ID,
    AmsTrayState,
    ForensicSliceReceipt,
    HmsFault,
    HmsSeverity,
    PrinterLiveState,
    PrinterModelSpec,
    mask_serial,
)
from .errors import TransportError
from .ftps_client import _build_bambu_tls_context
from .ssdp_discovery import extract_bambu_serial_from_der_cert

PLACEHOLDER_SERIAL = "01P00A000000000"
MQTT_SIGNATURE_REQUIRED_BIT = 0x20000000

STAGE_CODE_NAMES: dict[int, str] = {
    -1: "idle",
    0: "printing",
    1: "auto_bed_leveling",
    2: "heatbed_preheating",
    3: "sweeping_xy_mech_mode",
    4: "changing_filament",
    5: "m400_pause",
    6: "paused_filament_runout",
    7: "heating_hotend",
    8: "calibrating_extrusion",
    9: "scanning_bed_surface",
    10: "inspecting_first_layer",
    11: "identifying_build_plate_type",
    12: "calibrating_micro_lidar",
    13: "homing_toolhead",
    14: "cleaning_nozzle_tip",
    19: "calibrating_extrusion_flow",
    24: "filament_loading",
    255: "idle",
    77: "preparing_ams",
}


def _encode_mqtt_varlen(length: int) -> bytes:
    out = bytearray()
    while True:
        digit = length % 128
        length //= 128
        if length > 0:
            digit |= 0x80
        out.append(digit)
        if length == 0:
            break
    return bytes(out)


def _encode_mqtt_utf8(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < n:
        part = sock.recv(n - len(chunks))
        if not part:
            raise EOFError("MQTT TLS socket closed unexpectedly")
        chunks.extend(part)
    return bytes(chunks)


def _read_mqtt_packet(sock: socket.socket) -> tuple[int, int, bytes]:
    first = _recv_exact(sock, 1)[0]
    pkt_type = (first >> 4) & 0x0F
    flags = first & 0x0F
    multiplier = 1
    rem_len = 0
    for _ in range(4):
        b = _recv_exact(sock, 1)[0]
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
    body = _recv_exact(sock, rem_len) if rem_len > 0 else b""
    return pkt_type, flags, body


def deep_merge_bambu_state(target: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge Bambu delta MQTT `push_status` JSON objects without zeroing omitted fields."""
    for k, v in delta.items():
        if isinstance(v, dict) and isinstance(target.get(k), dict):
            deep_merge_bambu_state(target[k], v)
        else:
            target[k] = v
    return target


def decode_hms_faults(hms_list: Any) -> list[HmsFault]:
    """Decode Bambu 64-bit `{"attr": int, "code": int}` HMS items into `HmsFault` models."""
    if not isinstance(hms_list, list):
        return []
    severity_map: dict[int, HmsSeverity] = {
        1: "fatal",
        2: "serious",
        3: "common",
        4: "info",
    }
    module_map: dict[int, str] = {
        0x03: "mc",
        0x05: "mainboard",
        0x07: "ams",
        0x08: "toolhead",
        0x0C: "xcam",
    }
    faults: list[HmsFault] = []
    for item in hms_list:
        if not isinstance(item, dict):
            continue
        try:
            raw_attr = item.get("attr", 0)
            raw_code = item.get("code", 0)
            attr_u = (int(raw_attr, 16) if isinstance(raw_attr, str) else int(raw_attr)) & 0xFFFFFFFF
            code_u = (int(raw_code, 16) if isinstance(raw_code, str) else int(raw_code)) & 0xFFFFFFFF
        except (TypeError, ValueError):
            continue
        if attr_u == 0 and code_u == 0:
            continue
        hms_code = (
            f"{(attr_u >> 16) & 0xFFFF:04X}_{attr_u & 0xFFFF:04X}_"
            f"{(code_u >> 16) & 0xFFFF:04X}_{code_u & 0xFFFF:04X}"
        )
        sev = severity_map.get((code_u >> 16) & 0xFFFF, "unknown")
        mod = module_map.get((attr_u >> 24) & 0xFF, "unknown")
        faults.append(
            HmsFault(
                hms_code=hms_code,
                severity=sev,
                module=mod,
                wiki_url=f"https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/{hms_code}",
            )
        )
    return faults


def _parse_tray_dict(tray: dict[str, Any], ams_id: int, default_slot_id: int) -> AmsTrayState | None:
    raw_id = tray.get("id", default_slot_id)
    try:
        slot_id = int(str(raw_id).strip())
    except (TypeError, ValueError):
        slot_id = default_slot_id
    tray_type = str(tray.get("tray_type") or "").strip().upper()
    raw_col = str(tray.get("tray_color") or "FFFFFFFF").strip().lstrip("#")
    color_hex = f"#{raw_col[:6].upper()}" if len(raw_col) >= 6 else "#FFFFFF"

    raw_rem = tray.get("remain", -1)
    try:
        remain_pct = int(float(str(raw_rem).strip()))
    except (TypeError, ValueError):
        remain_pct = -1

    try:
        t_min = int(float(str(tray.get("nozzle_temp_min") or 190)))
    except (TypeError, ValueError):
        t_min = 190
    try:
        t_max = int(float(str(tray.get("nozzle_temp_max") or 240)))
    except (TypeError, ValueError):
        t_max = 240

    global_id = EXTERNAL_SPOOL_TRAY_ID if ams_id >= EXTERNAL_SPOOL_TRAY_ID else (ams_id * 4 + slot_id)
    return AmsTrayState(
        ams_id=ams_id,
        slot_id=slot_id,
        global_tray_id=global_id,
        tray_type=tray_type,
        color_hex=color_hex,
        remain_pct=remain_pct,
        nozzle_temp_min=t_min,
        nozzle_temp_max=t_max,
    )


def parse_mqtt_print_dict_to_live_state(
    print_dict: dict[str, Any],
    *,
    printer_id: str,
    printer_name: str,
    printer_spec: PrinterModelSpec,
    serial: str | None,
    transport_mode: str = "lan_direct",
) -> PrinterLiveState:
    """Convert merged MQTT `print` telemetry dictionary into canonical `PrinterLiveState`."""
    fun_raw = str(print_dict.get("fun") or "0").strip()
    try:
        fun_bits = int(fun_raw, 16)
    except ValueError:
        fun_bits = 0

    sig_required = (fun_bits & MQTT_SIGNATURE_REQUIRED_BIT) != 0
    dev_mode_ready = not sig_required

    raw_sdcard = print_dict.get("sdcard")
    sdcard_present: bool | None = raw_sdcard if isinstance(raw_sdcard, bool) else None

    guidance: str | None = None
    if sig_required:
        guidance = (
            "Authorization Control firmware has MQTT signature enforcement active (Developer Mode is OFF). "
            "On the Bambu touchscreen open Settings -> LAN Only -> LAN Only Mode: ON -> Developer Mode: ON "
            "(P2S/H2/X1) or Settings -> WLAN -> LAN Only Mode: ON -> Developer Mode: ON (P1/A1), "
            "or switch transport_mode to 'offline_3mf' for Air-Gap .gcode.3mf export."
        )
    elif sdcard_present is False:
        guidance = (
            "Printer reports sdcard=false (no external USB flash drive / MicroSD card detected). "
            "Direct Wi-Fi FTPS (:990) uploads require a FAT32/exFAT USB flash drive on Bambu Lab P2S/H2 "
            "(or MicroSD on X1/P1/A1); without external storage, use bambu_export_offline_3mf(..., open_in_bambu_studio=True)."
        )

    ams_trays: list[AmsTrayState] = []
    ams_root = print_dict.get("ams")
    if isinstance(ams_root, dict) and isinstance(ams_root.get("ams"), list):
        for u_idx, unit in enumerate(ams_root["ams"]):
            if not isinstance(unit, dict):
                continue
            try:
                ams_id = int(str(unit.get("id", u_idx)).strip())
            except (TypeError, ValueError):
                ams_id = u_idx
            for s_idx, tray in enumerate(unit.get("tray") or []):
                if isinstance(tray, dict):
                    parsed_tray = _parse_tray_dict(tray, ams_id, s_idx)
                    if parsed_tray is not None:
                        ams_trays.append(parsed_tray)

    ext_spool: AmsTrayState | None = None
    vt_raw = print_dict.get("vt_tray")
    if isinstance(vt_raw, dict) and str(vt_raw.get("tray_type") or "").strip():
        ext_spool = _parse_tray_dict(vt_raw, EXTERNAL_SPOOL_TRAY_ID, 0)

    hms_faults = decode_hms_faults(print_dict.get("hms"))

    gcode_state = str(print_dict.get("gcode_state") or "IDLE").strip().upper()
    try:
        stg_cur = int(print_dict.get("stg_cur", -1))
    except (TypeError, ValueError):
        stg_cur = -1

    def _f(key: str, default: float = 0.0) -> float:
        try:
            return round(float(print_dict.get(key, default)), 2)
        except (TypeError, ValueError):
            return default

    def _i(key: str, default: int = 0) -> int:
        try:
            return int(float(print_dict.get(key, default)))
        except (TypeError, ValueError):
            return default

    return PrinterLiveState(
        printer_id=printer_id,
        connected=True,
        transport_mode=transport_mode,  # type: ignore[arg-type]
        printer_name=printer_name or printer_spec.canonical_name,
        printer_model=printer_spec.canonical_name,
        model_id=printer_spec.model_id,
        serial_masked=mask_serial(serial),
        gcode_state=gcode_state,
        stage_code=stg_cur,
        stage_name=STAGE_CODE_NAMES.get(stg_cur, f"stage_{stg_cur}"),
        progress_pct=max(0, min(100, _i("mc_percent", 0))),
        remaining_minutes=max(0, _i("mc_remaining_time", 0)),
        current_layer=max(0, _i("layer_num", 0)),
        total_layers=max(0, _i("total_layer_num", 0)),
        nozzle_temp_c=_f("nozzle_temper", 0.0),
        nozzle_target_c=_f("nozzle_target_temper", 0.0),
        bed_temp_c=_f("bed_temper", 0.0),
        bed_target_c=_f("bed_target_temper", 0.0),
        chamber_temp_c=_f("chamber_temper", 0.0),
        developer_mode_ready=dev_mode_ready,
        signature_required=sig_required,
        sdcard_present=sdcard_present,
        ams_trays=ams_trays,
        external_spool=ext_spool,
        hms_faults=hms_faults,
        guidance_message=guidance,
    )


class BambuMqttSession:
    """Deterministic synchronous TLS MQTT v3.1.1 client for Bambu Lab printers (`:8883`)."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        serial: str,
        access_code: str,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        raw_serial = (serial or "").strip()
        self._needs_serial_autosense = (not raw_serial) or (raw_serial == PLACEHOLDER_SERIAL) or ("*" in raw_serial)
        self.serial = raw_serial if (raw_serial and "*" not in raw_serial) else PLACEHOLDER_SERIAL
        self.access_code = access_code.strip()
        self.timeout_seconds = timeout_seconds
        self._sock: ssl.SSLSocket | None = None
        self._next_pkt_id = 1
        self._merged_print: dict[str, Any] = {}
        self._ipcam_dict: dict[str, Any] = {}

    def _alloc_pkt_id(self) -> int:
        pid = self._next_pkt_id
        self._next_pkt_id = 1 if pid >= 65530 else (pid + 1)
        return pid

    def __enter__(self) -> BambuMqttSession:
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def connect(self) -> None:
        if not self.host:
            raise TransportError("MISSING_PRINTER_IP", "Printer IP/hostname is required for LAN MQTT connection.")
        if not self.access_code:
            raise TransportError(
                "MISSING_LAN_ACCESS_CODE",
                "Bambu LAN Access Code is not configured (set BAMBU_LAN_ACCESS_CODE or store in secret vault).",
            )

        ctx = _build_bambu_tls_context()
        try:
            raw_sock = socket.create_connection((self.host, self.port), timeout=self.timeout_seconds)
            tls_sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        except (socket.timeout, TimeoutError) as exc:
            raise TransportError("MQTT_TIMEOUT", f"Timed out connecting to Bambu MQTT broker {self.host}:{self.port}.") from exc
        except (OSError, ssl.SSLError) as exc:
            raise TransportError("MQTT_CONNECTION_ERROR", f"Unable to connect to Bambu MQTT broker {self.host}:{self.port}.") from exc

        if self._needs_serial_autosense:
            try:
                der_cert = tls_sock.getpeercert(binary_form=True)
                probed_serial = extract_bambu_serial_from_der_cert(der_cert or b"")
                if probed_serial:
                    self.serial = probed_serial
                    self._needs_serial_autosense = False
            except Exception:
                pass

        self._sock = tls_sock
        client_id = f"agy-bambu-{uuid.uuid4().hex[:10]}"
        var_hdr = _encode_mqtt_utf8("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 30)
        payload = _encode_mqtt_utf8(client_id) + _encode_mqtt_utf8("bblp") + _encode_mqtt_utf8(self.access_code)
        connect_pkt = bytes([0x10]) + _encode_mqtt_varlen(len(var_hdr) + len(payload)) + var_hdr + payload

        try:
            tls_sock.sendall(connect_pkt)
            pkt_type, _, body = _read_mqtt_packet(tls_sock)
        except (OSError, EOFError, ssl.SSLError) as exc:
            self.close()
            raise TransportError("MQTT_CONNECTION_ERROR", f"MQTT handshake interrupted on {self.host}:{self.port}.") from exc

        if pkt_type != 2 or len(body) < 2:
            self.close()
            raise TransportError("MQTT_PROTOCOL_ERROR", "Unexpected packet during MQTT CONNACK.")
        rc = body[1]
        if rc != 0:
            self.close()
            raise TransportError(
                "MQTT_AUTH_FAILED",
                f"MQTT broker rejected authentication (CONNACK rc={rc}; check your 8-character Bambu LAN Access Code).",
            )

        # Subscribe to `device/{serial}/report`
        sub_pid = self._alloc_pkt_id()
        report_topic = f"device/{self.serial}/report"
        sub_body = struct.pack("!H", sub_pid) + _encode_mqtt_utf8(report_topic) + bytes([1])
        sub_pkt = bytes([0x82]) + _encode_mqtt_varlen(len(sub_body)) + sub_body
        tls_sock.sendall(sub_pkt)

        # Wait for SUBACK while buffering any early PUBLISH messages
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            p_type, p_flags, p_body = _read_mqtt_packet(tls_sock)
            if p_type == 9:  # SUBACK
                break
            if p_type == 3:  # PUBLISH
                self._ingest_publish(p_flags, p_body)

    def _ingest_publish(self, flags: int, body: bytes) -> None:
        if len(body) < 2:
            return
        t_len = struct.unpack("!H", body[:2])[0]
        idx = 2 + t_len
        qos = (flags >> 1) & 0x03
        if qos in (1, 2):
            if len(body) < idx + 2:
                return
            pkt_id = struct.unpack("!H", body[idx : idx + 2])[0]
            idx += 2
            if qos == 1 and self._sock is not None:
                try:
                    self._sock.sendall(bytes([0x40, 0x02]) + struct.pack("!H", pkt_id))
                except OSError:
                    pass
        raw_json = body[idx:]
        try:
            doc = json.loads(raw_json.decode("utf-8", errors="replace"))
        except Exception:
            return
        if isinstance(doc, dict) and isinstance(doc.get("print"), dict):
            deep_merge_bambu_state(self._merged_print, doc["print"])
            if isinstance(doc["print"].get("ipcam"), dict):
                deep_merge_bambu_state(self._ipcam_dict, doc["print"]["ipcam"])

    def publish_json(self, payload_obj: dict[str, Any], *, qos: int = 1) -> None:
        if self._sock is None:
            raise TransportError("MQTT_NOT_CONNECTED", "MQTT session is not connected.")
        topic_bytes = _encode_mqtt_utf8(f"device/{self.serial}/request")
        msg_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")

        if qos == 1:
            pid = self._alloc_pkt_id()
            body = topic_bytes + struct.pack("!H", pid) + msg_bytes
            hdr_byte = 0x32
        else:
            pid = 0
            body = topic_bytes + msg_bytes
            hdr_byte = 0x30

        pkt = bytes([hdr_byte]) + _encode_mqtt_varlen(len(body)) + body
        try:
            self._sock.sendall(pkt)
            if qos == 1:
                deadline = time.monotonic() + self.timeout_seconds
                while time.monotonic() < deadline:
                    self._sock.settimeout(max(0.2, deadline - time.monotonic()))
                    p_type, p_flags, p_body = _read_mqtt_packet(self._sock)
                    if p_type == 4 and len(p_body) >= 2 and struct.unpack("!H", p_body[:2])[0] == pid:
                        break
                    if p_type == 3:
                        self._ingest_publish(p_flags, p_body)
        except (OSError, EOFError, ssl.SSLError) as exc:
            raise TransportError("MQTT_PUBLISH_FAILED", "Failed publishing command over Bambu TLS MQTT.") from exc

    def query_pushall_and_merge_deltas(self, *, drain_window_s: float = 0.16) -> tuple[dict[str, Any], dict[str, Any]]:
        """Send `info.get_version` + `pushing.pushall` and deep-merge the full snapshot plus queued delta reports."""
        if self._sock is None:
            raise TransportError("MQTT_NOT_CONNECTED", "MQTT session is not connected.")
        self.publish_json({"info": {"sequence_id": "1", "command": "get_version"}}, qos=0)
        self.publish_json({"pushing": {"sequence_id": "2", "command": "pushall", "version": 1, "push_target": 1}}, qos=0)

        overall_deadline = time.monotonic() + min(self.timeout_seconds, 4.0)
        first_report_time: float | None = None

        while time.monotonic() < overall_deadline:
            if first_report_time is not None:
                rem_drain = (first_report_time + drain_window_s) - time.monotonic()
                if rem_drain <= 0.0:
                    break
                wait_s = min(rem_drain, 0.08)
            else:
                wait_s = min(0.4, max(0.05, overall_deadline - time.monotonic()))

            self._sock.settimeout(wait_s)
            try:
                p_type, p_flags, p_body = _read_mqtt_packet(self._sock)
            except socket.timeout:
                if first_report_time is not None:
                    break
                continue
            except (OSError, EOFError):
                break

            if p_type == 3:
                self._ingest_publish(p_flags, p_body)
                if self._merged_print and first_report_time is None:
                    first_report_time = time.monotonic()

        return dict(self._merged_print), dict(self._ipcam_dict)

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.settimeout(0.5)
                sock.sendall(b"\xe0\x00")
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass


def validate_ams_and_printer_preflight(
    *,
    live_state: PrinterLiveState,
    receipt: ForensicSliceReceipt,
    use_ams: bool,
    ams_slot_mapping: list[int] | None,
) -> tuple[list[int], list[dict[str, int]] | None]:
    """Verify Developer Mode, IDLE status, fatal HMS absence, and exact AMS tray match (preventing `stg_cur: 77`)."""
    if live_state.signature_required or not live_state.developer_mode_ready:
        raise TransportError(
            "DEVELOPER_MODE_REQUIRED",
            live_state.guidance_message
            or "Bambu LAN Developer Mode is OFF (print.fun & 0x20000000). Enable LAN Only Mode + Developer Mode on touchscreen.",
        )

    if live_state.gcode_state in {"RUNNING", "PREPARE", "PAUSE"}:
        raise TransportError(
            "PRINTER_BUSY",
            f"Printer is currently {live_state.gcode_state} ({live_state.progress_pct}% complete); refusing to start a conflicting job.",
        )

    fatal_faults = [f for f in live_state.hms_faults if f.severity == "fatal"]
    if fatal_faults:
        codes = ", ".join(f.hms_code for f in fatal_faults)
        raise TransportError(
            "PRINTER_FATAL_HMS_FAULT",
            f"Printer reports active fatal HMS fault(s) ({codes}); resolve fault before starting a print.",
        )

    if not use_ams:
        return [], None

    req_filaments = receipt.filaments or []
    slot_count = max(1, len(req_filaments))
    if ams_slot_mapping is not None:
        if len(ams_slot_mapping) < slot_count:
            raise TransportError(
                "AMS_MAPPING_LENGTH_MISMATCH",
                f"ams_slot_mapping has {len(ams_slot_mapping)} entry(s), but slice requires {slot_count} filament slot(s).",
            )
        chosen_global_ids = [int(x) for x in ams_slot_mapping[:slot_count]]
    else:
        chosen_global_ids = list(range(slot_count))

    trays_by_global: dict[int, AmsTrayState] = {t.global_tray_id: t for t in live_state.ams_trays}

    for idx, gid in enumerate(chosen_global_ids):
        if gid < 0:
            raise TransportError("AMS_SLOT_OUT_OF_RANGE", f"Invalid negative AMS tray index {gid} for filament slot #{idx + 1}.")
        tray = trays_by_global.get(gid)
        if tray is None:
            avail_ids = sorted(trays_by_global.keys())
            raise TransportError(
                "AMS_SLOT_NOT_FOUND",
                f"AMS global tray {gid} does not exist on printer (available tray IDs: {avail_ids}). "
                "Aborting pre-flight to prevent Bambu stg_cur=77 AMS hang.",
            )
        if not tray.tray_type:
            raise TransportError(
                "AMS_SLOT_EMPTY",
                f"AMS tray {gid} (AMS {tray.ams_id + 1} Slot {tray.slot_id + 1}) is empty. "
                "Load filament or adjust ams_slot_mapping to prevent stg_cur=77 hang.",
            )
        if idx < len(req_filaments):
            expected_mat = req_filaments[idx].filament_type.strip().upper()
            loaded_mat = tray.tray_type.strip().upper()
            # Match base material family (e.g. "PLA" matches "PLA" / "PLA BASIC" / "PLA-CF" base prefix)
            exp_base = expected_mat.split()[0].split("-")[0]
            load_base = loaded_mat.split()[0].split("-")[0]
            if exp_base and load_base and exp_base != load_base:
                raise TransportError(
                    "AMS_FILAMENT_MISMATCH",
                    f"AMS tray {gid} has {tray.tray_type!r} loaded, but slice slot #{idx + 1} requires {req_filaments[idx].filament_type!r}.",
                )

    ams_mapping2 = [{"ams_id": gid // 4, "slot_id": gid % 4} for gid in chosen_global_ids]
    return chosen_global_ids, ams_mapping2


def build_project_file_mqtt_command(
    *,
    printer_spec: PrinterModelSpec,
    receipt: ForensicSliceReceipt,
    remote_filename: str,
    use_ams: bool,
    mapped_global_slots: list[int],
    ams_mapping2: list[dict[str, int]] | None,
    bed_leveling: bool = True,
    flow_cali: bool = True,
    timelapse: bool = False,
    vibration_cali: bool = False,
    layer_inspect: bool = True,
    sequence_id: str = "100",
    remote_path: str | None = None,
) -> dict[str, Any]:
    """Construct exact model-specific `print.project_file` MQTT JSON payload (P2S/H2 vs X1/P1/A1)."""
    rel_path = (remote_path or f"/cache/{remote_filename}").strip().lstrip("/")
    if not rel_path:
        rel_path = f"cache/{remote_filename}"
    if printer_spec.project_file_url_scheme == "ftp":
        url = f"ftp:///{rel_path}"
    else:
        url = f"file:///sdcard/{rel_path}"

    print_cmd: dict[str, Any] = {
        "sequence_id": sequence_id,
        "command": "project_file",
        "param": f"Metadata/plate_{receipt.plate_index}.gcode",
        "project_id": "0",
        "profile_id": "0",
        "task_id": "0",
        "subtask_id": "0",
        "subtask_name": remote_filename,
        "file": "",
        "url": url,
        "md5": receipt.gcode_md5.upper(),
        "timelapse": bool(timelapse),
        "bed_type": "auto",
        "bed_leveling": bool(bed_leveling),
        "bed_levelling": bool(bed_leveling),
        "auto_bed_leveling": 1 if bed_leveling else 0,
        "flow_cali": bool(flow_cali),
        "extrude_cali_flag": 1 if flow_cali else 0,
        "vibration_cali": bool(vibration_cali),
        "layer_inspect": bool(layer_inspect),
        "use_ams": bool(use_ams),
    }

    if not use_ams:
        if printer_spec.uses_ams_mapping2:
            # Bambu Studio DevMapping.cpp runtime encoding on P2S/H2 firmware: flat ams_mapping is [-1]
            # and external spool holder is specified in ams_mapping2 (prevents HMS 07FF_8012).
            print_cmd["ams_mapping"] = [-1]
            print_cmd["ams_mapping2"] = [{"ams_id": 255, "slot_id": 0}]
        else:
            print_cmd["ams_mapping"] = [EXTERNAL_SPOOL_TRAY_ID, -1, -1, -1, -1]
    else:
        if printer_spec.uses_ams_mapping2:
            print_cmd["ams_mapping"] = list(mapped_global_slots)
            print_cmd["ams_mapping2"] = list(ams_mapping2 or [{"ams_id": g // 4, "slot_id": g % 4} for g in mapped_global_slots])
        else:
            padded = list(mapped_global_slots)
            while len(padded) < 5:
                padded.append(-1)
            print_cmd["ams_mapping"] = padded

    return {"print": print_cmd}


def build_control_print_mqtt_command(
    action: str,
    value: str | int | list[int] | None = None,
    *,
    sequence_id: str = "200",
) -> tuple[dict[str, Any], int]:
    """Validate `bambu_control_print` action & value and return `(mqtt_payload, qos)`."""
    if not isinstance(action, str) or not action.strip():
        raise TransportError("INVALID_CONTROL_ACTION", "`action` must be a non-empty string.")
    act = action.strip().lower()

    if act in {"pause", "resume", "stop"}:
        return {"print": {"sequence_id": sequence_id, "command": act, "param": ""}}, 1

    if act == "set_speed":
        if isinstance(value, bool) or value is None:
            raise TransportError("INVALID_PRINT_SPEED", "set_speed requires speed profile `value` in 1..4 (1=Silent, 2=Standard, 3=Sport, 4=Ludicrous).")
        try:
            spd = int(str(value).strip())
        except ValueError as exc:
            raise TransportError("INVALID_PRINT_SPEED", f"Invalid speed value {value!r}; expected 1..4.") from exc
        if spd < 1 or spd > 4:
            raise TransportError("INVALID_PRINT_SPEED", f"Print speed level {spd} is out of range (valid: 1..4).")
        return {"print": {"sequence_id": sequence_id, "command": "print_speed", "param": str(spd)}}, 1

    if act in {"light_on", "light_off"}:
        mode = "on" if act == "light_on" else "off"
        return {
            "system": {
                "sequence_id": sequence_id,
                "command": "ledctrl",
                "led_node": "chamber_light",
                "led_mode": mode,
                "led_on_time": 500,
                "led_off_time": 500,
                "loop_times": 0,
                "interval_time": 0,
            }
        }, 1

    if act == "skip_objects":
        if not isinstance(value, list) or len(value) == 0:
            raise TransportError("INVALID_SKIP_OBJECTS", "skip_objects requires a non-empty list of integer object identify_ids.")
        obj_ids: list[int] = []
        for item in value:
            if isinstance(item, bool):
                raise TransportError("INVALID_SKIP_OBJECTS", "skip_objects IDs must be integers, not booleans.")
            try:
                oid = int(item)
            except (TypeError, ValueError) as exc:
                raise TransportError("INVALID_SKIP_OBJECTS", f"Invalid object identify_id {item!r}.") from exc
            if oid < 0:
                raise TransportError("INVALID_SKIP_OBJECTS", f"Object identify_id must be non-negative (got {oid}).")
            obj_ids.append(oid)
        return {"print": {"sequence_id": sequence_id, "command": "skip_objects", "obj_list": obj_ids}}, 1

    raise TransportError(
        "INVALID_CONTROL_ACTION",
        f"Unsupported bambu_control_print action {action!r}. Valid actions: pause, resume, stop, set_speed, light_on, light_off, skip_objects.",
    )
