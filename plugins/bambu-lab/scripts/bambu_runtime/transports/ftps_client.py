"""Bambu Lab Implicit FTPS (`:990`) uploader with mandatory PASV TLS session reuse and `storbinary_no_unwrap`."""

from __future__ import annotations

import ftplib
import re
import socket
import ssl
from pathlib import Path

from .errors import TransportError

_SAFE_REMOTE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _build_bambu_tls_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Clear Python 3.13+ strict X.509 extension check if defined
    strict_flag = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict_flag and (ctx.verify_flags & strict_flag):
        ctx.verify_flags &= ~strict_flag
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
        """Upload binary payload and close data socket directly without `SSLSocket.unwrap()` EOF hang."""
        self.voidcmd("TYPE I")
        conn, _ = self.ntransfercmd(cmd)
        try:
            offset = 0
            total = len(data_bytes)
            while offset < total:
                conn.sendall(data_bytes[offset : offset + blocksize])
                offset += blocksize
        finally:
            # Critical Bambu vsftpd workaround: NEVER call conn.unwrap() here!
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
    ctx = _build_bambu_tls_context()
    ftps = BambuImplicitFTP_TLS(context=ctx, timeout=timeout_seconds)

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

    try:
        ftps.connect(host=host.strip(), port=int(port), timeout=timeout_seconds)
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
            resp = ftps.storbinary_no_unwrap(f"STOR {clean_remote_name}", payload)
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
        try:
            ftps.close()
        except Exception:
            pass
        raise
    except (socket.timeout, TimeoutError) as exc:
        try:
            ftps.close()
        except Exception:
            pass
        raise TransportError("FTPS_TIMEOUT", f"Timed out connecting/uploading to Bambu FTPS {host}:{port}.") from exc
    except (OSError, ssl.SSLError, *ftplib.all_errors) as exc:
        try:
            ftps.close()
        except Exception:
            pass
        err_s = str(exc)
        if "522" in err_s or "session reuse" in err_s.lower():
            raise TransportError(
                "FTPS_522_SESSION_REUSE_REJECTED",
                "FTPS 522 SSL session reuse rejected by Bambu vsftpd data socket.",
            ) from exc
        raise TransportError("FTPS_CONNECTION_ERROR", f"Unable to connect to Bambu FTPS {host}:{port}.") from exc
