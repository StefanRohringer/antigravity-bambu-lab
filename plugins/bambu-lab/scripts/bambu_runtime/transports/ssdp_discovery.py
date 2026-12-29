"""Bambu Lab LAN SSDP UDP auto-discovery (`urn:bambulab-com:device:3dprinter:1`)."""

from __future__ import annotations

import math
import re
import socket
import time
import urllib.parse

from ..models import DiscoveredPrinter, mask_serial
from ..slicer_pipeline.fleet_registry import FLEET_MODEL_SPECS, resolve_printer_model_spec
from .errors import TransportError

BAMBU_SSDP_ST = "urn:bambulab-com:device:3dprinter:1"
SSDP_MULTICAST_ADDR = "239.255.255.250"
_IPV4_EXTRACT_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})")


def _parse_ssdp_packet(raw_bytes: bytes, sender_ip: str) -> DiscoveredPrinter | None:
    """Parse a single UDP SSDP response/NOTIFY datagram, ignoring non-Bambu UPnP or garbage packets."""
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None

    lines = [ln.strip("\r") for ln in text.split("\n") if ln.strip("\r")]
    if not lines:
        return None
    first = lines[0].upper()
    if not (first.startswith("HTTP/1.") or first.startswith("NOTIFY ")):
        return None

    headers: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        headers[k.strip().lower()] = v.strip()

    # Must carry Bambu Lab SSDP markers (reject Roku/Sonos/generic UPnP devices)
    has_bambu_marker = (
        any("bambulab" in k for k in headers)
        or "bambulab" in headers.get("st", "").lower()
        or "bambulab" in headers.get("nt", "").lower()
        or "bambulab" in headers.get("server", "").lower()
    )
    if not has_bambu_marker:
        return None

    loc = headers.get("location", "").strip()
    ip = sender_ip
    if loc:
        if "://" in loc:
            parsed = urllib.parse.urlparse(loc)
            if parsed.hostname:
                ip = parsed.hostname
        else:
            m_ip = _IPV4_EXTRACT_RE.search(loc)
            if m_ip:
                ip = m_ip.group(1)
            else:
                ip = loc.split(":", 1)[0].strip()

    raw_usn = headers.get("usn", "").strip()
    if "::" in raw_usn:
        raw_usn = raw_usn.split("::", 1)[0].strip()
    if raw_usn.lower().startswith("uuid:"):
        raw_usn = raw_usn[5:].strip()

    dev_name = headers.get("devname.bambulab.com", "").strip()
    dev_model_raw = headers.get("devmodel.bambulab.com", "").strip()
    dev_ver = headers.get("devversion.bambulab.com", "").strip()
    dev_conn = headers.get("devconnect.bambulab.com", "lan").strip().lower() or "lan"

    model_id = dev_model_raw.upper()
    canonical_model = ""
    if model_id in FLEET_MODEL_SPECS:
        canonical_model = FLEET_MODEL_SPECS[model_id].canonical_name
    elif dev_model_raw:
        try:
            spec = resolve_printer_model_spec(dev_model_raw)
            model_id = spec.model_id
            canonical_model = spec.canonical_name
        except ValueError:
            canonical_model = dev_model_raw

    return DiscoveredPrinter(
        ip=ip,
        serial_masked=mask_serial(raw_usn),
        name=dev_name or canonical_model or "Bambu Lab Printer",
        model_id=model_id,
        printer_model=canonical_model or "Bambu Lab P2S",
        connect_mode=dev_conn,
        firmware_version=dev_ver,
    )


def discover_bambu_printers(
    timeout_seconds: float = 2.0,
    ssdp_port: int | None = None,
) -> list[DiscoveredPrinter]:
    """Send SSDP `M-SEARCH` probes and collect Bambu Lab printers on local subnet & loopback."""
    import os

    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise TransportError("INVALID_TIMEOUT", "`timeout_seconds` must be a positive number.")
    timeout_f = float(timeout_seconds)
    if not math.isfinite(timeout_f) or timeout_f <= 0.0 or timeout_f > 30.0:
        raise TransportError("INVALID_TIMEOUT", f"`timeout_seconds` must be in (0, 30] seconds (got {timeout_seconds!r}).")

    if ssdp_port is None:
        env_p = os.environ.get("BAMBU_SSDP_PORT", "").strip()
        if env_p.isascii() and env_p.isdigit():
            ssdp_port = int(env_p)
        else:
            ssdp_port = 2021

    if isinstance(ssdp_port, bool) or not isinstance(ssdp_port, int) or ssdp_port < 1 or ssdp_port > 65535:
        raise TransportError("INVALID_PORT", f"`ssdp_port` must be an integer in 1..65535 (got {ssdp_port!r}).")

    msearch_payload = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_MULTICAST_ADDR}:{ssdp_port}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {BAMBU_SSDP_ST}\r\n\r\n"
    ).encode("ascii")

    discovered: dict[tuple[str, str], DiscoveredPrinter] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with_broadcast = getattr(socket, "SO_BROADCAST", None)
        if with_broadcast is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, with_broadcast, 1)
            except OSError:
                pass
        sock.bind(("0.0.0.0", 0))

        # Probe both loopback (for local relay / MockBambuP2SHarness) and L2 multicast
        for target in (("127.0.0.1", ssdp_port), (SSDP_MULTICAST_ADDR, ssdp_port)):
            try:
                sock.sendto(msearch_payload, target)
            except OSError:
                pass

        deadline = time.monotonic() + timeout_f
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            sock.settimeout(min(rem, 0.25))
            try:
                pkt, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            entry = _parse_ssdp_packet(pkt, addr[0])
            if entry is not None:
                key = (entry.ip, entry.serial_masked)
                discovered[key] = entry
    finally:
        sock.close()

    return list(discovered.values())
