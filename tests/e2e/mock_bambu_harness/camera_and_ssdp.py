"""Loopback Bambu Lab camera servers (:322 RTSPS & :6000 raw TLS) and UDP SSDP responder.

100% pure Python 3.12 stdlib with zero third-party runtime imports (no PIL/av/cryptography).
Embeds a real 64x48 baseline YUV 4:2:0 color-bars JPEG (``DEFAULT_TEST_JPEG_BYTES``, 2454 bytes)
with valid ``Tq=0`` & ``Tq=1`` DQT tables and multi-fragment SOS scan data so both ``:6000``
binary TLS framing and ``:322`` RFC 2435 TCP-interleaved RTP/JPEG streaming decode cleanly in
PyAV (``av.open("rtsps://...")``), Pillow, and pure-Python clients.
"""

from __future__ import annotations

import base64
from pathlib import Path
import socket
import ssl
import struct
import threading
import time
import urllib.parse

# Real 64x48 baseline YUV 4:2:0 color-bars + Bambu green footer JPEG (2454 bytes;
# 1829-byte entropy scan data -> naturally spans 2 RFC 2435 RTP fragments at MTU 1300).
_DEFAULT_TEST_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYF"
    "BgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/2wBDAQICAgICAgUDAwUKBwYHCgoKCgoK"
    "CgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgr/wAARCAAwAEADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD9rWeF"
    "YQJ7Zo4DBkxTTCNY1AZmQKmGU4NygBHG1enBPjkM9yJFkt23St+7c2sAVWlVuAZDwR5sYJyB/r+x"
    "OT7HbxbJIpIV82YSth4YuPPDHpK/QeYvfGBcY+XPPjPmWyeUpmiQf6oSzyGR9p2qsm0fKThrdh0w"
    "UP3T1/iP6Y//ADI/+5n/AN1z6Th7/l7/ANu/qfL0SpK8cUJXIVk3yOZZBGAAJdo+XIU279seWx+U"
    "9fHSriGM3haOFVZzCziJFjw58rYPmUhWnTtzGv3QefZGncQjz4JxFE2JIDiBFjIZigU4OFV51OD1"
    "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"
    "kf/Z"
)

DEFAULT_TEST_JPEG_BYTES: bytes = base64.b64decode(_DEFAULT_TEST_JPEG_B64)


def extract_rfc2435_jpeg_components(jpeg_bytes: bytes) -> tuple[int, int, bytes, bytes, bytes]:
    """Parse baseline YUV 4:2:0 JPEG returning ``(width, height, q0_64b, q1_64b, scan_data)``."""
    if not (jpeg_bytes.startswith(b"\xff\xd8") and jpeg_bytes.endswith(b"\xff\xd9")):
        raise ValueError("Invalid JPEG buffer (missing SOI/EOI markers)")

    idx = 2
    width = 0
    height = 0
    q0: bytes | None = None
    q1: bytes | None = None
    scan_data: bytes | None = None
    n = len(jpeg_bytes)

    while idx < n:
        if jpeg_bytes[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and jpeg_bytes[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = jpeg_bytes[idx]
        idx += 1
        if marker == 0xD9:  # EOI
            break
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", jpeg_bytes[idx : idx + 2])[0]
        if marker == 0xDA:  # SOS
            sos_end = idx + seg_len
            eoi_pos = jpeg_bytes.rfind(b"\xff\xd9")
            scan_data = jpeg_bytes[sos_end:eoi_pos]
            break

        seg = jpeg_bytes[idx + 2 : idx + seg_len]
        if marker == 0xDB:  # DQT
            pos = 0
            while pos + 65 <= len(seg):
                pq_tq = seg[pos]
                tq = pq_tq & 0x0F
                tbl = seg[pos + 1 : pos + 65]
                if tq == 0:
                    q0 = tbl
                elif tq == 1:
                    q1 = tbl
                pos += 65
        elif marker in (0xC0, 0xC2) and len(seg) >= 5:
            height = struct.unpack(">H", seg[1:3])[0]
            width = struct.unpack(">H", seg[3:5])[0]

        idx += seg_len

    if width <= 0 or height <= 0 or q0 is None or scan_data is None:
        raise ValueError("JPEG missing SOF0, DQT, or SOS scan data required for RFC 2435")
    if q1 is None:
        q1 = q0
    return width, height, q0, q1, scan_data


def build_rfc2435_interleaved_rtp_frames(
    jpeg_bytes: bytes,
    *,
    seq_start: int = 1,
    timestamp: int = 9000,
    ssrc: int = 0x12345678,
    rtp_channel: int = 0,
    max_payload: int = 1300,
) -> tuple[list[bytes], int]:
    """Packetize a baseline YUV420 JPEG into RTSP TCP-interleaved RFC 2435 RTP/JPEG frames."""
    width, height, q0, q1, scan_data = extract_rfc2435_jpeg_components(jpeg_bytes)
    w_blocks = width // 8
    h_blocks = height // 8
    q_hdr = struct.pack(">BBH", 0, 0, len(q0) + len(q1)) + q0 + q1

    tcp_frames: list[bytes] = []
    seq = seq_start
    offset = 0
    total_scan = len(scan_data)
    while offset < total_scan:
        frag = scan_data[offset : offset + max_payload]
        is_last = (offset + len(frag)) >= total_scan
        jpeg_main_hdr = bytes([
            0,  # Type-specific
            (offset >> 16) & 0xFF,
            (offset >> 8) & 0xFF,
            offset & 0xFF,
            1,    # Type = 1 (YUV 4:2:0)
            255,  # Q = 255 (dynamic quantization table in first fragment)
            w_blocks & 0xFF,
            h_blocks & 0xFF,
        ])
        payload = jpeg_main_hdr + (q_hdr if offset == 0 else b"") + frag
        m_pt = (0x80 | 26) if is_last else 26  # PT=26 (JPEG), M=1 on last fragment
        rtp_hdr = struct.pack(">BBHII", 0x80, m_pt, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc)
        rtp_pkt = rtp_hdr + payload
        tcp_frame = struct.pack(">BBH", 0x24, rtp_channel & 0xFF, len(rtp_pkt)) + rtp_pkt
        tcp_frames.append(tcp_frame)
        seq = (seq + 1) & 0xFFFF
        offset += len(frag)

    return tcp_frames, seq


# Standard baseline JPEG Luminance & Chrominance Huffman tables (Annex K.3 of ITU-T T.81 / RFC 2435 Appendix B)
_STD_DHT_SEGMENT = bytes.fromhex(
    "FFC401A2"
    # Luminance DC (class 0, id 0)
    "00"
    "00010501010101010100000000000000"
    "000102030405060708090A0B"
    # Chrominance DC (class 0, id 1)
    "01"
    "00030101010101010101010000000000"
    "000102030405060708090A0B"
    # Luminance AC (class 1, id 0)
    "10"
    "0002010303020403050504040000017D"
    "01020300041105122131410613516107"
    "227114328191A1082342B1C11552D1F0"
    "2433627282090A161718191A25262728"
    "292A3435363738393A43444546474849"
    "4A535455565758595A63646566676869"
    "6A737475767778797A83848586878889"
    "8A92939495969798999AA2A3A4A5A6A7"
    "A8A9AAB2B3B4B5B6B7B8B9BAC2C3C4C5"
    "C6C7C8C9CAD2D3D4D5D6D7D8D9DAE1E2"
    "E3E4E5E6E7E8E9EAF1F2F3F4F5F6F7F8"
    "F9FA"
    # Chrominance AC (class 1, id 1)
    "11"
    "00020102040403040705040400010277"
    "00010203110405213106124151076171"
    "1322328108144291A1B1C109233352F0"
    "156272D10A162434E125F11718191A26"
    "2728292A35363738393A434445464748"
    "494A535455565758595A636465666768"
    "696A737475767778797A828384858687"
    "88898A92939495969798999AA2A3A4A5"
    "A6A7A8A9AAB2B3B4B5B6B7B8B9BAC2C3"
    "C4C5C6C7C8C9CAD2D3D4D5D6D7D8D9DA"
    "E2E3E4E5E6E7E8E9EAF2F3F4F5F6F7F8"
    "F9FA"
)


def reassemble_rfc2435_rtp_jpeg(rtp_packets: list[bytes]) -> bytes:
    """Reassemble RFC 2435 RTP/JPEG fragments into a complete baseline JPEG file (pure stdlib)."""
    q0 = b""
    q1 = b""
    width = 0
    height = 0
    scan_buf = bytearray()

    for pkt in rtp_packets:
        if len(pkt) < 20:
            continue
        payload = pkt[12:]
        frag_offset = (payload[1] << 16) | (payload[2] << 8) | payload[3]
        q_val = payload[5]
        w_blocks = payload[6]
        h_blocks = payload[7]
        pos = 8
        if frag_offset == 0:
            width = w_blocks * 8
            height = h_blocks * 8
            if q_val >= 128 and pos + 4 <= len(payload):
                q_len = struct.unpack(">H", payload[pos + 2 : pos + 4])[0]
                pos += 4
                q_tables = payload[pos : pos + q_len]
                pos += q_len
                if len(q_tables) >= 128:
                    q0 = q_tables[:64]
                    q1 = q_tables[64:128]
                elif len(q_tables) >= 64:
                    q0 = q_tables[:64]
                    q1 = q0
        scan_buf.extend(payload[pos:])

    if not q0 or width <= 0 or height <= 0 or not scan_buf:
        raise ValueError("Incomplete RFC 2435 RTP/JPEG packet sequence")

    dqt0 = b"\xff\xdb\x00\x43\x00" + q0
    dqt1 = b"\xff\xdb\x00\x43\x01" + q1
    sof0 = (
        b"\xff\xc0\x00\x11\x08"
        + struct.pack(">HH", height, width)
        + b"\x03"
        + b"\x01\x22\x00"  # Y: 2x2 subsampling (YUV 4:2:0), table 0
        + b"\x02\x11\x01"  # Cb: 1x1, table 1
        + b"\x03\x11\x01"  # Cr: 1x1, table 1
    )
    sos = b"\xff\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"
    return b"\xff\xd8" + dqt0 + dqt1 + sof0 + _STD_DHT_SEGMENT + sos + bytes(scan_buf) + b"\xff\xd9"


class MockTLS6000CameraServer:
    """Loopback raw TLS :6000-style binary JPEG server (P1P, P1S, A1, A1 Mini)."""

    def __init__(
        self,
        cert_path: str | Path,
        key_path: str | Path,
        access_code: str = "A7K9P2Q4",
        jpeg_bytes: bytes = DEFAULT_TEST_JPEG_BYTES,
        frames_per_client: int = 2,
    ) -> None:
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        self.access_code = access_code
        self.jpeg_bytes = jpeg_bytes
        self.frames_per_client = frames_per_client

        # Optional Tier 2 fault injection (send 16-byte header claiming full JPEG, then truncate)
        self.truncate_frame_bytes: int | None = None

        self._lock = threading.Lock()
        self.auth_failures: int = 0
        self.frames_sent: int = 0

        self._ssl_ctx: ssl.SSLContext | None = None
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._client_threads: list[threading.Thread] = []
        self._active_sockets: set[socket.socket] = set()
        self._running = threading.Event()
        self.port: int = 0

    def reset_recorded(self) -> None:
        with self._lock:
            self.auth_failures = 0
            self.frames_sent = 0
        self.truncate_frame_bytes = None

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
            name=f"MockTLS6000Camera-{self.port}",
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
            active = list(self._active_sockets)
            self._active_sockets.clear()
        for s in active:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None

        for t in self._client_threads:
            t.join(timeout=1.0)
        self._client_threads.clear()

    def _accept_loop(self) -> None:
        while self._running.is_set() and self._listen_sock is not None:
            try:
                raw_conn, _ = self._listen_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(raw_conn,), daemon=True)
            self._client_threads.append(t)
            t.start()

    @staticmethod
    def _recv_exact(sock: ssl.SSLSocket, nbytes: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < nbytes:
            try:
                chunk = sock.recv(nbytes - len(buf))
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError, OSError):
                return None
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _handle_client(self, raw_conn: socket.socket) -> None:
        raw_conn.settimeout(5.0)
        if self._ssl_ctx is None:
            raw_conn.close()
            return
        tls_sock: ssl.SSLSocket | None = None
        try:
            tls_sock = self._ssl_ctx.wrap_socket(raw_conn, server_side=True)
            with self._lock:
                self._active_sockets.add(tls_sock)

            auth_pkt = self._recv_exact(tls_sock, 80)
            if auth_pkt is None:
                return
            payload_size, magic, flags, reserved, raw_user, raw_pass = struct.unpack(
                "<IIII32s32s", auth_pkt
            )
            user = raw_user.split(b"\x00", 1)[0]
            passwd = raw_pass.split(b"\x00", 1)[0]

            if (
                payload_size != 0x40
                or magic != 0x3000
                or flags != 0
                or reserved != 0
                or user != b"bblp"
                or passwd != self.access_code.encode("utf-8")
            ):
                with self._lock:
                    self.auth_failures += 1
                return

            jpeg = self.jpeg_bytes
            frame_hdr = struct.pack("<IIII", len(jpeg), 0, 1, 0)
            if self.truncate_frame_bytes is not None:
                tls_sock.sendall(frame_hdr + jpeg[: max(0, self.truncate_frame_bytes)])
                return

            for idx in range(max(1, self.frames_per_client)):
                tls_sock.sendall(frame_hdr + jpeg)
                with self._lock:
                    self.frames_sent += 1
                if idx + 1 < self.frames_per_client:
                    time.sleep(0.02)
        except OSError:
            pass
        finally:
            if tls_sock is not None:
                with self._lock:
                    self._active_sockets.discard(tls_sock)
                try:
                    tls_sock.close()
                except OSError:
                    pass
            else:
                try:
                    raw_conn.close()
                except OSError:
                    pass


class MockRTSPSCameraServer:
    """Loopback RTSPS :322-style TCP-interleaved RFC 2435 RTP/JPEG server (P2S, X1C, X1E, H2S, H2D)."""

    def __init__(
        self,
        cert_path: str | Path,
        key_path: str | Path,
        access_code: str = "A7K9P2Q4",
        jpeg_bytes: bytes = DEFAULT_TEST_JPEG_BYTES,
        require_auth: bool = True,
        play_frame_count: int = 75,
        frame_interval_s: float = 0.010,
    ) -> None:
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        self.access_code = access_code
        self.jpeg_bytes = jpeg_bytes
        self.require_auth = require_auth
        self.play_frame_count = play_frame_count
        self.frame_interval_s = frame_interval_s

        self._lock = threading.Lock()
        self.auth_failures: int = 0
        self.frames_streamed: int = 0

        self._ssl_ctx: ssl.SSLContext | None = None
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._client_threads: list[threading.Thread] = []
        self._active_sockets: set[socket.socket] = set()
        self._running = threading.Event()
        self.port: int = 0

    def reset_recorded(self) -> None:
        with self._lock:
            self.auth_failures = 0
            self.frames_streamed = 0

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
            name=f"MockRTSPSCamera-{self.port}",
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
            active = list(self._active_sockets)
            self._active_sockets.clear()
        for s in active:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None

        for t in self._client_threads:
            t.join(timeout=1.0)
        self._client_threads.clear()

    def _accept_loop(self) -> None:
        while self._running.is_set() and self._listen_sock is not None:
            try:
                raw_conn, _ = self._listen_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(raw_conn,), daemon=True)
            self._client_threads.append(t)
            t.start()

    def _verify_rtsp_auth(self, req_uri: str, headers: dict[str, str]) -> tuple[bool, bool]:
        """Return ``(authorized, had_explicit_bad_credentials)``."""
        expected = f"bblp:{self.access_code}"
        auth_hdr = headers.get("authorization", "").strip()
        if auth_hdr:
            if auth_hdr.lower().startswith("basic "):
                b64_part = auth_hdr[6:].strip()
                try:
                    decoded = base64.b64decode(b64_part).decode("utf-8", errors="replace")
                except Exception:
                    return False, True
                if decoded == expected:
                    return True, False
            return False, True

        # Check URI userinfo fallback if client passed rtsps://bblp:code@host/... directly
        try:
            parsed = urllib.parse.urlsplit(req_uri)
            if parsed.username is not None or parsed.password is not None:
                u = urllib.parse.unquote(parsed.username or "")
                p = urllib.parse.unquote(parsed.password or "")
                if f"{u}:{p}" == expected:
                    return True, False
                return False, True
        except Exception:
            pass

        if not self.require_auth:
            return True, False
        return False, False

    def _handle_client(self, raw_conn: socket.socket) -> None:
        raw_conn.settimeout(5.0)
        if self._ssl_ctx is None:
            raw_conn.close()
            return
        tls_sock: ssl.SSLSocket | None = None
        try:
            tls_sock = self._ssl_ctx.wrap_socket(raw_conn, server_side=True)
            with self._lock:
                self._active_sockets.add(tls_sock)

            rx_buf = b""
            rtp_channel = 0
            session_id = "12345678"

            while self._running.is_set():
                while b"\r\n\r\n" not in rx_buf:
                    try:
                        chunk = tls_sock.recv(4096)
                    except (ssl.SSLEOFError, ssl.SSLZeroReturnError, OSError):
                        return
                    if not chunk:
                        return
                    rx_buf += chunk
                    if len(rx_buf) > 65536:
                        return

                raw_hdr, rx_buf = rx_buf.split(b"\r\n\r\n", 1)
                lines = raw_hdr.decode("utf-8", errors="replace").split("\r\n")
                if not lines or not lines[0].strip():
                    continue
                req_parts = lines[0].strip().split()
                if len(req_parts) < 2:
                    continue
                method = req_parts[0].upper()
                req_uri = req_parts[1]

                headers: dict[str, str] = {}
                for hline in lines[1:]:
                    if ":" in hline:
                        hk, hv = hline.split(":", 1)
                        headers[hk.strip().lower()] = hv.strip()

                cseq = headers.get("cseq", "1")
                authorized, bad_creds = self._verify_rtsp_auth(req_uri, headers)
                if not authorized:
                    if bad_creds:
                        with self._lock:
                            self.auth_failures += 1
                    resp_401 = (
                        f"RTSP/1.0 401 Unauthorized\r\n"
                        f"CSeq: {cseq}\r\n"
                        f'WWW-Authenticate: Basic realm="Bambu"\r\n\r\n'
                    )
                    tls_sock.sendall(resp_401.encode("utf-8"))
                    continue

                if method == "OPTIONS":
                    resp = (
                        f"RTSP/1.0 200 OK\r\n"
                        f"CSeq: {cseq}\r\n"
                        f"Public: OPTIONS, DESCRIBE, SETUP, TEARDOWN, PLAY\r\n\r\n"
                    )
                    tls_sock.sendall(resp.encode("utf-8"))

                elif method == "DESCRIBE":
                    clean_base = req_uri.rstrip("/") + "/"
                    sdp = (
                        "v=0\r\n"
                        "o=- 0 0 IN IP4 127.0.0.1\r\n"
                        "s=Bambu Lab P2S Live\r\n"
                        "t=0 0\r\n"
                        "m=video 0 RTP/AVP 26\r\n"
                        "a=rtpmap:26 JPEG/90000\r\n"
                        "a=control:trackID=0\r\n"
                    ).encode("utf-8")
                    resp = (
                        f"RTSP/1.0 200 OK\r\n"
                        f"CSeq: {cseq}\r\n"
                        f"Content-Base: {clean_base}\r\n"
                        f"Content-Type: application/sdp\r\n"
                        f"Content-Length: {len(sdp)}\r\n\r\n"
                    ).encode("utf-8") + sdp
                    tls_sock.sendall(resp)

                elif method == "SETUP":
                    transport_req = headers.get("transport", "")
                    rtp_channel = 0
                    if "interleaved=" in transport_req:
                        after = transport_req.split("interleaved=", 1)[1].split(";", 1)[0]
                        first_ch = after.split("-", 1)[0].strip()
                        if first_ch.isdigit():
                            rtp_channel = int(first_ch)
                    rtcp_channel = rtp_channel + 1
                    resp = (
                        f"RTSP/1.0 200 OK\r\n"
                        f"CSeq: {cseq}\r\n"
                        f"Transport: RTP/AVP/TCP;unicast;interleaved={rtp_channel}-{rtcp_channel}\r\n"
                        f"Session: {session_id}\r\n\r\n"
                    )
                    tls_sock.sendall(resp.encode("utf-8"))

                elif method == "PLAY":
                    resp = (
                        f"RTSP/1.0 200 OK\r\n"
                        f"CSeq: {cseq}\r\n"
                        f"Session: {session_id}\r\n\r\n"
                    )
                    tls_sock.sendall(resp.encode("utf-8"))

                    seq = 1
                    ts = 9000
                    for _ in range(max(60, self.play_frame_count)):
                        if not self._running.is_set():
                            break
                        tcp_frames, seq = build_rfc2435_interleaved_rtp_frames(
                            self.jpeg_bytes,
                            seq_start=seq,
                            timestamp=ts,
                            rtp_channel=rtp_channel,
                        )
                        try:
                            tls_sock.sendall(b"".join(tcp_frames))
                        except OSError:
                            return
                        with self._lock:
                            self.frames_streamed += 1
                        ts = (ts + 3600) & 0xFFFFFFFF  # 25 fps @ 90 kHz clock
                        time.sleep(self.frame_interval_s)
                    return

                elif method == "TEARDOWN":
                    resp = (
                        f"RTSP/1.0 200 OK\r\n"
                        f"CSeq: {cseq}\r\n"
                        f"Session: {session_id}\r\n\r\n"
                    )
                    tls_sock.sendall(resp.encode("utf-8"))
                    return

                else:
                    resp = f"RTSP/1.0 501 Not Implemented\r\nCSeq: {cseq}\r\n\r\n"
                    tls_sock.sendall(resp.encode("utf-8"))

        except OSError:
            pass
        finally:
            if tls_sock is not None:
                with self._lock:
                    self._active_sockets.discard(tls_sock)
                try:
                    tls_sock.close()
                except OSError:
                    pass
            else:
                try:
                    raw_conn.close()
                except OSError:
                    pass


class MockBambuSSDPServer:
    """Loopback UDP SSDP discovery responder for Bambu Lab 3D printers."""

    SSDP_MULTICAST_GROUP = "239.255.255.250"
    BAMBU_SEARCH_TARGET = "urn:bambulab-com:device:3dprinter:1"

    def __init__(
        self,
        serial: str = "01P00A451800123",
        printer_name: str = "Workshop P2S",
        model_id: str = "N7",
        connect_mode: str = "lan",
        bind_state: str = "free",
        firmware_version: str = "01.03.00.00",
        location_ip: str = "127.0.0.1",
    ) -> None:
        self.serial = serial
        self.printer_name = printer_name
        self.model_id = model_id
        self.connect_mode = connect_mode
        self.bind_state = bind_state
        self.firmware_version = firmware_version
        self.location_ip = location_ip

        self.enabled: bool = True
        self.extra_devices: list[dict[str, str]] = []
        self.inject_malformed_packet: bool = False

        self._lock = threading.Lock()
        self.queries_received: int = 0

        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self.port: int = 0

    def reset_recorded(self) -> None:
        with self._lock:
            self.queries_received = 0
        self.enabled = True
        self.extra_devices.clear()
        self.inject_malformed_packet = False

    def start(self) -> int:
        if self._running.is_set():
            return self.port
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("0.0.0.0", 0))
        sock.settimeout(0.25)

        for iface_ip in ("0.0.0.0", "127.0.0.1"):
            try:
                mreq = socket.inet_aton(self.SSDP_MULTICAST_GROUP) + socket.inet_aton(iface_ip)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError:
                pass

        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self._running.set()
        self._thread = threading.Thread(
            target=self._serve_loop,
            name=f"MockBambuSSDP-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._running.clear()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    @classmethod
    def _build_response_bytes(
        cls,
        *,
        location_ip: str,
        serial: str,
        printer_name: str,
        model_id: str,
        connect_mode: str,
        bind_state: str,
        firmware_version: str,
    ) -> bytes:
        lines = [
            "HTTP/1.1 200 OK",
            "Server: Buildroot/2018.02-rc3 UPnP/1.0 ssdpd/1.8",
            f"Location: {location_ip}",
            f"ST: {cls.BAMBU_SEARCH_TARGET}",
            f"NT: {cls.BAMBU_SEARCH_TARGET}",
            "EXT:",
            f"USN: {serial}",
            "Cache-Control: max-age=1800",
            f"DevName.bambu.com: {printer_name}",
            f"DevModel.bambu.com: {model_id}",
            f"DevConnect.bambu.com: {connect_mode}",
            f"DevBind.bambu.com: {bind_state}",
            "Devseclink.bambu.com: secure",
            f"DevVersion.bambu.com: {firmware_version}",
            f"DevName.bambulab.com: {printer_name}",
            f"DevModel.bambulab.com: {model_id}",
            f"DevConnect.bambulab.com: {connect_mode}",
            f"DevBind.bambulab.com: {bind_state}",
            "Devseclink.bambulab.com: secure",
            f"DevVersion.bambulab.com: {firmware_version}",
            "",
            "",
        ]
        return "\r\n".join(lines).encode("utf-8")

    def _serve_loop(self) -> None:
        while self._running.is_set() and self._sock is not None:
            try:
                data, sender_addr = self._sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break

            text = data.decode("utf-8", errors="replace")
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue
            first_upper = lines[0].upper()
            if not (
                first_upper.startswith("M-SEARCH * HTTP/1.1")
                or first_upper.startswith("NOTIFY * HTTP/1.1")
            ):
                continue

            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            st = headers.get("st", headers.get("nt", ""))
            if st and st.lower() not in (
                self.BAMBU_SEARCH_TARGET.lower(),
                "ssdp:all",
                "upnp:rootdevice",
            ):
                continue

            with self._lock:
                self.queries_received += 1

            if not self.enabled:
                continue

            try:
                if self.inject_malformed_packet:
                    self._sock.sendto(b"CORRUPT_NON_HTTP_GARBAGE\x00\xff\r\n\r\n", sender_addr)

                primary = self._build_response_bytes(
                    location_ip=self.location_ip,
                    serial=self.serial,
                    printer_name=self.printer_name,
                    model_id=self.model_id,
                    connect_mode=self.connect_mode,
                    bind_state=self.bind_state,
                    firmware_version=self.firmware_version,
                )
                self._sock.sendto(primary, sender_addr)

                for extra in list(self.extra_devices):
                    pkt = self._build_response_bytes(
                        location_ip=extra.get("location_ip", "127.0.0.1"),
                        serial=extra.get("serial", "01S00C999900456"),
                        printer_name=extra.get("printer_name", "Second Bambu"),
                        model_id=extra.get("model_id", "C12"),
                        connect_mode=extra.get("connect_mode", "lan"),
                        bind_state=extra.get("bind_state", "free"),
                        firmware_version=extra.get("firmware_version", "01.07.00.00"),
                    )
                    self._sock.sendto(pkt, sender_addr)
            except OSError:
                pass
