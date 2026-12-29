"""Dual-protocol Bambu Lab camera snapshot client: RTSPS (`:322`) and Raw TLS Binary JPEG (`:6000`)."""

from __future__ import annotations

import base64
import io
import socket
import ssl
import struct
import time
import urllib.parse
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover - bare stdlib fallback
    Image = None  # type: ignore[assignment]

from ..models import CameraProtocol
from .errors import TransportError
from .ftps_client import _build_bambu_tls_context

# Standard JPEG luminance & chrominance tables for RFC 2435 (Section 4.2 / Appendix A) reconstruction
_STD_LUMA_QUANT = bytes([
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
])
_STD_CHROMA_QUANT = bytes([
    17, 18, 24, 47, 99, 99, 99, 99,
    18, 21, 26, 66, 99, 99, 99, 99,
    24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
])
_ZIGZAG_ORDER = (
    0, 1, 5, 6, 14, 15, 27, 28,
    2, 4, 7, 13, 16, 26, 29, 42,
    3, 8, 12, 17, 25, 30, 41, 43,
    9, 11, 18, 24, 31, 40, 44, 53,
    10, 19, 23, 32, 39, 45, 52, 54,
    20, 22, 33, 38, 46, 51, 55, 60,
    21, 34, 37, 47, 50, 56, 59, 61,
    35, 36, 48, 49, 57, 58, 62, 63,
)
_STD_DHT_SEGMENT = bytes.fromhex(
    "FFC401A2"
    "0000010501010101010100000000000000000102030405060708090A0B"
    "0100030101010101010101010000000000000102030405060708090A0B"
    "100002010303020403050504040000017D01020300041105122131410613516107"
    "227114328191A1082342B1C11552D1F02433627282090A161718191A2526272829"
    "2A3435363738393A434445464748494A535455565758595A636465666768696A73"
    "7475767778797A838485868788898A92939495969798999AA2A3A4A5A6A7A8A9AA"
    "B2B3B4B5B6B7B8B9BAC2C3C4C5C6C7C8C9CAD2D3D4D5D6D7D8D9DAE1E2E3E4E5E6"
    "E7E8E9EAF1F2F3F4F5F6F7F8F9FA"
    "110002010204040304070504040001027700010203110405213106124151076171"
    "1322328108144291A1B1C109233352F0156272D10A162434E125F11718191A2627"
    "28292A35363738393A434445464748494A535455565758595A636465666768696A"
    "737475767778797A82838485868788898A92939495969798999AA2A3A4A5A6A7A8"
    "A9AAB2B3B4B5B6B7B8B9BAC2C3C4C5C6C7C8C9CAD2D3D4D5D6D7D8D9DAE2E3E4E5"
    "E6E7E8E9EAF2F3F4F5F6F7F8F9FA"
)


def _scale_rfc2435_qtables(q: int) -> tuple[bytes, bytes]:
    q = max(1, min(99, q))
    s = (5000 // q) if q < 50 else (200 - q * 2)
    luma = bytearray(64)
    chroma = bytearray(64)
    for i in range(64):
        zi = _ZIGZAG_ORDER[i]
        lv = max(1, min(255, (_STD_LUMA_QUANT[i] * s + 50) // 100))
        cv = max(1, min(255, (_STD_CHROMA_QUANT[i] * s + 50) // 100))
        luma[zi] = lv
        chroma[zi] = cv
    return bytes(luma), bytes(chroma)


def _reconstruct_rfc2435_jpeg(
    *,
    jtype: int,
    q: int,
    width_px: int,
    height_px: int,
    qtables: bytes | None,
    scan_data: bytes,
) -> bytes:
    """Reconstruct a complete valid baseline JFIF JPEG (`FF D8 ... FF D9`) from RFC 2435 RTP/JPEG fragments."""
    if scan_data.startswith(b"\xff\xd8"):
        return scan_data if scan_data.endswith(b"\xff\xd9") else (scan_data + b"\xff\xd9")

    if qtables and len(qtables) >= 128:
        qt0, qt1 = qtables[:64], qtables[64:128]
    elif qtables and len(qtables) >= 64:
        qt0 = qt1 = qtables[:64]
    else:
        qt0, qt1 = _scale_rfc2435_qtables(q if 1 <= q <= 99 else 80)

    dqt0 = b"\xff\xdb\x00\x43\x00" + qt0
    dqt1 = b"\xff\xdb\x00\x43\x01" + qt1
    samp_y = 0x21 if (jtype & 1) == 0 else 0x22
    sof0 = (
        b"\xff\xc0\x00\x11\x08"
        + struct.pack(">HH", max(8, height_px), max(8, width_px))
        + bytes([3, 1, samp_y, 0, 2, 0x11, 1, 3, 0x11, 1])
    )
    sos = b"\xff\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"
    end_marker = b"" if scan_data.endswith(b"\xff\xd9") else b"\xff\xd9"
    return b"\xff\xd8" + dqt0 + dqt1 + sof0 + _STD_DHT_SEGMENT + sos + scan_data + end_marker


# All ITU-T T.81 Start-Of-Frame markers (0xC0..0xCF excluding 0xC4 DHT, 0xC8 JPG, 0xCC DAC)
_JPEG_SOF_MARKERS: frozenset[int] = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


def _parse_jpeg_dimensions_stdlib(jpeg_bytes: bytes) -> tuple[int, int]:
    """Validate JPEG marker framing, SOFn width/height, and non-empty SOS entropy scan using pure stdlib."""
    idx = 2
    n = len(jpeg_bytes)
    width = 0
    height = 0
    saw_sos = False

    while idx < n:
        if jpeg_bytes[idx] != 0xFF:
            raise TransportError("CORRUPT_CAMERA_FRAME", "Malformed JPEG stream: expected 0xFF marker prefix.")
        while idx < n and jpeg_bytes[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = jpeg_bytes[idx]
        idx += 1
        if marker == 0x00:
            raise TransportError("CORRUPT_CAMERA_FRAME", "Unexpected byte-stuffed 0xFF00 outside JPEG SOS scan.")
        if marker == 0xD9:  # EOI
            break
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > n:
            raise TransportError("CORRUPT_CAMERA_FRAME", "Truncated JPEG segment length.")
        seg_len = struct.unpack(">H", jpeg_bytes[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            raise TransportError("CORRUPT_CAMERA_FRAME", "Invalid or truncated JPEG marker segment.")
        if marker in _JPEG_SOF_MARKERS:
            seg = jpeg_bytes[idx + 2 : idx + seg_len]
            if len(seg) < 6:
                raise TransportError("CORRUPT_CAMERA_FRAME", "Truncated JPEG SOF header.")
            height, width = struct.unpack(">HH", seg[1:5])
            components = seg[5]
            if width <= 0 or height <= 0 or components <= 0:
                raise TransportError("CORRUPT_CAMERA_FRAME", "Invalid zero dimension or component count in JPEG SOF.")
        elif marker == 0xDA:  # SOS
            sos_end = idx + seg_len
            if (n - 2) <= sos_end:
                raise TransportError("CORRUPT_CAMERA_FRAME", "JPEG SOS segment contains empty entropy scan payload.")
            saw_sos = True
            break
        idx += seg_len

    if width <= 0 or height <= 0 or not saw_sos:
        raise TransportError("CORRUPT_CAMERA_FRAME", "JPEG frame missing valid SOF dimensions or SOS scan data.")
    return width, height


def _verify_jpeg_bytes(jpeg_bytes: bytes) -> tuple[int, int]:
    """Assert `jpeg_bytes` has valid SOI (`FF D8`) and EOI (`FF D9`) markers and valid dimensions."""
    if len(jpeg_bytes) < 32 or not jpeg_bytes.startswith(b"\xff\xd8") or not jpeg_bytes.endswith(b"\xff\xd9"):
        raise TransportError(
            "CORRUPT_CAMERA_FRAME",
            "Camera frame is truncated or invalid JPEG (missing SOI 0xFFD8 or EOI 0xFFD9).",
        )
    if Image is not None:
        try:
            with Image.open(io.BytesIO(jpeg_bytes)) as im:
                im.load()
                return im.size
        except Exception as exc:
            raise TransportError("CORRUPT_CAMERA_FRAME", f"Camera JPEG decode failed: {exc}") from exc
    return _parse_jpeg_dimensions_stdlib(jpeg_bytes)


def _recv_exact_deadline(sock: socket.socket, n: int, deadline: float) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            raise socket.timeout("Camera socket read timed out")
        sock.settimeout(min(rem, 2.0))
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("Camera TLS socket closed before frame completed")
        buf.extend(chunk)
    return bytes(buf)


def capture_tls_6000_jpeg_snapshot(
    *,
    host: str,
    port: int,
    access_code: str,
    output_path: Path,
    timeout_seconds: float = 5.0,
) -> dict[str, str | int]:
    """Capture a single JPEG snapshot from Bambu P1P/P1S/A1/A1 Mini raw TLS `:6000` binary stream."""
    ctx = _build_bambu_tls_context()
    deadline = time.monotonic() + timeout_seconds
    try:
        raw_sock = socket.create_connection((host.strip(), int(port)), timeout=timeout_seconds)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host.strip())
    except (socket.timeout, TimeoutError) as exc:
        raise TransportError("CAMERA_TIMEOUT", f"Timed out connecting to TLS :6000 camera on {host}:{port}.") from exc
    except (OSError, ssl.SSLError) as exc:
        raise TransportError("CAMERA_CONNECTION_ERROR", f"Unable to connect to TLS :6000 camera on {host}:{port}.") from exc

    try:
        # 80-byte little-endian Bambu authentication packet: <IIII32s32s
        auth_pkt = struct.pack(
            "<IIII32s32s",
            0x40,
            0x3000,
            0,
            0,
            b"bblp",
            access_code.strip().encode("ascii", errors="ignore")[:32],
        )
        tls_sock.sendall(auth_pkt)

        try:
            hdr = _recv_exact_deadline(tls_sock, 16, deadline)
        except EOFError as exc:
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                "Camera TLS :6000 closed connection after auth header (verify Bambu LAN Access Code).",
            ) from exc

        payload_size, _itrack, _flags, _reserved = struct.unpack("<IIII", hdr)
        if payload_size <= 0 or payload_size > 16 * 1024 * 1024:
            raise TransportError("CORRUPT_CAMERA_FRAME", f"Invalid :6000 camera payload size {payload_size}.")

        try:
            jpeg_bytes = _recv_exact_deadline(tls_sock, payload_size, deadline)
        except EOFError as exc:
            raise TransportError(
                "CORRUPT_CAMERA_FRAME",
                f"Truncated TLS :6000 camera JPEG stream (expected {payload_size} bytes before EOF).",
            ) from exc

        w, h = _verify_jpeg_bytes(jpeg_bytes)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(jpeg_bytes)
        return {
            "protocol": "tls_6000",
            "snapshot_path": str(output_path),
            "width": w,
            "height": h,
            "bytes": len(jpeg_bytes),
        }
    except socket.timeout as exc:
        raise TransportError("CAMERA_TIMEOUT", f"Timed out waiting for JPEG frame from {host}:{port}.") from exc
    finally:
        try:
            tls_sock.close()
        except Exception:
            pass


def _read_rtsp_response(sock: socket.socket, deadline: float) -> tuple[int, dict[str, str], bytes]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            raise socket.timeout("RTSPS header read timed out")
        sock.settimeout(min(rem, 2.0))
        chunk = sock.recv(1)
        if not chunk:
            raise EOFError("RTSPS socket closed while reading response headers")
        buf.extend(chunk)

    hdr_raw, rest = bytes(buf).split(b"\r\n\r\n", 1)
    lines = hdr_raw.decode("utf-8", errors="replace").split("\r\n")
    parts = lines[0].split()
    status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 500
    headers: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    c_len = int(headers.get("content-length", "0")) if headers.get("content-length", "0").isdigit() else 0
    body = bytearray(rest)
    if c_len > len(body):
        body.extend(_recv_exact_deadline(sock, c_len - len(body), deadline))
    return status_code, headers, bytes(body[:c_len])


def capture_rtsps_322_jpeg_snapshot(
    *,
    host: str,
    port: int,
    access_code: str,
    output_path: Path,
    timeout_seconds: float = 6.0,
) -> dict[str, str | int]:
    """Capture a single JPEG frame from Bambu P2S/X1C/X1E/H2S/H2D RTSPS (`:322`) camera stream."""
    ctx = _build_bambu_tls_context()
    deadline = time.monotonic() + timeout_seconds
    clean_host = host.strip()
    base_uri = f"rtsps://{clean_host}:{int(port)}/streaming/live/1"
    basic_b64 = base64.b64encode(f"bblp:{access_code.strip()}".encode("utf-8")).decode("ascii")
    auth_hdr = f"Authorization: Basic {basic_b64}\r\n"

    try:
        raw_sock = socket.create_connection((clean_host, int(port)), timeout=timeout_seconds)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=clean_host)
    except (socket.timeout, TimeoutError) as exc:
        raise TransportError("CAMERA_TIMEOUT", f"Timed out connecting to RTSPS :322 camera on {clean_host}:{port}.") from exc
    except (OSError, ssl.SSLError) as exc:
        raise TransportError(
            "CAMERA_LIVEVIEW_DISABLED_OR_UNREACHABLE",
            f"Unable to reach RTSPS camera on {clean_host}:{port}. On Bambu Lab P2S / H2D / H2S touchscreen, "
            "ensure Settings -> General -> LAN Mode Liveview is enabled.",
        ) from exc

    try:
        # 1. OPTIONS
        tls_sock.sendall(f"OPTIONS {base_uri} RTSP/1.0\r\nCSeq: 1\r\n{auth_hdr}\r\n".encode("ascii"))
        code1, _, _ = _read_rtsp_response(tls_sock, deadline)
        if code1 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code1} Unauthorized on rtsps://bblp:[REDACTED]@{clean_host}:{port}/streaming/live/1.",
            )

        # 2. DESCRIBE
        tls_sock.sendall(
            f"DESCRIBE {base_uri} RTSP/1.0\r\nCSeq: 2\r\nAccept: application/sdp\r\n{auth_hdr}\r\n".encode("ascii")
        )
        code2, _, sdp_body = _read_rtsp_response(tls_sock, deadline)
        if code2 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code2} Unauthorized on rtsps://bblp:[REDACTED]@{clean_host}:{port}/streaming/live/1.",
            )
        if code2 >= 400:
            raise TransportError(
                "CAMERA_LIVEVIEW_DISABLED_OR_UNREACHABLE",
                f"RTSPS DESCRIBE returned {code2}; verify Settings -> General -> LAN Mode Liveview is ON.",
            )

        sdp_text = sdp_body.decode("utf-8", errors="replace")
        control_uri = base_uri
        for ln in sdp_text.splitlines():
            if ln.startswith("a=control:"):
                ctrl = ln.split(":", 1)[1].strip()
                if ctrl and ctrl != "*":
                    control_uri = ctrl if ctrl.startswith("rtsp") else f"{base_uri.rstrip('/')}/{ctrl.lstrip('/')}"
                    break

        # 3. SETUP (TCP interleaved RTP channel 0-1)
        tls_sock.sendall(
            (
                f"SETUP {control_uri} RTSP/1.0\r\n"
                "CSeq: 3\r\n"
                "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
                f"{auth_hdr}\r\n"
            ).encode("ascii")
        )
        code3, setup_hdrs, _ = _read_rtsp_response(tls_sock, deadline)
        if code3 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code3} Unauthorized during SETUP on rtsps://bblp:[REDACTED]@{clean_host}:{port}.",
            )
        session_id = setup_hdrs.get("session", "1").split(";", 1)[0].strip() or "1"

        # 4. PLAY
        tls_sock.sendall(
            f"PLAY {base_uri} RTSP/1.0\r\nCSeq: 4\r\nSession: {session_id}\r\nRange: npt=0.000-\r\n{auth_hdr}\r\n".encode("ascii")
        )
        code4, _, _ = _read_rtsp_response(tls_sock, deadline)
        if code4 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code4} Unauthorized during PLAY on rtsps://bblp:[REDACTED]@{clean_host}:{port}.",
            )

        # Read interleaved `$` RTP packets until a complete RFC 2435 JPEG frame (Marker=1) is assembled
        jpeg_scan_chunks = bytearray()
        qtables: bytes | None = None
        jtype = 0
        jq = 80
        width_px = 640
        height_px = 480

        while time.monotonic() < deadline:
            lead = _recv_exact_deadline(tls_sock, 1, deadline)
            if lead != b"$":
                continue
            ch_len = _recv_exact_deadline(tls_sock, 3, deadline)
            channel = ch_len[0]
            pkt_len = struct.unpack(">H", ch_len[1:3])[0]
            rtp_pkt = _recv_exact_deadline(tls_sock, pkt_len, deadline)
            if channel != 0 or len(rtp_pkt) < 20:
                continue

            v_p_x_cc = rtp_pkt[0]
            cc = v_p_x_cc & 0x0F
            has_ext = (v_p_x_cc & 0x10) != 0
            marker = (rtp_pkt[1] & 0x80) != 0
            pt = rtp_pkt[1] & 0x7F
            offset = 12 + 4 * cc
            if has_ext and len(rtp_pkt) >= offset + 4:
                ext_words = struct.unpack(">H", rtp_pkt[offset + 2 : offset + 4])[0]
                offset += 4 + 4 * ext_words

            if pt == 26 and len(rtp_pkt) >= offset + 8:
                j_hdr = rtp_pkt[offset : offset + 8]
                frag_off = (j_hdr[1] << 16) | (j_hdr[2] << 8) | j_hdr[3]
                jtype = j_hdr[4]
                jq = j_hdr[5]
                if j_hdr[6] > 0:
                    width_px = j_hdr[6] * 8
                if j_hdr[7] > 0:
                    height_px = j_hdr[7] * 8
                offset += 8
                if (64 <= jtype <= 127) and len(rtp_pkt) >= offset + 4:
                    offset += 4  # Restart Marker header
                if frag_off == 0:
                    jpeg_scan_chunks.clear()
                    if jq >= 128 and len(rtp_pkt) >= offset + 4:
                        _mbz, _prec, q_len = struct.unpack(">BBH", rtp_pkt[offset : offset + 4])
                        offset += 4
                        if len(rtp_pkt) >= offset + q_len:
                            qtables = rtp_pkt[offset : offset + q_len]
                            offset += q_len
                jpeg_scan_chunks.extend(rtp_pkt[offset:])
                if marker and len(jpeg_scan_chunks) > 0:
                    full_jpeg = _reconstruct_rfc2435_jpeg(
                        jtype=jtype,
                        q=jq,
                        width_px=width_px,
                        height_px=height_px,
                        qtables=qtables,
                        scan_data=bytes(jpeg_scan_chunks),
                    )
                    w, h = _verify_jpeg_bytes(full_jpeg)
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(full_jpeg)
                    return {
                        "protocol": "rtsps_322",
                        "snapshot_path": str(output_path),
                        "width": w,
                        "height": h,
                        "bytes": len(full_jpeg),
                    }
            else:
                # Non-PT26 stream (e.g. H.264 PT=96): close raw socket and decode 1 frame via PyAV
                break
    except TransportError:
        raise
    except (socket.timeout, TimeoutError) as exc:
        raise TransportError("CAMERA_TIMEOUT", f"Timed out reading RTSPS camera frame from {clean_host}:{port}.") from exc
    except EOFError as exc:
        raise TransportError("CORRUPT_CAMERA_FRAME", f"RTSPS camera stream closed before delivering a complete frame.") from exc
    finally:
        try:
            tls_sock.sendall(f"TEARDOWN {base_uri} RTSP/1.0\r\nCSeq: 5\r\n\r\n".encode("ascii"))
        except Exception:
            pass
        try:
            tls_sock.close()
        except Exception:
            pass

    # Fallback for H.264 RTSPS stream via PyAV if installed
    try:
        import av

        enc_pw = urllib.parse.quote(access_code.strip(), safe="")
        av_url = f"rtsps://bblp:{enc_pw}@{clean_host}:{int(port)}/streaming/live/1"
        with av.open(av_url, options={"rtsp_transport": "tcp", "stimeout": "5000000"}, timeout=timeout_seconds) as container:
            for frame in container.decode(video=0):
                pil_img = frame.to_image().convert("RGB")
                buf = io.BytesIO()
                pil_img.save(buf, format="JPEG", quality=90)
                jpeg_bytes = buf.getvalue()
                w, h = _verify_jpeg_bytes(jpeg_bytes)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(jpeg_bytes)
                return {
                    "protocol": "rtsps_322",
                    "snapshot_path": str(output_path),
                    "width": w,
                    "height": h,
                    "bytes": len(jpeg_bytes),
                }
    except Exception as exc:
        raise TransportError("CAMERA_DECODE_FAILED", "Unable to decode video frame from RTSPS :322 stream.") from exc

    raise TransportError("CAMERA_DECODE_FAILED", "No video frames received from RTSPS :322 stream.")


def capture_printer_camera_snapshot(
    *,
    protocol: CameraProtocol,
    host: str,
    port: int,
    access_code: str,
    output_path: Path,
    timeout_seconds: float = 6.0,
) -> dict[str, str | int]:
    """Dispatch camera snapshot capture according to model's `camera_protocol` (`rtsps_322` vs `tls_6000`)."""
    if not host or not host.strip():
        raise TransportError("MISSING_PRINTER_IP", "Printer IP/hostname is required for camera snapshot.")
    if not access_code or not access_code.strip():
        raise TransportError(
            "MISSING_LAN_ACCESS_CODE",
            "Bambu LAN Access Code is not configured (set BAMBU_LAN_ACCESS_CODE or store in secret vault).",
        )
    if protocol == "tls_6000":
        return capture_tls_6000_jpeg_snapshot(
            host=host,
            port=port,
            access_code=access_code,
            output_path=output_path,
            timeout_seconds=timeout_seconds,
        )
    return capture_rtsps_322_jpeg_snapshot(
        host=host,
        port=port,
        access_code=access_code,
        output_path=output_path,
        timeout_seconds=timeout_seconds,
    )
