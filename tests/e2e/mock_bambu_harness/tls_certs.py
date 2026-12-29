"""Ephemeral self-signed X.509v3 TLS certificate generator using pure stdlib + openssl CLI.

Zero third-party Python dependencies (runs identically under /opt/pipx/venvs/pytest and pyenv).
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile


@dataclass
class EphemeralTLSCert:
    """Holds paths to an ephemeral RSA-2048 X.509v3 PEM certificate and private key."""

    cert_path: Path
    key_path: Path
    _temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def create_server_ssl_context(self) -> ssl.SSLContext:
        """Create a fresh per-server/per-connection TLS server SSLContext."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        if hasattr(ctx, "num_tickets"):
            ctx.num_tickets = 8
        ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        return ctx

    def create_client_ssl_context(self, verify: bool = False) -> ssl.SSLContext:
        """Create a client SSLContext (verifying against this CA cert if verify=True)."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if verify:
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.check_hostname = True
            ctx.load_verify_locations(cafile=str(self.cert_path))
        else:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        return ctx

    def cleanup(self) -> None:
        """Remove temporary directory if owned by this instance."""
        if self._temp_dir is not None:
            try:
                self._temp_dir.cleanup()
            except OSError:
                pass
            self._temp_dir = None

    def __enter__(self) -> EphemeralTLSCert:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.cleanup()


def generate_ephemeral_tls_cert(
    out_dir: str | Path | None = None,
    serial: str = "01P00A451800123",
) -> EphemeralTLSCert:
    """Generate an RSA-2048 X.509v3 self-signed certificate for 127.0.0.1 / localhost."""
    openssl_bin = shutil.which("openssl") or "/usr/bin/openssl"
    if not os.path.exists(openssl_bin):
        raise RuntimeError("openssl binary not found on host; cannot generate ephemeral TLS cert")

    temp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    if out_dir is None:
        temp_dir_obj = tempfile.TemporaryDirectory(prefix="bambu_e2e_tls_")
        base_dir = Path(temp_dir_obj.name)
    else:
        base_dir = Path(out_dir)
        base_dir.mkdir(parents=True, exist_ok=True)

    cert_path = base_dir / "mock_bambu_cert.pem"
    key_path = base_dir / "mock_bambu_key.pem"

    san_entries = ["IP:127.0.0.1", "DNS:localhost"]
    clean_serial = "".join(ch for ch in serial if ch.isalnum() or ch == "-")
    if clean_serial:
        san_entries.append(f"DNS:{clean_serial}")
    san_value = ",".join(san_entries)

    cmd = [
        openssl_bin,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-sha256",
        "-days",
        "2",
        "-subj",
        "/CN=127.0.0.1/O=BambuLabMock",
        "-addext",
        f"subjectAltName={san_value}",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign",
        "-keyout",
        str(key_path),
        "-out",
        str(cert_path),
    ]

    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15.0,
        check=False,
    )
    if proc.returncode != 0 or not cert_path.is_file() or not key_path.is_file():
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()
        raise RuntimeError(
            f"openssl cert generation failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )

    os.chmod(key_path, 0o600)
    os.chmod(cert_path, 0o644)
    return EphemeralTLSCert(cert_path=cert_path, key_path=key_path, _temp_dir=temp_dir_obj)
