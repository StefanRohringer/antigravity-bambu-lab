"""Bambu Lab LAN discovery: dual-port SSDP (`:2021`/`:1990`), passive `NOTIFY`, and TLS `:8883` cert fallback."""

from __future__ import annotations

import concurrent.futures
import ipaddress
import math
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import time
import urllib.parse
from pathlib import Path

from ..models import DiscoveredPrinter, mask_serial
from ..slicer_pipeline.fleet_registry import FLEET_MODEL_SPECS, resolve_printer_model_spec
from .errors import TransportError
from .ftps_client import _build_bambu_tls_context

BAMBU_SSDP_ST = "urn:bambulab-com:device:3dprinter:1"
SSDP_MULTICAST_ADDR = "239.255.255.250"
BAMBU_SSDP_PORTS: tuple[int, ...] = (1990, 2021)
_IPV4_EXTRACT_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})")
_BAMBU_SERIAL_RE = re.compile(r"^[0-9A-Z]{13,20}$")
_VIRTUAL_IFACE_PREFIXES: tuple[str, ...] = (
    "docker",
    "br-",
    "virbr",
    "veth",
    "tailscale",
    "tun",
    "tap",
    "wg",
    "zt",
    "lo",
)
_PHYSICAL_IFACE_PREFIXES: tuple[str, ...] = ("wl", "en", "eth")

SERIAL_PREFIX_TO_MODEL_ID: dict[str, str] = {
    "22E": "N7",       # Bambu Lab P2S
    "00M": "BL-P001",  # Bambu Lab X1 Carbon
    "00W": "BL-P002",  # Bambu Lab X1
    "03W": "C13",      # Bambu Lab X1E
    "01P": "C12",      # Bambu Lab P1S
    "01S": "C11",      # Bambu Lab P1P
    "039": "N2S",      # Bambu Lab A1
    "030": "N1",       # Bambu Lab A1 Mini
    "093": "O1S",      # Bambu Lab H2S
    "094": "O1D",      # Bambu Lab H2D
}

_OID_COMMON_NAME = bytes((0x55, 0x04, 0x03))
_OID_ORGANIZATION = bytes((0x55, 0x04, 0x0A))


def infer_model_from_serial(serial: str) -> tuple[str, str]:
    """Map a Bambu Lab 3-character serial prefix to `(model_id, canonical_name)`."""
    if not isinstance(serial, str):
        return "", ""
    s = serial.strip().upper()
    if len(s) < 3:
        return "", ""
    model_id = SERIAL_PREFIX_TO_MODEL_ID.get(s[:3], "")
    if not model_id or model_id not in FLEET_MODEL_SPECS:
        return "", ""
    return model_id, FLEET_MODEL_SPECS[model_id].canonical_name


def _der_read_tlv(buf: bytes, pos: int) -> tuple[int, int, int, int] | None:
    """Read one ASN.1 DER TLV header returning `(tag, val_start, val_end, next_pos)`."""
    n = len(buf)
    if pos + 2 > n:
        return None
    tag = buf[pos]
    length_byte = buf[pos + 1]
    idx = pos + 2
    if length_byte < 0x80:
        length = length_byte
    else:
        num_octets = length_byte & 0x7F
        if num_octets == 0 or num_octets > 4 or idx + num_octets > n:
            return None
        length = int.from_bytes(buf[idx : idx + num_octets], "big")
        idx += num_octets
    end = idx + length
    if end > n:
        return None
    return tag, idx, end, end


def _der_decode_string(tag: int, raw: bytes) -> str:
    if tag == 0x1E:  # BMPString
        return raw.decode("utf-16-be", errors="ignore").strip()
    return raw.decode("utf-8", errors="replace").strip()


def _der_extract_name_attrs(name_bytes: bytes) -> tuple[list[str], list[str]]:
    """Extract `(common_names, org_names)` from an ASN.1 DER `Name` sequence."""
    cns: list[str] = []
    orgs: list[str] = []
    pos = 0
    while pos < len(name_bytes):
        rdn = _der_read_tlv(name_bytes, pos)
        if rdn is None:
            break
        r_tag, r_start, r_end, pos = rdn
        if r_tag != 0x31:  # SET (RelativeDistinguishedName)
            continue
        r_pos = r_start
        while r_pos < r_end:
            atv = _der_read_tlv(name_bytes, r_pos)
            if atv is None:
                break
            a_tag, a_start, a_end, r_pos = atv
            if a_tag != 0x30:  # SEQUENCE (AttributeTypeAndValue)
                continue
            oid_tlv = _der_read_tlv(name_bytes, a_start)
            if oid_tlv is None or oid_tlv[0] != 0x06:
                continue
            oid_bytes = name_bytes[oid_tlv[1] : oid_tlv[2]]
            val_tlv = _der_read_tlv(name_bytes, oid_tlv[3])
            if val_tlv is None or val_tlv[2] > a_end:
                continue
            if oid_bytes == _OID_COMMON_NAME:
                val = _der_decode_string(val_tlv[0], name_bytes[val_tlv[1] : val_tlv[2]])
                if val:
                    cns.append(val)
            elif oid_bytes == _OID_ORGANIZATION:
                val = _der_decode_string(val_tlv[0], name_bytes[val_tlv[1] : val_tlv[2]])
                if val:
                    orgs.append(val)
    return cns, orgs


def _extract_cert_fields_stdlib(der_bytes: bytes) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    """Pure-stdlib X.509 DER parser returning `(subj_cns, subj_orgs, issuer_cns, issuer_orgs, san_dns)`."""
    cert_tlv = _der_read_tlv(der_bytes, 0)
    if cert_tlv is None or cert_tlv[0] != 0x30:
        return [], [], [], [], []
    tbs_tlv = _der_read_tlv(der_bytes, cert_tlv[1])
    if tbs_tlv is None or tbs_tlv[0] != 0x30:
        return [], [], [], [], []

    fields: list[tuple[int, int, int]] = []
    pos = tbs_tlv[1]
    while pos < tbs_tlv[2]:
        tlv = _der_read_tlv(der_bytes, pos)
        if tlv is None:
            break
        fields.append((tlv[0], tlv[1], tlv[2]))
        pos = tlv[3]

    # Skip optional explicit [0] version tag if present
    idx = 1 if (fields and fields[0][0] == 0xA0) else 0
    # TBSCertificate order: serialNumber, signature, issuer, validity, subject
    issuer_cns: list[str] = []
    issuer_orgs: list[str] = []
    subj_cns: list[str] = []
    subj_orgs: list[str] = []
    if len(fields) > idx + 2 and fields[idx + 2][0] == 0x30:
        issuer_cns, issuer_orgs = _der_extract_name_attrs(der_bytes[fields[idx + 2][1] : fields[idx + 2][2]])
    if len(fields) > idx + 4 and fields[idx + 4][0] == 0x30:
        subj_cns, subj_orgs = _der_extract_name_attrs(der_bytes[fields[idx + 4][1] : fields[idx + 4][2]])

    san_dns: list[str] = []
    # Minimal SubjectAltName DNS extraction from [3] extensions block (OID 2.5.29.17 = 55 1d 11)
    oid_san = bytes((0x55, 0x1D, 0x11))
    for f_tag, f_start, f_end in fields[idx + 5 :]:
        if f_tag != 0xA3:
            continue
        exts_seq = _der_read_tlv(der_bytes, f_start)
        if exts_seq is None or exts_seq[0] != 0x30 or exts_seq[2] > f_end:
            continue
        epos = exts_seq[1]
        while epos < exts_seq[2]:
            ext_tlv = _der_read_tlv(der_bytes, epos)
            if ext_tlv is None:
                break
            epos = ext_tlv[3]
            if ext_tlv[0] != 0x30:
                continue
            oid_tlv = _der_read_tlv(der_bytes, ext_tlv[1])
            if oid_tlv is None or oid_tlv[0] != 0x06 or der_bytes[oid_tlv[1] : oid_tlv[2]] != oid_san:
                continue
            nxt = _der_read_tlv(der_bytes, oid_tlv[3])
            if nxt is None:
                continue
            if nxt[0] == 0x01:  # optional critical boolean
                nxt = _der_read_tlv(der_bytes, nxt[3])
            if nxt is None or nxt[0] != 0x04:
                continue
            gn_seq = _der_read_tlv(der_bytes, nxt[1])
            if gn_seq is None or gn_seq[0] != 0x30:
                continue
            gpos = gn_seq[1]
            while gpos < gn_seq[2]:
                gtlv = _der_read_tlv(der_bytes, gpos)
                if gtlv is None:
                    break
                gpos = gtlv[3]
                if gtlv[0] == 0x82:  # dNSName [2] IA5String
                    val = der_bytes[gtlv[1] : gtlv[2]].decode("ascii", errors="ignore").strip()
                    if val:
                        san_dns.append(val)

    return subj_cns, subj_orgs, issuer_cns, issuer_orgs, san_dns


def _is_bambu_cert_marker(values: list[str]) -> bool:
    for v in values:
        low = v.lower()
        if "bambu" in low or "bbl" in low:
            return True
    return False


def extract_bambu_serial_from_der_cert(der_bytes: bytes) -> str | None:
    """Extract and validate a Bambu Lab printer serial number from its X.509 DER server certificate."""
    if not der_bytes:
        return None

    subj_cns: list[str] = []
    subj_orgs: list[str] = []
    issuer_cns: list[str] = []
    issuer_orgs: list[str] = []
    san_dns: list[str] = []

    parsed_with_crypto = False
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        cert = x509.load_der_x509_certificate(der_bytes)
        subj_cns = [str(a.value).strip() for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME) if a.value]
        subj_orgs = [str(a.value).strip() for a in cert.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME) if a.value]
        issuer_cns = [str(a.value).strip() for a in cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME) if a.value]
        issuer_orgs = [str(a.value).strip() for a in cert.issuer.get_attributes_for_oid(NameOID.ORGANIZATION_NAME) if a.value]
        try:
            san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            san_dns = [str(d).strip() for d in san_ext.value.get_values_for_type(x509.DNSName) if d]
        except Exception:
            san_dns = []
        parsed_with_crypto = True
    except Exception:
        parsed_with_crypto = False

    if not parsed_with_crypto:
        subj_cns, subj_orgs, issuer_cns, issuer_orgs, san_dns = _extract_cert_fields_stdlib(der_bytes)

    has_bambu_identity = _is_bambu_cert_marker(subj_cns + subj_orgs + issuer_cns + issuer_orgs)

    for cn in subj_cns:
        cand = cn.strip().upper()
        if _BAMBU_SERIAL_RE.fullmatch(cand) and (cand[:3] in SERIAL_PREFIX_TO_MODEL_ID or has_bambu_identity):
            return cand

    if has_bambu_identity:
        for dns in san_dns:
            cand = dns.strip().upper()
            if _BAMBU_SERIAL_RE.fullmatch(cand) and cand[:3] in SERIAL_PREFIX_TO_MODEL_ID:
                return cand

    return None


def probe_bambu_tls_printer(
    ip: str,
    port: int = 8883,
    timeout_seconds: float = 0.45,
) -> tuple[str, DiscoveredPrinter] | None:
    """Probe a single host on TCP MQTT TLS port and return `(serial, DiscoveredPrinter)` if it is a Bambu printer."""
    host = (ip or "").strip()
    if not host:
        return None
    ctx = _build_bambu_tls_context()
    raw_sock: socket.socket | None = None
    tls_sock = None
    try:
        raw_sock = socket.create_connection((host, int(port)), timeout=timeout_seconds)
        raw_sock.settimeout(timeout_seconds)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        raw_sock = None
        der = tls_sock.getpeercert(binary_form=True)
    except Exception:
        return None
    finally:
        if tls_sock is not None:
            try:
                tls_sock.close()
            except OSError:
                pass
        if raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass

    serial = extract_bambu_serial_from_der_cert(der or b"")
    if not serial:
        return None

    model_id, canonical = infer_model_from_serial(serial)
    if not model_id or not canonical:
        model_id = "N7"
        canonical = "Bambu Lab P2S"

    return (
        serial,
        DiscoveredPrinter(
            ip=host,
            serial_masked=mask_serial(serial),
            name=canonical,
            model_id=model_id,
            printer_model=canonical,
            connect_mode="lan",
            firmware_version="",
        ),
    )


def _is_usable_private_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str.strip())
    except ValueError:
        return False
    return (
        addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _iface_sort_key(item: tuple[str, str, str]) -> tuple[int, str, str]:
    iface_name = item[0].lower()
    if any(iface_name.startswith(p) for p in _PHYSICAL_IFACE_PREFIXES):
        return (0, iface_name, item[1])
    if any(iface_name.startswith(p) for p in _VIRTUAL_IFACE_PREFIXES):
        return (2, iface_name, item[1])
    return (1, iface_name, item[1])


def _list_private_ipv4_interfaces() -> list[tuple[str, str, str]]:
    """Return prioritized `(iface_name, local_ip, broadcast_ip)` tuples for active private IPv4 interfaces."""
    by_ip: dict[str, tuple[str, str, str]] = {}

    ip_bin = shutil.which("ip")
    if ip_bin:
        try:
            proc = subprocess.run(
                [ip_bin, "-4", "-o", "addr", "show"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    m_iface = re.match(r"^\d+:\s+([^\s]+)\s+inet\s+(\d{1,3}(?:\.\d{1,3}){3}/\d{1,2})", line.strip())
                    if not m_iface:
                        continue
                    ifname = m_iface.group(1)
                    cidr = m_iface.group(2)
                    try:
                        iface_obj = ipaddress.IPv4Interface(cidr)
                    except ValueError:
                        continue
                    local_ip = str(iface_obj.ip)
                    if not _is_usable_private_ipv4(local_ip):
                        continue
                    m_brd = re.search(r"\bbrd\s+(\d{1,3}(?:\.\d{1,3}){3})\b", line)
                    brd_ip = m_brd.group(1) if m_brd else str(iface_obj.network.broadcast_address)
                    by_ip[local_ip] = (ifname, local_ip, brd_ip)
        except Exception:
            pass

    # Fallback / supplement via UDP connect route probes (sends zero packets)
    for probe_target in ("192.168.1.1", "10.0.0.1", "172.16.0.1", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe_target, 9))
            local_ip = s.getsockname()[0]
        except OSError:
            continue
        finally:
            s.close()
        if local_ip not in by_ip and _is_usable_private_ipv4(local_ip):
            net24 = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
            by_ip[local_ip] = ("route", local_ip, str(net24.broadcast_address))

    entries = sorted(by_ip.values(), key=_iface_sort_key)
    non_virtual = [e for e in entries if not any(e[0].lower().startswith(p) for p in _VIRTUAL_IFACE_PREFIXES)]
    return non_virtual if non_virtual else entries


def _collect_warm_candidate_ips() -> list[str]:
    """Collect deduplicated RFC1918 candidate IPv4 hints ONLY (never secrets/codes) from ARP & slicer configs."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(ip_raw: str) -> None:
        if ip_raw not in seen and _is_usable_private_ipv4(ip_raw):
            seen.add(ip_raw)
            candidates.append(ip_raw)

    # 1. Linux ARP cache (entries with complete flag bit 0x2)
    arp_path = Path("/proc/net/arp")
    try:
        if arp_path.is_file():
            for line in arp_path.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 3:
                    ip_tok, _, flags_tok = parts[0], parts[1], parts[2]
                    try:
                        flags_int = int(flags_tok, 16)
                    except ValueError:
                        continue
                    if (flags_int & 0x2) != 0:
                        _add(ip_tok)
    except OSError:
        pass

    # 2. Local BambuStudio / OrcaSlicer config IP hints (strict regex IPv4 extraction only)
    home = Path.home()
    config_paths = (
        home / ".config" / "BambuStudio" / "BambuStudio.conf",
        home / ".var" / "app" / "com.bambulab.BambuStudio" / "config" / "BambuStudio" / "BambuStudio.conf",
        home / "Library" / "Application Support" / "BambuStudio" / "BambuStudio.conf",
        home / ".config" / "OrcaSlicer" / "OrcaSlicer.conf",
    )
    for cfg_path in config_paths:
        try:
            if not cfg_path.is_file() or cfg_path.is_symlink():
                continue
            text = cfg_path.read_text(encoding="utf-8", errors="ignore")[:512_000]
            for ip_hit in _IPV4_EXTRACT_RE.findall(text):
                _add(ip_hit)
        except OSError:
            continue

    return candidates


def _build_msearch_payload(port: int) -> bytes:
    return (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_MULTICAST_ADDR}:{port}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {BAMBU_SSDP_ST}\r\n\r\n"
    ).encode("ascii")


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

    if model_id not in FLEET_MODEL_SPECS and raw_usn:
        inferred_id, inferred_name = infer_model_from_serial(raw_usn)
        if inferred_id:
            model_id = inferred_id
            canonical_model = inferred_name

    return DiscoveredPrinter(
        ip=ip,
        serial_masked=mask_serial(raw_usn),
        name=dev_name or canonical_model or "Bambu Lab Printer",
        model_id=model_id,
        printer_model=canonical_model or "Bambu Lab P2S",
        connect_mode=dev_conn,
        firmware_version=dev_ver,
    )


def _discover_single_ssdp_port(timeout_f: float, ssdp_port: int) -> list[DiscoveredPrinter]:
    """Strict single-port SSDP `M-SEARCH` probe used when `ssdp_port` or `BAMBU_SSDP_PORT` is explicit."""
    msearch_payload = _build_msearch_payload(ssdp_port)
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


def _drain_ssdp_sockets(
    sockets: list[socket.socket],
    ssdp_by_ip: dict[str, DiscoveredPrinter],
    wait_seconds: float,
) -> None:
    if not sockets:
        return
    try:
        readable, _, _ = select.select(sockets, [], [], max(0.0, wait_seconds))
    except (OSError, ValueError):
        return
    for s in readable:
        while True:
            try:
                pkt, addr = s.recvfrom(8192)
            except (BlockingIOError, InterruptedError, socket.timeout, OSError):
                break
            entry = _parse_ssdp_packet(pkt, addr[0])
            if entry is not None:
                ssdp_by_ip[entry.ip] = entry


def discover_bambu_printers(
    timeout_seconds: float = 2.0,
    ssdp_port: int | None = None,
) -> list[DiscoveredPrinter]:
    """Discover Bambu Lab printers across LAN SSDP (`:2021`/`:1990` + passive `NOTIFY`) and TLS `:8883` fallback."""
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise TransportError("INVALID_TIMEOUT", "`timeout_seconds` must be a positive number.")
    timeout_f = float(timeout_seconds)
    if not math.isfinite(timeout_f) or timeout_f <= 0.0 or timeout_f > 30.0:
        raise TransportError("INVALID_TIMEOUT", f"`timeout_seconds` must be in (0, 30] seconds (got {timeout_seconds!r}).")

    env_p = os.environ.get("BAMBU_SSDP_PORT", "").strip()
    explicit_port_mode = (ssdp_port is not None) or bool(env_p)
    if ssdp_port is None:
        if env_p.isascii() and env_p.isdigit():
            ssdp_port = int(env_p)
        else:
            ssdp_port = 2021

    if isinstance(ssdp_port, bool) or not isinstance(ssdp_port, int) or ssdp_port < 1 or ssdp_port > 65535:
        raise TransportError("INVALID_PORT", f"`ssdp_port` must be an integer in 1..65535 (got {ssdp_port!r}).")

    # Preserve strict single-port behavior whenever caller or test harness sets explicit ssdp_port / BAMBU_SSDP_PORT
    if explicit_port_mode:
        return _discover_single_ssdp_port(timeout_f, ssdp_port)

    t0 = time.monotonic()
    total_deadline = t0 + max(timeout_f, 2.5)
    ssdp_deadline = t0 + min(timeout_f, 0.8)

    ifaces = _list_private_ipv4_interfaces()
    local_ips = {ip for _, ip, _ in ifaces}
    broadcast_ips = {brd for _, _, brd in ifaces}

    active_socks: list[socket.socket] = []
    all_socks: list[socket.socket] = []
    ssdp_by_ip: dict[str, DiscoveredPrinter] = {}
    tls_by_ip: dict[str, DiscoveredPrinter] = {}

    def _send_all_msearches() -> None:
        for port in BAMBU_SSDP_PORTS:
            payload = _build_msearch_payload(port)
            targets = [("127.0.0.1", port), (SSDP_MULTICAST_ADDR, port), ("255.255.255.255", port)]
            for brd_ip in broadcast_ips:
                targets.append((brd_ip, port))
            for s in active_socks:
                for target in targets:
                    try:
                        s.sendto(payload, target)
                    except OSError:
                        pass

    try:
        # 1. Active sender sockets: OS default + per-interface IP_MULTICAST_IF
        for if_ip in [None, *[ip for _, ip, _ in ifaces]]:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                so_brd = getattr(socket, "SO_BROADCAST", None)
                if so_brd is not None:
                    try:
                        s.setsockopt(socket.SOL_SOCKET, so_brd, 1)
                    except OSError:
                        pass
                if if_ip is not None:
                    try:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(if_ip))
                    except OSError:
                        pass
                s.bind((if_ip or "0.0.0.0", 0))
                s.setblocking(False)
                active_socks.append(s)
                all_socks.append(s)
            except OSError:
                s.close()

        # 2. Passive NOTIFY listener sockets on both :2021 and :1990 (SO_REUSEPORT coexists with Bambu Studio)
        so_reuseport = getattr(socket, "SO_REUSEPORT", None)
        for port in BAMBU_SSDP_PORTS:
            ps = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                ps.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if so_reuseport is not None:
                    try:
                        ps.setsockopt(socket.SOL_SOCKET, so_reuseport, 1)
                    except OSError:
                        pass
                ps.bind(("0.0.0.0", port))
                for join_ip in ("0.0.0.0", *local_ips):
                    try:
                        mreq = struct.pack("4s4s", socket.inet_aton(SSDP_MULTICAST_ADDR), socket.inet_aton(join_ip))
                        ps.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                    except OSError:
                        pass
                ps.setblocking(False)
                all_socks.append(ps)
            except OSError:
                ps.close()

        _send_all_msearches()
        resent = False
        while time.monotonic() < ssdp_deadline:
            now = time.monotonic()
            if not resent and not ssdp_by_ip and (now - t0) >= 0.4:
                _send_all_msearches()
                resent = True
            _drain_ssdp_sockets(all_socks, ssdp_by_ip, min(0.15, max(0.0, ssdp_deadline - now)))

        # 3. Warm hint TLS :8883 probes (ARP + local slicer configs) when SSDP found nothing
        probed_ips: set[str] = set()
        if not ssdp_by_ip:
            warm_ips = [ip for ip in _collect_warm_candidate_ips() if ip not in local_ips]
            if warm_ips:
                probed_ips.update(warm_ips)
                workers = min(32, len(warm_ips))
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = {ex.submit(probe_bambu_tls_printer, ip, 8883, 0.35): ip for ip in warm_ips}
                    for fut in concurrent.futures.as_completed(futs):
                        res = fut.result()
                        if res is not None:
                            _, printer = res
                            tls_by_ip[printer.ip] = printer
            _drain_ssdp_sockets(all_socks, ssdp_by_ip, 0.0)

        # 4. Bounded /24 subnet TLS :8883 fallback when UDP SSDP and warm hints yielded zero printers
        if not ssdp_by_ip and not tls_by_ip and time.monotonic() < total_deadline:
            scan_ips: list[str] = []
            seen_subnets: set[str] = set()
            for _, lip, _ in ifaces:
                net = ipaddress.IPv4Network(f"{lip}/24", strict=False)
                net_key = str(net)
                if net_key in seen_subnets:
                    continue
                seen_subnets.add(net_key)
                if len(seen_subnets) > 2:
                    break
                for host_ip in net.hosts():
                    hs = str(host_ip)
                    if hs not in local_ips and hs not in probed_ips:
                        scan_ips.append(hs)
                        probed_ips.add(hs)

            if scan_ips:
                def _guarded_probe(target_ip: str) -> tuple[str, DiscoveredPrinter] | None:
                    rem = total_deadline - time.monotonic()
                    if rem <= 0.05:
                        return None
                    return probe_bambu_tls_printer(target_ip, 8883, min(0.28, rem))

                with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
                    futs = [ex.submit(_guarded_probe, ip) for ip in scan_ips]
                    for fut in concurrent.futures.as_completed(futs):
                        res = fut.result()
                        if res is not None:
                            _, printer = res
                            tls_by_ip[printer.ip] = printer

        # Final non-blocking drain so late SSDP NOTIFY replies enrich TLS cert discoveries
        _drain_ssdp_sockets(all_socks, ssdp_by_ip, 0.05)
    finally:
        for s in all_socks:
            try:
                s.close()
            except OSError:
                pass

    # Merge deduplicated by IP, preferring SSDP metadata (custom devname + firmware_version)
    merged: dict[str, DiscoveredPrinter] = dict(tls_by_ip)
    merged.update(ssdp_by_ip)
    return list(merged.values())

