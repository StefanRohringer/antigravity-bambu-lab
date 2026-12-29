"""Bambu Lab Implicit FTPS (`:990`) uploader with mandatory PASV TLS session reuse and graceful TLS `close_notify`."""

from __future__ import annotations

import contextlib
import ftplib
import re
import socket
import ssl
from pathlib import Path

from .errors import TransportError

_SAFE_REMOTE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _build_bambu_tls_context(*, prefer_tls12: bool = True) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Clear Python 3.13+ strict X.509 extension check if defined
    strict_flag = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict_flag and (ctx.verify_flags & strict_flag):
        ctx.verify_flags &= ~strict_flag
    # Prefer TLS 1.2 on Bambu FTPS (:990): all Bambu printers (ESP32 mbedTLS on P1/A1 and
    # Linux vsftpd on P2S/H2/X1) support TLS 1.2, where SSLSession reuse is synchronous and
    # vsftpd never injects asynchronous post-handshake TLS 1.3 NewSessionTicket records onto
    # write-only PASV data sockets (preventing Linux tcp_close() unread-queue TCP RST -> 426).
    if prefer_tls12 and hasattr(ssl, "TLSVersion") and hasattr(ctx, "maximum_version"):
        with contextlib.suppress(ValueError, ssl.SSLError):
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class BambuImplicitFTP_TLS(ftplib.FTP_TLS):
    """Implicit FTPS client reusing control-channel `SSLSession` on `PASV` data channels (prevents Bambu `522`)."""

    def connect(
        self,
        host: str = "",
        port: int = 0,
        timeout: float = -999,
        source_address: tuple[str, int] | None = None,
    ) -> str:
        if host != "":
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address

        raw_sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        try:
            self.af = raw_sock.family
            self.sock = self.context.wrap_socket(raw_sock, server_hostname=self.host)
            self.file = self.sock.makefile("r", encoding=self.encoding)
            self.welcome = self.getresp()
            return self.welcome
        except BaseException:
            try:
                raw_sock.close()
            except OSError:
                pass
            raise

    def ntransfercmd(self, cmd: str, rest: int | None = None) -> tuple[socket.socket, int | None]:
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            ctrl_session = getattr(self.sock, "session", None)
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=ctrl_session,
            )
        return conn, size

    def storbinary_no_unwrap(self, cmd: str, data_bytes: bytes, blocksize: int = 65536) -> str:
        """Upload binary payload with timeout-bounded TLS `close_notify` + clean TCP `FIN`.

        OpenSSL 3 `vsftpd` on Bambu Lab P2S / H2 / X1 requires a TLS `close_notify` alert
        (`SSL_shutdown`) before TCP EOF on `STOR` data streams; closing raw TCP directly causes
        `SSL_R_UNEXPECTED_EOF_WHILE_READING` -> `426 Failure reading network stream.`
        Bounding `unwrap()` to `<= 1.5s` satisfies strict OpenSSL 3 `vsftpd` in `< 2 ms` while
        preventing infinite `unwrap()` hangs on legacy servers that omit reciprocal `close_notify`.
        """
        self.voidcmd("TYPE I")
        conn: socket.socket | None
        conn, _ = self.ntransfercmd(cmd)
        try:
            offset = 0
            total = len(data_bytes)
            while offset < total:
                conn.sendall(data_bytes[offset : offset + blocksize])
                offset += blocksize

            if isinstance(conn, ssl.SSLSocket):
                prev_timeout = conn.gettimeout()
                unwrap_timeout = 1.5 if prev_timeout is None else min(max(0.5, float(prev_timeout)), 1.5)
                try:
                    conn.settimeout(unwrap_timeout)
                    raw_sock = conn.unwrap()
                    with contextlib.suppress(OSError):
                        raw_sock.shutdown(socket.SHUT_WR)
                    raw_sock.close()
                    conn = None
                except (TimeoutError, socket.timeout, ssl.SSLError, OSError):
                    # Outbound `close_notify` was already transmitted by `unwrap()`. Drain any
                    # unread post-handshake records so Linux `tcp_close()` sends FIN (never RST).
                    with contextlib.suppress(Exception):
                        conn.setblocking(False)
                        while conn.recv(16384):
                            pass
                    with contextlib.suppress(OSError):
                        conn.shutdown(socket.SHUT_WR)
            elif conn is not None:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_WR)
        finally:
            if conn is not None:
                with contextlib.suppress(OSError):
                    conn.close()
        return self.voidresp()


def sanitize_remote_3mf_filename(filename: str) -> str:
    """Ensure remote FTPS filename is pure ASCII `[A-Za-z0-9._-]+.gcode.3mf` with no directory separators."""
    base = Path(filename).name.strip()
    if not base.lower().endswith(".gcode.3mf"):
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(base).stem).strip("._-") or "job"
        base = f"{stem}.gcode.3mf"
    else:
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", base[:-10]).strip("._-") or "job"
        base = f"{stem}.gcode.3mf"
    if not _SAFE_REMOTE_FILENAME_RE.fullmatch(base):
        base = "bambu_job.gcode.3mf"
    return base


def _connect_implicit_ftps(
    *,
    host: str,
    port: int,
    timeout_seconds: float,
    prefer_tls12: bool = True,
) -> BambuImplicitFTP_TLS:
    """Connect to Implicit FTPS (`:990`), preferring TLS 1.2 and falling back to default TLS if required."""
    ctx = _build_bambu_tls_context(prefer_tls12=prefer_tls12)
    ftps = BambuImplicitFTP_TLS(context=ctx, timeout=timeout_seconds)
    try:
        ftps.connect(host=host, port=port, timeout=timeout_seconds)
        return ftps
    except ssl.SSLError:
        with contextlib.suppress(Exception):
            ftps.close()
        if not prefer_tls12:
            raise
    ctx_any = _build_bambu_tls_context(prefer_tls12=False)
    ftps_any = BambuImplicitFTP_TLS(context=ctx_any, timeout=timeout_seconds)
    ftps_any.connect(host=host, port=port, timeout=timeout_seconds)
    return ftps_any


def upload_gcode_3mf_via_ftps(
    *,
    host: str,
    port: int,
    access_code: str,
    local_gcode_3mf_path: Path,
    remote_filename: str | None = None,
    timeout_seconds: float = 20.0,
    sdcard_present: bool | None = None,
) -> dict[str, str | int]:
    """Upload a verified `.gcode.3mf` archive to `/cache/<name>` (or FTPS root `/<name>` fallback) on Bambu Implicit FTPS (`:990`)."""
    if not host or not host.strip():
        raise TransportError("MISSING_PRINTER_IP", "Printer IP/hostname is required for LAN FTPS upload.")
    if not access_code or not access_code.strip():
        raise TransportError(
            "MISSING_LAN_ACCESS_CODE",
            "Bambu LAN Access Code is not configured (set BAMBU_LAN_ACCESS_CODE or configure secret vault).",
        )
    if not local_gcode_3mf_path.is_file():
        raise TransportError("SLICE_FILE_NOT_FOUND", f"Local .gcode.3mf not found: {local_gcode_3mf_path}")

    payload = local_gcode_3mf_path.read_bytes()
    clean_remote_name = sanitize_remote_3mf_filename(remote_filename or local_gcode_3mf_path.name)

    if sdcard_present is False:
        storage_diag = (
            "Live MQTT telemetry reports `sdcard: false` — NO external USB flash drive / MicroSD card is currently "
            "detected by the printer! "
        )
    elif sdcard_present is True:
        storage_diag = (
            "Live MQTT telemetry reports `sdcard: true` (external storage is inserted), which indicates FTPS write access "
            "is locked because 'LAN Only Mode' or 'Developer Mode' is OFF (or the printer needs a reboot after toggling). "
        )
    else:
        storage_diag = ""

    chroot_guidance = (
        f"{storage_diag}On Bambu Lab P2S / H2-series / Auth-Control firmware, check BOTH hardware requirements: "
        "(1) Insert a FAT32/exFAT USB flash drive into the P2S USB port (FTPS :990 writes exclusively to "
        "external USB storage, not internal eMMC; MicroSD card on X1/P1/A1), and "
        "(2) Enable 'LAN Only Mode' and 'Developer Mode' on the touchscreen "
        "(P2S/H2/X1: Settings -> LAN Only -> LAN Only Mode: ON -> Developer Mode: ON; "
        "P1/A1: Settings -> WLAN -> LAN Only Mode: ON -> Developer Mode: ON). "
        "To print without a USB stick or while keeping Bambu Cloud / Bambu Handy active, use "
        "bambu_export_offline_3mf(..., open_in_bambu_studio=True)."
    )

    last_426_exc: Exception | None = None
    for attempt_idx, block_sz in enumerate((65536, 16384)):
        ftps: BambuImplicitFTP_TLS | None = None
        try:
            ftps = _connect_implicit_ftps(
                host=host.strip(),
                port=int(port),
                timeout_seconds=timeout_seconds,
                prefer_tls12=True,
            )
            try:
                ftps.login(user="bblp", passwd=access_code.strip())
            except ftplib.error_perm as exc:
                raise TransportError(
                    "FTPS_AUTH_FAILED",
                    "FTPS 530 authentication rejected by printer (verify your 8-character Bambu LAN Access Code).",
                ) from exc

            ftps.prot_p()

            remote_rel_dir = "/cache"
            try:
                ftps.cwd("/cache")
            except ftplib.error_perm as exc:
                code_str = str(exc).strip()[:3]
                if code_str in ("550", "553"):
                    # 1) Try creating `/cache` (freshly formatted FAT32/exFAT USB stick on P2S/H2).
                    mkd_ok = False
                    try:
                        ftps.mkd("/cache")
                        ftps.cwd("/cache")
                        mkd_ok = True
                    except ftplib.all_errors:
                        mkd_ok = False
                    # 2) If `vsftpd` disallows `MKD` (common on Bambu firmware), fall back to FTPS root `/` (`ftp:///<name>`).
                    if not mkd_ok:
                        remote_rel_dir = ""
                        try:
                            ftps.cwd("/")
                        except ftplib.all_errors:
                            pass
                else:
                    raise TransportError("FTPS_CWD_FAILED", f"FTPS directory change to /cache failed ({code_str}).") from exc

            try:
                resp = ftps.storbinary_no_unwrap(f"STOR {clean_remote_name}", payload, blocksize=block_sz)
            except ftplib.all_errors as exc:
                raw_err = str(exc)
                if "522" in raw_err or "session reuse" in raw_err.lower():
                    raise TransportError(
                        "FTPS_522_SESSION_REUSE_REJECTED",
                        "FTPS 522 SSL session reuse required: printer vsftpd rejected PASV data channel TLS session.",
                    ) from exc
                if "550" in raw_err or "553" in raw_err:
                    raise TransportError(
                        "FTPS_CLOUD_CHROOT_LOCKED",
                        f"FTPS 550/553 write rejected on {remote_rel_dir or '/'}: {chroot_guidance}",
                    ) from exc
                if raw_err.strip().startswith("426") and attempt_idx == 0:
                    last_426_exc = exc
                    with contextlib.suppress(Exception):
                        ftps.close()
                    continue
                raise TransportError("FTPS_UPLOAD_FAILED", f"FTPS STOR upload failed ({raw_err[:160]}).") from exc

            if "522" in resp:
                raise TransportError(
                    "FTPS_522_SESSION_REUSE_REJECTED",
                    "FTPS 522 SSL session reuse required on PASV data transfer.",
                )

            try:
                ftps.quit()
            except Exception:
                ftps.close()

            remote_path = f"{remote_rel_dir}/{clean_remote_name}" if remote_rel_dir else f"/{clean_remote_name}"
            return {
                "remote_dir": remote_rel_dir or "/",
                "remote_filename": clean_remote_name,
                "remote_path": remote_path,
                "bytes_uploaded": len(payload),
                "ftp_response": resp,
            }
        except TransportError:
            if ftps is not None:
                with contextlib.suppress(Exception):
                    ftps.close()
            raise
        except (socket.timeout, TimeoutError) as exc:
            if ftps is not None:
                with contextlib.suppress(Exception):
                    ftps.close()
            raise TransportError("FTPS_TIMEOUT", f"Timed out connecting/uploading to Bambu FTPS {host}:{port}.") from exc
        except (OSError, ssl.SSLError, *ftplib.all_errors) as exc:
            if ftps is not None:
                with contextlib.suppress(Exception):
                    ftps.close()
            err_s = str(exc)
            if "522" in err_s or "session reuse" in err_s.lower():
                raise TransportError(
                    "FTPS_522_SESSION_REUSE_REJECTED",
                    "FTPS 522 SSL session reuse rejected by Bambu vsftpd data socket.",
                ) from exc
            raise TransportError("FTPS_CONNECTION_ERROR", f"Unable to connect to Bambu FTPS {host}:{port}.") from exc

    raise TransportError(
        "FTPS_UPLOAD_FAILED",
        f"FTPS STOR upload failed ({str(last_426_exc)[:160] if last_426_exc else '426'}).",
    )
