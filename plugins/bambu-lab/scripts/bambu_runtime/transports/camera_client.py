"""Dual-protocol Bambu Lab camera snapshot client: RTSPS (`:322`) and Raw TLS Binary JPEG (`:6000`)."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import time
import urllib.parse
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover - bare stdlib fallback
    Image = None  # type: ignore[assignment]

from ..env_bootstrap import discover_binaries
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


_DIGEST_KV_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')
_SDP_SPROP_RE = re.compile(r"sprop-parameter-sets=([A-Za-z0-9+/=,-]+)", re.IGNORECASE)


def _parse_www_authenticate_digest(hdr_value: str) -> dict[str, str] | None:
    """Parse an RFC 2617 `WWW-Authenticate: Digest ...` RTSP/HTTP challenge header."""
    if not hdr_value:
        return None
    idx = hdr_value.lower().find("digest ")
    if idx < 0:
        return None
    params_str = hdr_value[idx + 7 :]
    parsed: dict[str, str] = {}
    for m in _DIGEST_KV_RE.finditer(params_str):
        k = m.group(1).strip().lower()
        v = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        parsed[k] = v.strip()
    if not parsed.get("realm") or not parsed.get("nonce"):
        return None
    return parsed


def _build_rtsp_digest_authorization(
    *,
    method: str,
    uri: str,
    username: str,
    password: str,
    challenge: dict[str, str],
    nc: int = 1,
) -> str:
    """Construct an RFC 2617 / RFC 2069 `Authorization: Digest ...` header for Bambu/Live555 RTSPS (`:322`)."""
    realm = challenge.get("realm", "")
    nonce = challenge.get("nonce", "")
    opaque = challenge.get("opaque")
    algo_raw = (challenge.get("algorithm") or "MD5").strip()
    algo_up = algo_raw.upper()

    def _h(text: str) -> str:
        if algo_up.startswith("SHA-256") or algo_up.startswith("SHA256"):
            return hashlib.sha256(text.encode("utf-8")).hexdigest()
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    cnonce = secrets.token_hex(8)
    ha1 = _h(f"{username}:{realm}:{password}")
    if algo_up.endswith("-SESS"):
        ha1 = _h(f"{ha1}:{nonce}:{cnonce}")
    ha2 = _h(f"{method}:{uri}")

    qop_tokens = [q.strip().lower() for q in (challenge.get("qop") or "").split(",") if q.strip()]
    use_auth_qop = "auth" in qop_tokens
    nc_hex = f"{max(1, int(nc)):08x}"

    if use_auth_qop:
        resp_digest = _h(f"{ha1}:{nonce}:{nc_hex}:{cnonce}:auth:{ha2}")
    else:
        resp_digest = _h(f"{ha1}:{nonce}:{ha2}")

    fields = [
        f'username="{username}"',
        f'realm="{realm}"',
        f'nonce="{nonce}"',
        f'uri="{uri}"',
        f'response="{resp_digest}"',
    ]
    if challenge.get("algorithm"):
        fields.append(f"algorithm={algo_raw}")
    if opaque is not None:
        fields.append(f'opaque="{opaque}"')
    if use_auth_qop:
        fields.append("qop=auth")
        fields.append(f"nc={nc_hex}")
        fields.append(f'cnonce="{cnonce}"')
    return "Authorization: Digest " + ", ".join(fields) + "\r\n"


def _decode_h264_annexb_to_jpeg(annexb_bytes: bytes) -> bytes | None:
    """Decode an in-memory H.264 Annex-B keyframe buffer into verified JPEG bytes via stdin ffmpeg or PyAV."""
    if not annexb_bytes or len(annexb_bytes) < 16:
        return None

    # 1. Zero-network stdin pipe to local ffmpeg (zero TLS cert issues, zero credentials in argv)
    ffmpeg_bin = discover_binaries().get("ffmpeg") or shutil.which("ffmpeg")
    if ffmpeg_bin:
        try:
            proc = subprocess.run(
                [
                    str(ffmpeg_bin),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "h264",
                    "-i",
                    "pipe:0",
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "-q:v",
                    "2",
                    "pipe:1",
                ],
                input=annexb_bytes,
                capture_output=True,
                timeout=4.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.startswith(b"\xff\xd8"):
                _verify_jpeg_bytes(proc.stdout)
                return proc.stdout
        except Exception:
            pass

    # 2. Optional in-memory PyAV H.264 codec fallback if installed
    try:
        import av

        codec = av.CodecContext.create("h264", "r")
        packets = list(codec.parse(annexb_bytes))
        packets.extend(codec.parse(b""))
        for pkt in packets:
            for frame in codec.decode(pkt):
                pil_img = frame.to_image().convert("RGB")
                buf = io.BytesIO()
                pil_img.save(buf, format="JPEG", quality=90)
                jpg = buf.getvalue()
                _verify_jpeg_bytes(jpg)
                return jpg
        for frame in codec.decode(None):
            pil_img = frame.to_image().convert("RGB")
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=90)
            jpg = buf.getvalue()
            _verify_jpeg_bytes(jpg)
            return jpg
    except Exception:
        pass

    return None


def capture_rtsps_322_jpeg_snapshot(
    *,
    host: str,
    port: int,
    access_code: str,
    output_path: Path,
    timeout_seconds: float = 7.5,
) -> dict[str, str | int]:
    """Capture a single JPEG frame from Bambu P2S/X1C/X1E/H2S/H2D RTSPS (`:322`) camera stream (Basic + Digest, MJPEG + H.264)."""
    ctx = _build_bambu_tls_context()
    deadline = time.monotonic() + timeout_seconds
    clean_host = host.strip()
    clean_pw = access_code.strip()
    base_uri = f"rtsps://{clean_host}:{int(port)}/streaming/live/1"
    basic_b64 = base64.b64encode(f"bblp:{clean_pw}".encode("utf-8")).decode("ascii")
    basic_auth_hdr = f"Authorization: Basic {basic_b64}\r\n"

    def _open_tls_sock() -> ssl.SSLSocket:
        rem = max(0.5, deadline - time.monotonic())
        try:
            raw_sock = socket.create_connection((clean_host, int(port)), timeout=min(timeout_seconds, rem))
            return ctx.wrap_socket(raw_sock, server_hostname=clean_host)
        except (socket.timeout, TimeoutError) as exc:
            raise TransportError("CAMERA_TIMEOUT", f"Timed out connecting to RTSPS :322 camera on {clean_host}:{port}.") from exc
        except (OSError, ssl.SSLError) as exc:
            raise TransportError(
                "CAMERA_LIVEVIEW_DISABLED_OR_UNREACHABLE",
                f"Unable to reach RTSPS camera on {clean_host}:{port}. On Bambu Lab P2S / H2D / H2S / X1 touchscreen, "
                "ensure Settings -> LAN Only -> LAN Only Liveview (LAN Mode Liveview) is enabled.",
            ) from exc

    tls_sock = _open_tls_sock()
    cseq = 0
    digest_challenge: dict[str, str] | None = None
    digest_nc = 0

    def _send_rtsp(method: str, uri: str, extra_headers: str = "") -> tuple[int, dict[str, str], bytes]:
        nonlocal tls_sock, cseq, digest_challenge, digest_nc
        for attempt in range(2):
            cseq += 1
            if digest_challenge is not None:
                digest_nc += 1
                cur_auth = _build_rtsp_digest_authorization(
                    method=method,
                    uri=uri,
                    username="bblp",
                    password=clean_pw,
                    challenge=digest_challenge,
                    nc=digest_nc,
                )
            else:
                cur_auth = basic_auth_hdr

            req_str = f"{method} {uri} RTSP/1.0\r\nCSeq: {cseq}\r\n{extra_headers}{cur_auth}\r\n"
            try:
                tls_sock.sendall(req_str.encode("ascii"))
                code, hdrs, body = _read_rtsp_response(tls_sock, deadline)
            except (EOFError, OSError):
                if attempt == 0 and digest_challenge is not None:
                    try:
                        tls_sock.close()
                    except Exception:
                        pass
                    tls_sock = _open_tls_sock()
                    continue
                raise

            if code == 401 and attempt == 0:
                www_auth = hdrs.get("www-authenticate", "")
                parsed_chal = _parse_www_authenticate_digest(www_auth)
                if parsed_chal is not None:
                    digest_challenge = parsed_chal
                    continue
            return code, hdrs, body
        return code, hdrs, body

    liveview_hint = (
        "Verify the 8-character LAN Access Code and enable 'Settings -> LAN Only -> LAN Only Liveview: ON' "
        "(LAN Mode Liveview) on the Bambu Lab P2S / H2 / X1 touchscreen."
    )

    h264_annexb = bytearray()
    has_sps = False
    has_pps = False
    has_idr = False

    try:
        # 1. OPTIONS (negotiates Basic or RFC 2617 Digest Auth automatically)
        code1, _, _ = _send_rtsp("OPTIONS", base_uri)
        if code1 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code1} Unauthorized on rtsps://bblp:[REDACTED]@{clean_host}:{port}/streaming/live/1. {liveview_hint}",
            )

        # 2. DESCRIBE
        code2, _, sdp_body = _send_rtsp("DESCRIBE", base_uri, "Accept: application/sdp\r\n")
        if code2 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code2} Unauthorized on rtsps://bblp:[REDACTED]@{clean_host}:{port}/streaming/live/1. {liveview_hint}",
            )
        if code2 >= 400:
            raise TransportError(
                "CAMERA_LIVEVIEW_DISABLED_OR_UNREACHABLE",
                f"RTSPS DESCRIBE returned {code2}; enable Settings -> LAN Only -> LAN Only Liveview (LAN Mode Liveview) on touchscreen.",
            )

        sdp_text = sdp_body.decode("utf-8", errors="replace")
        control_uri = base_uri
        in_video_media = True
        for ln in sdp_text.splitlines():
            s_ln = ln.strip()
            if s_ln.startswith("m="):
                in_video_media = s_ln.startswith("m=video")
            if in_video_media and s_ln.startswith("a=control:"):
                ctrl = s_ln.split(":", 1)[1].strip()
                if ctrl and ctrl != "*":
                    if ctrl.startswith("rtsps://"):
                        control_uri = ctrl
                    elif ctrl.startswith("rtsp://"):
                        # Prevent Bambu RTSPS :322 301 redirect loop when SDP advertises rtsp://
                        control_uri = "rtsps://" + ctrl[len("rtsp://") :]
                    else:
                        control_uri = f"{base_uri.rstrip('/')}/{ctrl.lstrip('/')}"
            if in_video_media and "sprop-parameter-sets=" in s_ln:
                m_sp = _SDP_SPROP_RE.search(s_ln)
                if m_sp:
                    for b64_part in m_sp.group(1).split(","):
                        tok = b64_part.strip()
                        if not tok:
                            continue
                        try:
                            nal_raw = base64.b64decode(tok)
                        except Exception:
                            continue
                        if nal_raw:
                            h264_annexb.extend(b"\x00\x00\x00\x01")
                            h264_annexb.extend(nal_raw)
                            nt = nal_raw[0] & 0x1F
                            if nt == 7:
                                has_sps = True
                            elif nt == 8:
                                has_pps = True

        # 3. SETUP (TCP interleaved RTP channel 0-1)
        code3, setup_hdrs, _ = _send_rtsp(
            "SETUP",
            control_uri,
            "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n",
        )
        if code3 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code3} Unauthorized during SETUP on rtsps://bblp:[REDACTED]@{clean_host}:{port}. {liveview_hint}",
            )
        session_id = setup_hdrs.get("session", "1").split(";", 1)[0].strip() or "1"

        # 4. PLAY
        code4, _, _ = _send_rtsp(
            "PLAY",
            base_uri,
            f"Session: {session_id}\r\nRange: npt=0.000-\r\n",
        )
        if code4 in (401, 403):
            raise TransportError(
                "CAMERA_AUTH_FAILED",
                f"RTSPS {code4} Unauthorized during PLAY on rtsps://bblp:[REDACTED]@{clean_host}:{port}. {liveview_hint}",
            )

        # Read interleaved `$` RTP packets: supports both RFC 2435 JPEG (PT=26) and RFC 6184 H.264 (PT=96, P2S 1080p)
        jpeg_scan_chunks = bytearray()
        qtables: bytes | None = None
        jtype = 0
        jq = 80
        width_px = 640
        height_px = 480
        fu_buf = bytearray()
        fu_active = False
        h264_packets_seen = 0

        while time.monotonic() < deadline:
            lead = _recv_exact_deadline(tls_sock, 1, deadline)
            if lead != b"$":
                continue
            ch_len = _recv_exact_deadline(tls_sock, 3, deadline)
            channel = ch_len[0]
            pkt_len = struct.unpack(">H", ch_len[1:3])[0]
            rtp_pkt = _recv_exact_deadline(tls_sock, pkt_len, deadline)
            if channel != 0 or len(rtp_pkt) < 13:
                continue

            v_p_x_cc = rtp_pkt[0]
            has_pad = (v_p_x_cc & 0x20) != 0
            cc = v_p_x_cc & 0x0F
            has_ext = (v_p_x_cc & 0x10) != 0
            marker = (rtp_pkt[1] & 0x80) != 0
            pt = rtp_pkt[1] & 0x7F
            offset = 12 + 4 * cc
            if has_ext and len(rtp_pkt) >= offset + 4:
                ext_words = struct.unpack(">H", rtp_pkt[offset + 2 : offset + 4])[0]
                offset += 4 + 4 * ext_words
            end_idx = len(rtp_pkt)
            if has_pad and end_idx > offset:
                pad_len = rtp_pkt[-1]
                if 0 < pad_len <= (end_idx - offset):
                    end_idx -= pad_len

            if pt == 26 and end_idx >= offset + 8:
                j_hdr = rtp_pkt[offset : offset + 8]
                frag_off = (j_hdr[1] << 16) | (j_hdr[2] << 8) | j_hdr[3]
                jtype = j_hdr[4]
                jq = j_hdr[5]
                if j_hdr[6] > 0:
                    width_px = j_hdr[6] * 8
                if j_hdr[7] > 0:
                    height_px = j_hdr[7] * 8
                offset += 8
                if (64 <= jtype <= 127) and end_idx >= offset + 4:
                    offset += 4  # Restart Marker header
                if frag_off == 0:
                    jpeg_scan_chunks.clear()
                    if jq >= 128 and end_idx >= offset + 4:
                        _mbz, _prec, q_len = struct.unpack(">BBH", rtp_pkt[offset : offset + 4])
                        offset += 4
                        if end_idx >= offset + q_len:
                            qtables = rtp_pkt[offset : offset + q_len]
                            offset += q_len
                jpeg_scan_chunks.extend(rtp_pkt[offset:end_idx])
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
            elif end_idx > offset:
                # RFC 6184 H.264 depacketization (real Bambu Lab P2S / X1C / H2D 1080p stream)
                rtp_payload = rtp_pkt[offset:end_idx]
                h264_packets_seen += 1
                nal_hdr = rtp_payload[0]
                nal_type = nal_hdr & 0x1F
                frame_ready = False

                if 1 <= nal_type <= 23:
                    h264_annexb.extend(b"\x00\x00\x00\x01")
                    h264_annexb.extend(rtp_payload)
                    if nal_type == 7:
                        has_sps = True
                    elif nal_type == 8:
                        has_pps = True
                    elif nal_type == 5:
                        has_idr = True
                        if marker:
                            frame_ready = True
                elif nal_type == 24:  # STAP-A
                    pos = 1
                    while pos + 2 <= len(rtp_payload):
                        nlen = struct.unpack(">H", rtp_payload[pos : pos + 2])[0]
                        pos += 2
                        if nlen <= 0 or pos + nlen > len(rtp_payload):
                            break
                        sub_nal = rtp_payload[pos : pos + nlen]
                        pos += nlen
                        st = sub_nal[0] & 0x1F
                        h264_annexb.extend(b"\x00\x00\x00\x01")
                        h264_annexb.extend(sub_nal)
                        if st == 7:
                            has_sps = True
                        elif st == 8:
                            has_pps = True
                        elif st == 5:
                            has_idr = True
                            if marker:
                                frame_ready = True
                elif nal_type == 28 and len(rtp_payload) >= 2:  # FU-A
                    fu_ind = rtp_payload[0]
                    fu_hdr = rtp_payload[1]
                    start_b = (fu_hdr & 0x80) != 0
                    end_b = (fu_hdr & 0x40) != 0
                    orig_t = fu_hdr & 0x1F
                    if start_b:
                        fu_buf.clear()
                        fu_buf.extend(b"\x00\x00\x00\x01")
                        fu_buf.append((fu_ind & 0xE0) | orig_t)
                        fu_buf.extend(rtp_payload[2:])
                        fu_active = True
                    elif fu_active:
                        fu_buf.extend(rtp_payload[2:])
                    if fu_active and end_b:
                        h264_annexb.extend(fu_buf)
                        fu_buf.clear()
                        fu_active = False
                        if orig_t == 7:
                            has_sps = True
                        elif orig_t == 8:
                            has_pps = True
                        elif orig_t == 5:
                            has_idr = True
                            if marker or end_b:
                                frame_ready = True

                if (frame_ready and has_sps and has_pps and has_idr) or (has_idr and marker and len(h264_annexb) > 256):
                    decoded_jpg = _decode_h264_annexb_to_jpeg(bytes(h264_annexb))
                    if decoded_jpg is not None:
                        w, h = _verify_jpeg_bytes(decoded_jpg)
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        output_path.write_bytes(decoded_jpg)
                        return {
                            "protocol": "rtsps_322",
                            "snapshot_path": str(output_path),
                            "width": w,
                            "height": h,
                            "bytes": len(decoded_jpg),
                        }
                if len(h264_annexb) > 8 * 1024 * 1024 or h264_packets_seen > 2400:
                    break
    except TransportError:
        raise
    except (socket.timeout, TimeoutError) as exc:
        if h264_annexb:
            decoded_jpg = _decode_h264_annexb_to_jpeg(bytes(h264_annexb))
            if decoded_jpg is not None:
                w, h = _verify_jpeg_bytes(decoded_jpg)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(decoded_jpg)
                return {
                    "protocol": "rtsps_322",
                    "snapshot_path": str(output_path),
                    "width": w,
                    "height": h,
                    "bytes": len(decoded_jpg),
                }
        raise TransportError("CAMERA_TIMEOUT", f"Timed out reading RTSPS camera frame from {clean_host}:{port}.") from exc
    except EOFError as exc:
        if h264_annexb:
            decoded_jpg = _decode_h264_annexb_to_jpeg(bytes(h264_annexb))
            if decoded_jpg is not None:
                w, h = _verify_jpeg_bytes(decoded_jpg)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(decoded_jpg)
                return {
                    "protocol": "rtsps_322",
                    "snapshot_path": str(output_path),
                    "width": w,
                    "height": h,
                    "bytes": len(decoded_jpg),
                }
        raise TransportError("CORRUPT_CAMERA_FRAME", "RTSPS camera stream closed before delivering a complete frame.") from exc
    finally:
        try:
            cseq += 1
            tls_sock.sendall(f"TEARDOWN {base_uri} RTSP/1.0\r\nCSeq: {cseq}\r\n\r\n".encode("ascii"))
        except Exception:
            pass
        try:
            tls_sock.close()
        except Exception:
            pass

    if h264_annexb:
        decoded_jpg = _decode_h264_annexb_to_jpeg(bytes(h264_annexb))
        if decoded_jpg is not None:
            w, h = _verify_jpeg_bytes(decoded_jpg)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(decoded_jpg)
            return {
                "protocol": "rtsps_322",
                "snapshot_path": str(output_path),
                "width": w,
                "height": h,
                "bytes": len(decoded_jpg),
            }

    # Final fallback for H.264 RTSPS stream via PyAV container open if installed
    try:
        import av

        enc_pw = urllib.parse.quote(clean_pw, safe="")
        av_url = f"rtsps://bblp:{enc_pw}@{clean_host}:{int(port)}/streaming/live/1"
        with av.open(
            av_url,
            options={"rtsp_transport": "tcp", "stimeout": "5000000", "tls_verify": "0"},
            timeout=timeout_seconds,
        ) as container:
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
        raise TransportError(
            "CAMERA_DECODE_FAILED",
            "Unable to decode H.264 video frame from RTSPS :322 stream (ensure `ffmpeg` is installed on PATH).",
        ) from exc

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
