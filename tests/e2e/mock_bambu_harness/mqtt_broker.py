"""Loopback TLS MQTT 3.1.1 broker & Bambu Lab printer state-machine simulator.

Pure Python 3.12 stdlib implementation supporting:
- TLS handshake on 127.0.0.1:0 with self-signed X.509 certificate.
- Binary MQTT 3.1.1 (and 3.1 / 5.0 compatibility) packet framing:
  CONNECT / CONNACK (0x00 on bblp + access_code, 0x05 on bad credentials),
  SUBSCRIBE / SUBACK (with '+' and '#' wildcards), UNSUBSCRIBE / UNSUBACK,
  PUBLISH (QoS 0, QoS 1 PUBACK, QoS 2 PUBREC/PUBREL/PUBCOMP),
  PINGREQ / PINGRESP, and DISCONNECT.
- Realistic Bambu Lab device/<serial>/request -> device/<serial>/report simulation:
  pushing.pushall, info.get_version, partial delta push_status frames,
  Developer Mode print.fun bitmask (0x20000000), AMS & vt_tray external spool,
  64-bit HMS fault array, print.project_file, pause/resume/stop/print_speed/skip_objects,
  and system.ledctrl.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
import socket
import ssl
import struct
import threading
import time
from typing import Any


def encode_mqtt_varint(value: int) -> bytes:
    """Encode an MQTT Remaining Length variable-byte integer."""
    if value < 0:
        raise ValueError(f"Negative MQTT varint: {value}")
    out = bytearray()
    while True:
        encoded = value % 128
        value //= 128
        if value > 0:
            encoded |= 0x80
        out.append(encoded)
        if value == 0:
            break
    return bytes(out)


def decode_mqtt_varint_from_buffer(buf: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode an MQTT varint from ``buf[offset:]`` returning ``(value, next_offset)``."""
    multiplier = 1
    value = 0
    idx = offset
    while True:
        if idx >= len(buf):
            raise IndexError("Incomplete MQTT varint")
        encoded = buf[idx]
        idx += 1
        value += (encoded & 0x7F) * multiplier
        if (encoded & 0x80) == 0:
            break
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise ValueError("Malformed MQTT varint (>4 bytes)")
    return value, idx


def encode_mqtt_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


def decode_mqtt_utf8(buf: bytes, offset: int) -> tuple[str, int]:
    if offset + 2 > len(buf):
        raise IndexError("Incomplete MQTT UTF-8 string length")
    slen = struct.unpack(">H", buf[offset : offset + 2])[0]
    end = offset + 2 + slen
    if end > len(buf):
        raise IndexError("Incomplete MQTT UTF-8 string body")
    return buf[offset + 2 : end].decode("utf-8", errors="replace"), end


def decode_mqtt_binary(buf: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 2 > len(buf):
        raise IndexError("Incomplete MQTT binary field length")
    blen = struct.unpack(">H", buf[offset : offset + 2])[0]
    end = offset + 2 + blen
    if end > len(buf):
        raise IndexError("Incomplete MQTT binary field body")
    return buf[offset + 2 : end], end


def mqtt_topic_matches(topic_filter: str, topic: str) -> bool:
    """Evaluate MQTT 3.1.1 wildcard topic matching ('+' and '#')."""
    if topic_filter == "#" or topic_filter == topic:
        return True
    f_parts = topic_filter.split("/")
    t_parts = topic.split("/")
    for idx, f_seg in enumerate(f_parts):
        if f_seg == "#":
            return idx == len(f_parts) - 1
        if idx >= len(t_parts):
            return False
        if f_seg != "+" and f_seg != t_parts[idx]:
            return False
    return len(f_parts) == len(t_parts)


@dataclass(eq=False)
class _MQTTClientSession:
    sock: ssl.SSLSocket
    proto_level: int = 4
    client_id: str = ""
    subscriptions: dict[str, int] = field(default_factory=dict)
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    next_packet_id: int = 1
    qos2_cache: dict[int, tuple[str, bytes]] = field(default_factory=dict)

    def alloc_packet_id(self) -> int:
        pid = self.next_packet_id
        self.next_packet_id = (self.next_packet_id % 65535) + 1
        return pid


class MockBambuMQTTBroker:
    """Loopback TLS MQTT 3.1.1 broker & Bambu Lab device state simulator."""

    FUN_DEV_MODE_ON = "3EC18FFF9CFF"   # 0x20000000 bit CLEAR -> Developer Mode ready
    FUN_DEV_MODE_OFF = "3EC1AFFF9CFF"  # 0x20000000 bit SET   -> Signature required

    _UNSIGNED_GUARDED_PRINT_COMMANDS = frozenset({
        "project_file",
        "pause",
        "resume",
        "stop",
        "print_speed",
        "skip_objects",
        "gcode_line",
        "gcode_file",
        "ams_change_filament",
        "unload_filament",
    })

    def __init__(
        self,
        cert_path: str | Path,
        key_path: str | Path,
        serial: str = "01P00A451800123",
        access_code: str = "A7K9P2Q4",
        rtsps_port: int = 322,
        developer_mode: bool = True,
    ) -> None:
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        self.serial = serial
        self.access_code = access_code
        self.rtsps_port = rtsps_port
        self.developer_mode_enabled = developer_mode

        self._lock = threading.RLock()
        self._sequence_counter = 1
        self._state: dict[str, Any] = self._build_initial_print_state()
        self._queued_deltas_after_pushall: list[tuple[dict[str, Any], bool]] = []

        # Recorded telemetry & audit logs
        self.auth_failures: int = 0
        self.received_requests: list[dict[str, Any]] = []
        self.received_project_files: list[dict[str, Any]] = []
        self.received_controls: list[dict[str, Any]] = []
        self.unsigned_dropped_commands: list[dict[str, Any]] = []

        self._ssl_ctx: ssl.SSLContext | None = None
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._client_threads: list[threading.Thread] = []
        self._sessions: set[_MQTTClientSession] = set()
        self._active_sockets: set[socket.socket] = set()
        self._running = threading.Event()
        self.port: int = 0

    def _build_initial_print_state(self) -> dict[str, Any]:
        return {
            "command": "push_status",
            "sequence_id": "1",
            "gcode_state": "IDLE",
            "stg_cur": -1,
            "stg": [],
            "mc_percent": 0,
            "mc_remaining_time": 0,
            "layer_num": 0,
            "total_layer_num": 0,
            "nozzle_temper": 25.0,
            "nozzle_target_temper": 0.0,
            "bed_temper": 24.0,
            "bed_target_temper": 0.0,
            "chamber_temper": 26.0,
            "nozzle_diameter": "0.4",
            "spd_lvl": 2,
            "spd_mag": 100,
            "fun": self.FUN_DEV_MODE_ON if self.developer_mode_enabled else self.FUN_DEV_MODE_OFF,
            "flag3": 0,
            "s_obj": [],
            "subtask_name": "",
            "lights_report": [{"node": "chamber_light", "mode": "on"}],
            "ipcam": {
                "ipcam_dev": "1",
                "ipcam_record": "enable",
                "rtsp_url": f"rtsps://127.0.0.1:{self.rtsps_port}/streaming/live/1",
                "timelapse": "disable",
            },
            "ams": {
                "ams": [
                    {
                        "id": "0",
                        "humidity": "4",
                        "temp": "24.5",
                        "tray": [
                            {
                                "id": "0",
                                "tray_info_idx": "GFA00",
                                "tray_type": "PLA",
                                "tray_sub_brands": "Bambu PLA Basic",
                                "tray_color": "000000FF",
                                "remain": 85,
                                "nozzle_temp_min": "190",
                                "nozzle_temp_max": "240",
                            },
                            {
                                "id": "1",
                                "tray_info_idx": "GFA00",
                                "tray_type": "PLA",
                                "tray_sub_brands": "Bambu PLA Basic",
                                "tray_color": "FFFFFFFF",
                                "remain": 90,
                                "nozzle_temp_min": "190",
                                "nozzle_temp_max": "240",
                            },
                        ],
                    }
                ],
                "ams_exist_bits": "1",
                "tray_exist_bits": "3",
                "version": 4,
            },
            "vt_tray": {
                "id": "254",
                "tray_info_idx": "GFA00",
                "tray_type": "PLA",
                "tray_color": "00AE42FF",
                "remain": -1,
                "nozzle_temp_min": "190",
                "nozzle_temp_max": "240",
            },
            "hms": [],
        }

    # ------------------------------------------------------------------
    # Public Configuration & Fault-Injection Helpers
    # ------------------------------------------------------------------

    def update_rtsps_port(self, rtsps_port: int) -> None:
        with self._lock:
            self.rtsps_port = rtsps_port
            self._state["ipcam"]["rtsp_url"] = (
                f"rtsps://127.0.0.1:{rtsps_port}/streaming/live/1"
            )

    def set_rtsp_url(self, rtsp_url: str) -> None:
        """Override ``print.ipcam.rtsp_url`` (e.g., ``'disable'`` for camera-disabled tests)."""
        with self._lock:
            self._state["ipcam"]["rtsp_url"] = rtsp_url

    def set_developer_mode(self, enabled: bool) -> None:
        """Toggle LAN-Only Developer Mode bit 0x20000000 in ``print.fun``."""
        with self._lock:
            self.developer_mode_enabled = enabled
            self._state["fun"] = self.FUN_DEV_MODE_ON if enabled else self.FUN_DEV_MODE_OFF

    def set_gcode_state(
        self,
        gcode_state: str,
        *,
        stg_cur: int | None = None,
        mc_percent: int | None = None,
        mc_remaining_time: int | None = None,
        layer_num: int | None = None,
        total_layer_num: int | None = None,
        nozzle_temper: float | None = None,
        nozzle_target_temper: float | None = None,
        bed_temper: float | None = None,
        bed_target_temper: float | None = None,
        chamber_temper: float | None = None,
    ) -> None:
        """Update simulated printer G-code state and optional telemetry metrics."""
        with self._lock:
            self._state["gcode_state"] = gcode_state
            if stg_cur is not None:
                self._state["stg_cur"] = int(stg_cur)
            if mc_percent is not None:
                self._state["mc_percent"] = int(mc_percent)
            if mc_remaining_time is not None:
                self._state["mc_remaining_time"] = int(mc_remaining_time)
            if layer_num is not None:
                self._state["layer_num"] = int(layer_num)
            if total_layer_num is not None:
                self._state["total_layer_num"] = int(total_layer_num)
            if nozzle_temper is not None:
                self._state["nozzle_temper"] = float(nozzle_temper)
            if nozzle_target_temper is not None:
                self._state["nozzle_target_temper"] = float(nozzle_target_temper)
            if bed_temper is not None:
                self._state["bed_temper"] = float(bed_temper)
            if bed_target_temper is not None:
                self._state["bed_target_temper"] = float(bed_target_temper)
            if chamber_temper is not None:
                self._state["chamber_temper"] = float(chamber_temper)

    @staticmethod
    def _normalize_color_rgba(color: str) -> str:
        clean = color.strip().lstrip("#").upper()
        if len(clean) == 6:
            return clean + "FF"
        if len(clean) == 8:
            return clean
        return "000000FF"

    def set_ams_trays(
        self,
        trays: list[dict[str, Any]] | None,
        ams_id: int = 0,
    ) -> None:
        """Configure AMS unit trays (pass ``None`` or ``[]`` to simulate empty/absent AMS)."""
        with self._lock:
            if not trays:
                self._state["ams"] = {
                    "ams": [],
                    "ams_exist_bits": "0",
                    "tray_exist_bits": "0",
                    "version": 4,
                }
                return

            norm_trays: list[dict[str, Any]] = []
            tray_bits = 0
            for idx, item in enumerate(trays):
                slot_id = int(item.get("slot_id", item.get("id", idx)))
                tray_bits |= 1 << (ams_id * 4 + slot_id)
                raw_color = str(
                    item.get("tray_color", item.get("color_hex", item.get("color", "000000FF")))
                )
                remain = int(item.get("remain", item.get("remain_pct", 85)))
                t_type = str(item.get("tray_type", "PLA"))
                norm_trays.append({
                    "id": str(slot_id),
                    "tray_info_idx": str(item.get("tray_info_idx", "GFA00")),
                    "tray_type": t_type,
                    "tray_sub_brands": str(item.get("tray_sub_brands", f"Bambu {t_type}")),
                    "tray_color": self._normalize_color_rgba(raw_color),
                    "remain": remain,
                    "nozzle_temp_min": str(item.get("nozzle_temp_min", 190)),
                    "nozzle_temp_max": str(item.get("nozzle_temp_max", 240)),
                })

            self._state["ams"] = {
                "ams": [
                    {
                        "id": str(ams_id),
                        "humidity": "4",
                        "temp": "24.5",
                        "tray": norm_trays,
                    }
                ],
                "ams_exist_bits": str(1 << ams_id),
                "tray_exist_bits": f"{tray_bits:X}",
                "version": 4,
            }

    def set_external_spool(
        self,
        tray_type: str | None = "PLA",
        color: str = "00AE42FF",
        remain: int = -1,
        nozzle_temp_min: int = 190,
        nozzle_temp_max: int = 240,
        tray_info_idx: str = "GFA00",
    ) -> None:
        """Configure ``vt_tray`` external spool (pass ``tray_type=None`` for empty spool)."""
        with self._lock:
            if tray_type is None:
                self._state["vt_tray"] = {
                    "id": "254",
                    "tray_info_idx": "",
                    "tray_type": "",
                    "tray_color": "00000000",
                    "remain": 0,
                    "nozzle_temp_min": "0",
                    "nozzle_temp_max": "0",
                }
            else:
                self._state["vt_tray"] = {
                    "id": "254",
                    "tray_info_idx": tray_info_idx,
                    "tray_type": tray_type,
                    "tray_color": self._normalize_color_rgba(color),
                    "remain": int(remain),
                    "nozzle_temp_min": str(nozzle_temp_min),
                    "nozzle_temp_max": str(nozzle_temp_max),
                }

    def inject_hms_fault(self, attr: int, code: int) -> None:
        """Append a 64-bit HMS fault entry ``{'attr': attr, 'code': code}`` to ``print.hms``."""
        with self._lock:
            self._state["hms"].append({"attr": int(attr), "code": int(code)})

    def clear_hms_faults(self) -> None:
        """Clear all HMS faults."""
        with self._lock:
            self._state["hms"] = []

    def queue_delta_after_pushall(
        self,
        partial_print_dict: dict[str, Any],
        persistent: bool = True,
    ) -> None:
        """Queue a partial delta ``push_status`` frame to fire immediately after ``pushall``.

        Essential for testing delta JSON deep-merge during short-lived ``--cli`` invocations:
        the initial ``pushall`` snapshot retains its original values while the follow-up delta
        frame carries ONLY ``partial_print_dict`` keys (omitting ``ams``, ``gcode_state``, etc.).
        """
        with self._lock:
            self._queued_deltas_after_pushall.append((copy.deepcopy(partial_print_dict), persistent))

    def clear_queued_deltas(self) -> None:
        with self._lock:
            self._queued_deltas_after_pushall.clear()

    def publish_delta_status(
        self,
        partial_print_dict: dict[str, Any],
        update_state: bool = True,
    ) -> None:
        """Broadcast a partial ``{'print': {'command': 'push_status', ...}}`` delta immediately."""
        with self._lock:
            seq = self._next_seq()
            if update_state:
                for k, v in partial_print_dict.items():
                    self._state[k] = copy.deepcopy(v)
            delta_msg = {
                "print": {
                    "command": "push_status",
                    "sequence_id": seq,
                    **copy.deepcopy(partial_print_dict),
                }
            }
        self._broadcast_report(delta_msg)

    def publish_full_status(self) -> None:
        """Broadcast the full ``push_status`` snapshot to all subscribed clients."""
        with self._lock:
            snapshot = copy.deepcopy(self._state)
            snapshot["sequence_id"] = self._next_seq()
        self._broadcast_report({"print": snapshot})

    def reset_recorded(self) -> None:
        """Clear recorded requests, project_files, controls, dropped commands, and counters."""
        with self._lock:
            self.auth_failures = 0
            self.received_requests.clear()
            self.received_project_files.clear()
            self.received_controls.clear()
            self.unsigned_dropped_commands.clear()
            self._queued_deltas_after_pushall.clear()

    # ------------------------------------------------------------------
    # Server Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> int:
        if self._running.is_set():
            return self.port
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        self._ssl_ctx = ctx

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        sock.settimeout(0.25)
        self._listen_sock = sock
        self.port = int(sock.getsockname()[1])
        self._running.set()
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name=f"MockBambuMQTT-{self.port}",
            daemon=True,
        )
        self._accept_thread.start()
        return self.port

    def stop(self) -> None:
        self._running.clear()
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
            self._listen_sock = None

        with self._lock:
            sessions = list(self._sessions)
            self._sessions.clear()
            active = list(self._active_sockets)
            self._active_sockets.clear()

        seen_sock_ids: set[int] = set()
        for sock in [*(sess.sock for sess in sessions), *active]:
            sid = id(sock)
            if sid in seen_sock_ids:
                continue
            seen_sock_ids.add(sid)
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None

        for t in self._client_threads:
            t.join(timeout=1.0)
        self._client_threads.clear()

    # ------------------------------------------------------------------
    # Internal MQTT Packet Loop & Device Command Handling
    # ------------------------------------------------------------------

    def _register_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.add(sock)

    def _unregister_socket(self, sock: socket.socket | None) -> None:
        if sock is None:
            return
        with self._lock:
            self._active_sockets.discard(sock)

    def _next_seq(self) -> str:
        val = str(self._sequence_counter)
        self._sequence_counter += 1
        return val

    def _accept_loop(self) -> None:
        while self._running.is_set() and self._listen_sock is not None:
            try:
                raw_conn, _ = self._listen_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._handle_client,
                args=(raw_conn,),
                daemon=True,
            )
            self._client_threads.append(t)
            t.start()

    def _read_packet(self, tls_sock: ssl.SSLSocket, rx_buf: bytearray) -> tuple[int, bytes] | None:
        """Read one full MQTT control packet returning ``(header_byte0, body_bytes)``."""
        while self._running.is_set():
            if len(rx_buf) >= 2:
                try:
                    rem_len, body_start = decode_mqtt_varint_from_buffer(rx_buf, 1)
                except IndexError:
                    rem_len = -1
                    body_start = -1
                if rem_len >= 0 and len(rx_buf) >= body_start + rem_len:
                    byte0 = rx_buf[0]
                    body = bytes(rx_buf[body_start : body_start + rem_len])
                    del rx_buf[: body_start + rem_len]
                    return byte0, body

            if not self._running.is_set():
                return None
            try:
                chunk = tls_sock.recv(16384)
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                return None
            except TimeoutError:
                if not self._running.is_set():
                    return None
                continue
            except OSError:
                return None
            if not chunk:
                return None
            rx_buf.extend(chunk)
        return None

    def _send_publish_to_session(
        self,
        session: _MQTTClientSession,
        topic: str,
        payload_bytes: bytes,
        qos: int = 0,
    ) -> None:
        eff_qos = 1 if qos >= 1 else 0
        var_hdr = bytearray(encode_mqtt_utf8(topic))
        if eff_qos == 1:
            var_hdr.extend(struct.pack(">H", session.alloc_packet_id()))
        if session.proto_level == 5:
            var_hdr.append(0x00)  # 0-length MQTT v5 publish properties
        body = bytes(var_hdr) + payload_bytes
        byte0 = 0x30 | (eff_qos << 1)
        pkt = bytes([byte0]) + encode_mqtt_varint(len(body)) + body
        with session.send_lock:
            try:
                session.sock.sendall(pkt)
            except OSError:
                pass

    def _broadcast_topic(self, topic: str, payload_obj: dict[str, Any]) -> None:
        payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
        with self._lock:
            sessions = list(self._sessions)
        for sess in sessions:
            matched_qos: int | None = None
            with self._lock:
                subs = list(sess.subscriptions.items())
            for t_filter, sub_qos in subs:
                if mqtt_topic_matches(t_filter, topic):
                    matched_qos = max(matched_qos or 0, sub_qos)
            if matched_qos is not None:
                self._send_publish_to_session(sess, topic, payload_bytes, qos=matched_qos)

    def _broadcast_report(self, payload_obj: dict[str, Any]) -> None:
        self._broadcast_topic(f"device/{self.serial}/report", payload_obj)

    def _handle_bambu_request(self, topic: str, raw_payload: bytes, qos: int) -> None:
        text = raw_payload.decode("utf-8", errors="replace")
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            with self._lock:
                self.received_requests.append({
                    "topic": topic,
                    "qos": qos,
                    "payload": text,
                    "valid_json": False,
                    "timestamp": time.time(),
                })
            return

        with self._lock:
            self.received_requests.append({
                "topic": topic,
                "qos": qos,
                "payload": copy.deepcopy(msg),
                "valid_json": True,
                "timestamp": time.time(),
            })

        expected_req_topic = f"device/{self.serial}/request"
        if topic != expected_req_topic or not isinstance(msg, dict):
            return

        # 1. pushing.pushall
        if isinstance(msg.get("pushing"), dict):
            p_req = msg["pushing"]
            if p_req.get("command") == "pushall":
                with self._lock:
                    snap = copy.deepcopy(self._state)
                    snap["sequence_id"] = str(p_req.get("sequence_id", self._next_seq()))
                    pending_deltas: list[dict[str, Any]] = []
                    remaining: list[tuple[dict[str, Any], bool]] = []
                    for delta_dict, keep in self._queued_deltas_after_pushall:
                        pending_deltas.append(copy.deepcopy(delta_dict))
                        if keep:
                            remaining.append((delta_dict, keep))
                    self._queued_deltas_after_pushall = remaining

                self._broadcast_report({"print": snap})
                for delta_dict in pending_deltas:
                    with self._lock:
                        seq = self._next_seq()
                    self._broadcast_report({
                        "print": {
                            "command": "push_status",
                            "sequence_id": seq,
                            **delta_dict,
                        }
                    })

        # 2. info.get_version
        if isinstance(msg.get("info"), dict):
            i_req = msg["info"]
            if i_req.get("command") == "get_version":
                seq = str(i_req.get("sequence_id", self._next_seq()))
                self._broadcast_report({
                    "info": {
                        "command": "get_version",
                        "sequence_id": seq,
                        "module": [
                            {
                                "name": "ota",
                                "sw_ver": "01.03.00.00",
                                "hw_ver": "AP05",
                                "sn": self.serial,
                            }
                        ],
                        "result": "success",
                    }
                })

        # 3. print.* commands
        if isinstance(msg.get("print"), dict):
            p_cmd = msg["print"]
            cmd_name = str(p_cmd.get("command", ""))
            seq = str(p_cmd.get("sequence_id", self._next_seq()))

            with self._lock:
                dev_mode = self.developer_mode_enabled
            if not dev_mode and cmd_name in self._UNSIGNED_GUARDED_PRINT_COMMANDS:
                hdr_obj = msg.get("header") or msg.get(" header") or {}
                has_sig = bool(
                    (hdr_obj.get("sign") if isinstance(hdr_obj, dict) else False)
                    or p_cmd.get("signature")
                )
                if not has_sig:
                    with self._lock:
                        self.unsigned_dropped_commands.append({
                            "command": cmd_name,
                            "qos": qos,
                            "payload": copy.deepcopy(p_cmd),
                        })
                    return

            if cmd_name == "project_file":
                recorded = copy.deepcopy(p_cmd)
                recorded["_mqtt_qos"] = qos
                delta = {
                    "gcode_state": "RUNNING",
                    "stg_cur": 0,
                    "mc_percent": 5,
                    "mc_remaining_time": 42,
                    "layer_num": 2,
                    "total_layer_num": 120,
                    "nozzle_temper": 220.0,
                    "nozzle_target_temper": 220.0,
                    "bed_temper": 55.0,
                    "bed_target_temper": 55.0,
                    "subtask_name": str(p_cmd.get("subtask_name", "print_job")),
                }
                with self._lock:
                    self.received_project_files.append(recorded)
                    for k, v in delta.items():
                        self._state[k] = v
                self._broadcast_report({
                    "print": {
                        "command": "project_file",
                        "sequence_id": seq,
                        "result": "SUCCESS",
                        "reason": "SUCCESS",
                    }
                })
                self.publish_delta_status(delta, update_state=False)

            elif cmd_name == "pause":
                with self._lock:
                    self.received_controls.append({
                        "command": "pause",
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {"command": "pause", "sequence_id": seq, "result": "SUCCESS"}
                })
                self.publish_delta_status({"gcode_state": "PAUSE"}, update_state=True)

            elif cmd_name == "resume":
                with self._lock:
                    self.received_controls.append({
                        "command": "resume",
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {"command": "resume", "sequence_id": seq, "result": "SUCCESS"}
                })
                self.publish_delta_status({"gcode_state": "RUNNING"}, update_state=True)

            elif cmd_name == "stop":
                with self._lock:
                    self.received_controls.append({
                        "command": "stop",
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {"command": "stop", "sequence_id": seq, "result": "SUCCESS"}
                })
                self.publish_delta_status(
                    {
                        "gcode_state": "IDLE",
                        "stg_cur": -1,
                        "mc_percent": 0,
                        "mc_remaining_time": 0,
                        "nozzle_target_temper": 0.0,
                        "bed_target_temper": 0.0,
                    },
                    update_state=True,
                )

            elif cmd_name == "print_speed":
                raw_param = p_cmd.get("param", "2")
                try:
                    spd_lvl = int(raw_param)
                except (TypeError, ValueError):
                    spd_lvl = 2
                spd_mag_map = {1: 50, 2: 100, 3: 124, 4: 166}
                with self._lock:
                    self.received_controls.append({
                        "command": "print_speed",
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {
                        "command": "print_speed",
                        "sequence_id": seq,
                        "param": str(spd_lvl),
                        "result": "SUCCESS",
                    }
                })
                self.publish_delta_status(
                    {"spd_lvl": spd_lvl, "spd_mag": spd_mag_map.get(spd_lvl, 100)},
                    update_state=True,
                )

            elif cmd_name == "skip_objects":
                obj_list = [int(x) for x in p_cmd.get("obj_list", [])]
                with self._lock:
                    self.received_controls.append({
                        "command": "skip_objects",
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {
                        "command": "skip_objects",
                        "sequence_id": seq,
                        "obj_list": obj_list,
                        "result": "SUCCESS",
                    }
                })
                self.publish_delta_status({"s_obj": obj_list}, update_state=True)

            elif cmd_name:
                with self._lock:
                    self.received_controls.append({
                        "command": cmd_name,
                        "qos": qos,
                        "payload": copy.deepcopy(p_cmd),
                    })
                self._broadcast_report({
                    "print": {"command": cmd_name, "sequence_id": seq, "result": "SUCCESS"}
                })

        # 4. system.* commands (e.g., ledctrl)
        if isinstance(msg.get("system"), dict):
            s_cmd = msg["system"]
            cmd_name = str(s_cmd.get("command", ""))
            seq = str(s_cmd.get("sequence_id", self._next_seq()))
            if cmd_name == "ledctrl":
                led_node = str(s_cmd.get("led_node", "chamber_light"))
                led_mode = str(s_cmd.get("led_mode", "on"))
                with self._lock:
                    self.received_controls.append({
                        "command": "ledctrl",
                        "qos": qos,
                        "payload": copy.deepcopy(s_cmd),
                    })
                lights = [{"node": led_node, "mode": led_mode}]
                self._broadcast_report({
                    "system": {
                        "sequence_id": seq,
                        "command": "ledctrl",
                        "led_node": led_node,
                        "led_mode": led_mode,
                        "result": "success",
                    }
                })
                self.publish_delta_status({"lights_report": lights}, update_state=True)

    def _handle_client(self, raw_conn: socket.socket) -> None:
        self._register_socket(raw_conn)
        raw_conn.settimeout(0.5)
        if self._ssl_ctx is None:
            self._unregister_socket(raw_conn)
            try:
                raw_conn.close()
            except OSError:
                pass
            return
        tls_sock: ssl.SSLSocket | None = None
        session: _MQTTClientSession | None = None
        try:
            tls_sock = self._ssl_ctx.wrap_socket(raw_conn, server_side=True)
            tls_sock.settimeout(0.5)
            self._register_socket(tls_sock)
            rx_buf = bytearray()

            # First packet MUST be CONNECT (type 1)
            first = self._read_packet(tls_sock, rx_buf)
            if first is None:
                return
            byte0, body = first
            if (byte0 >> 4) != 1:
                return

            proto_name, idx = decode_mqtt_utf8(body, 0)
            if proto_name not in ("MQTT", "MQIsdp") or idx + 4 > len(body):
                return
            proto_level = body[idx]
            conn_flags = body[idx + 1]
            # keepalive = struct.unpack(">H", body[idx + 2 : idx + 4])[0]
            idx += 4

            if proto_level == 5:
                prop_len, idx = decode_mqtt_varint_from_buffer(body, idx)
                idx += prop_len

            client_id, idx = decode_mqtt_utf8(body, idx)

            has_will = bool(conn_flags & 0x04)
            has_pass = bool(conn_flags & 0x40)
            has_user = bool(conn_flags & 0x80)

            if has_will:
                if proto_level == 5:
                    wprop_len, idx = decode_mqtt_varint_from_buffer(body, idx)
                    idx += wprop_len
                _, idx = decode_mqtt_utf8(body, idx)
                _, idx = decode_mqtt_binary(body, idx)

            username = ""
            password = ""
            if has_user and idx < len(body):
                username, idx = decode_mqtt_utf8(body, idx)
            if has_pass and idx < len(body):
                pw_bytes, idx = decode_mqtt_binary(body, idx)
                password = pw_bytes.decode("utf-8", errors="replace")

            if username != "bblp" or password != self.access_code:
                with self._lock:
                    self.auth_failures += 1
                if proto_level == 5:
                    # 0x87 = Not authorized in MQTT 5.0
                    tls_sock.sendall(b"\x20\x03\x00\x87\x00")
                else:
                    # 0x05 = Connection Refused, not authorized in MQTT 3.1.1
                    tls_sock.sendall(b"\x20\x02\x00\x05")
                return

            if proto_level == 5:
                tls_sock.sendall(b"\x20\x03\x00\x00\x00")
            else:
                tls_sock.sendall(b"\x20\x02\x00\x00")

            session = _MQTTClientSession(
                sock=tls_sock,
                proto_level=proto_level,
                client_id=client_id,
            )
            with self._lock:
                self._sessions.add(session)

            while self._running.is_set():
                pkt = self._read_packet(tls_sock, rx_buf)
                if pkt is None:
                    break
                p_byte0, p_body = pkt
                ptype = p_byte0 >> 4

                if ptype == 8:  # SUBSCRIBE
                    if len(p_body) < 2:
                        break
                    packet_id = struct.unpack(">H", p_body[:2])[0]
                    pos = 2
                    if proto_level == 5:
                        plen, pos = decode_mqtt_varint_from_buffer(p_body, pos)
                        pos += plen
                    granted: list[int] = []
                    while pos < len(p_body):
                        t_filter, pos = decode_mqtt_utf8(p_body, pos)
                        if pos >= len(p_body):
                            break
                        req_qos = p_body[pos] & 0x03
                        pos += 1
                        g_qos = min(req_qos, 1)
                        with self._lock:
                            session.subscriptions[t_filter] = g_qos
                        granted.append(g_qos)
                    suback_body = bytearray(struct.pack(">H", packet_id))
                    if proto_level == 5:
                        suback_body.append(0x00)
                    suback_body.extend(granted)
                    with session.send_lock:
                        tls_sock.sendall(
                            b"\x90" + encode_mqtt_varint(len(suback_body)) + bytes(suback_body)
                        )

                elif ptype == 10:  # UNSUBSCRIBE
                    if len(p_body) < 2:
                        break
                    packet_id = struct.unpack(">H", p_body[:2])[0]
                    pos = 2
                    if proto_level == 5:
                        plen, pos = decode_mqtt_varint_from_buffer(p_body, pos)
                        pos += plen
                    while pos < len(p_body):
                        t_filter, pos = decode_mqtt_utf8(p_body, pos)
                        with self._lock:
                            session.subscriptions.pop(t_filter, None)
                    if proto_level == 5:
                        unsub_body = struct.pack(">H", packet_id) + b"\x00\x00"
                        with session.send_lock:
                            tls_sock.sendall(b"\xB0\x04" + unsub_body)
                    else:
                        with session.send_lock:
                            tls_sock.sendall(b"\xB0\x02" + struct.pack(">H", packet_id))

                elif ptype == 3:  # PUBLISH
                    qos = (p_byte0 >> 1) & 0x03
                    topic, pos = decode_mqtt_utf8(p_body, 0)
                    packet_id = 0
                    if qos > 0:
                        if pos + 2 > len(p_body):
                            break
                        packet_id = struct.unpack(">H", p_body[pos : pos + 2])[0]
                        pos += 2
                    if proto_level == 5:
                        plen, pos = decode_mqtt_varint_from_buffer(p_body, pos)
                        pos += plen
                    app_payload = p_body[pos:]

                    if qos == 1:
                        with session.send_lock:
                            tls_sock.sendall(b"\x40\x02" + struct.pack(">H", packet_id))
                        self._handle_bambu_request(topic, app_payload, qos=1)
                    elif qos == 2:
                        session.qos2_cache[packet_id] = (topic, app_payload)
                        with session.send_lock:
                            tls_sock.sendall(b"\x50\x02" + struct.pack(">H", packet_id))
                    else:
                        self._handle_bambu_request(topic, app_payload, qos=0)

                elif ptype == 6:  # PUBREL (QoS 2 step 2)
                    if len(p_body) >= 2:
                        packet_id = struct.unpack(">H", p_body[:2])[0]
                        cached = session.qos2_cache.pop(packet_id, None)
                        with session.send_lock:
                            tls_sock.sendall(b"\x70\x02" + struct.pack(">H", packet_id))
                        if cached is not None:
                            self._handle_bambu_request(cached[0], cached[1], qos=2)

                elif ptype in (4, 5, 7):  # PUBACK / PUBREC / PUBCOMP from client
                    continue

                elif ptype == 12:  # PINGREQ
                    with session.send_lock:
                        tls_sock.sendall(b"\xD0\x00")

                elif ptype == 14:  # DISCONNECT
                    break

        except OSError:
            pass
        finally:
            if session is not None:
                with self._lock:
                    self._sessions.discard(session)
            self._unregister_socket(tls_sock)
            self._unregister_socket(raw_conn)
            if tls_sock is not None:
                try:
                    tls_sock.close()
                except OSError:
                    pass
            else:
                try:
                    raw_conn.close()
                except OSError:
                    pass
