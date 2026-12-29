"""Loopback Implicit FTPS (:990-equivalent) server emulating Bambu Lab vsftpd 3.0.5.

Enforces:
- Immediate Implicit TLS handshake upon TCP accept.
- USER bblp + PASS <access_code> authentication (530 on bad credentials).
- Per-control-connection SSLContext shared ONLY with that connection's PASV/EPSV data socket
  so ``d_ssl.session_reused`` accurately verifies per-connection TLS 1.2 & TLS 1.3 session reuse
  (returning ``522 SSL connection failed: session reuse required`` when missing).
- Non-deadlocking ``STOR`` ordering: sends ``150`` on control channel BEFORE ``accept()`` and
  ``wrap_socket()`` on the passive data listener, and tolerates ``storbinary_no_unwrap`` EOFs.
"""

from __future__ import annotations

from pathlib import Path
import posixpath
import socket
import ssl
import threading


class MockImplicitFTPSServer:
    """Thread-per-connection loopback Implicit FTPS server for Bambu Lab E2E tests."""

    def __init__(
        self,
        cert_path: str | Path,
        key_path: str | Path,
        access_code: str = "A7K9P2Q4",
        require_session_reuse: bool = True,
        cloud_chroot_locked: bool = False,
    ) -> None:
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        self.access_code = access_code
        self.require_session_reuse = require_session_reuse
        self.cloud_chroot_locked = cloud_chroot_locked

        # Fault-injection flags for Tier 2 boundary tests
        self.simulate_disk_full = False
        self.drop_mid_transfer = False

        self._lock = threading.Lock()
        self.uploaded_files: dict[str, bytes] = {}
        self.directories: set[str] = {"/", "/cache", "/sdcard", "/sdcard/cache"}
        self.session_reuse_rejections: int = 0
        self.auth_failures: int = 0
        self.command_log: list[str] = []

        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._client_threads: list[threading.Thread] = []
        self._active_sockets: set[socket.socket] = set()
        self._running = threading.Event()
        self.port: int = 0

    @property
    def files(self) -> dict[str, bytes]:
        """Alias for ``uploaded_files``."""
        return self.uploaded_files

    @property
    def enforce_session_reuse(self) -> bool:
        return self.require_session_reuse

    @enforce_session_reuse.setter
    def enforce_session_reuse(self, value: bool) -> None:
        self.require_session_reuse = value

    @property
    def session_reuse_failures(self) -> int:
        return self.session_reuse_rejections

    def get_uploaded_file(self, path_or_name: str) -> bytes | None:
        """Look up an uploaded file by exact virtual path or basename."""
        with self._lock:
            if path_or_name in self.uploaded_files:
                return self.uploaded_files[path_or_name]
            norm = "/" + path_or_name.lstrip("/")
            if norm in self.uploaded_files:
                return self.uploaded_files[norm]
            target_base = posixpath.basename(path_or_name)
            for k, v in self.uploaded_files.items():
                if posixpath.basename(k) == target_base:
                    return v
        return None

    def reset_recorded(self) -> None:
        """Clear uploaded files and telemetry counters."""
        with self._lock:
            self.uploaded_files.clear()
            self.session_reuse_rejections = 0
            self.auth_failures = 0
            self.command_log.clear()
        self.simulate_disk_full = False
        self.drop_mid_transfer = False

    def start(self) -> int:
        """Bind ephemeral loopback port and start accept daemon thread."""
        if self._running.is_set():
            return self.port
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
            name=f"MockImplicitFTPS-{self.port}",
            daemon=True,
        )
        self._accept_thread.start()
        return self.port

    def stop(self) -> None:
        """Stop accepting connections and close all active sockets cleanly."""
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

    def _create_connection_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        if hasattr(ctx, "num_tickets"):
            ctx.num_tickets = 8
        ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        return ctx

    def _register_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.add(sock)

    def _unregister_socket(self, sock: socket.socket | None) -> None:
        if sock is None:
            return
        with self._lock:
            self._active_sockets.discard(sock)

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

    @staticmethod
    def _send_line(ctrl_ssl: ssl.SSLSocket, line: str) -> None:
        if not line.endswith("\r\n"):
            line += "\r\n"
        ctrl_ssl.sendall(line.encode("utf-8"))

    @staticmethod
    def _close_quietly(sock: socket.socket | None) -> None:
        if sock is None:
            return
        try:
            sock.close()
        except OSError:
            pass

    def _norm_virtual_path(self, cwd: str, arg: str) -> str:
        raw_arg = arg.strip()
        if not raw_arg:
            return cwd
        joined = posixpath.join(cwd, raw_arg) if not raw_arg.startswith("/") else raw_arg
        norm = posixpath.normpath(joined)
        if not norm.startswith("/"):
            norm = "/" + norm
        return norm

    def _handle_client(self, raw_ctrl: socket.socket) -> None:
        self._register_socket(raw_ctrl)
        raw_ctrl.settimeout(10.0)
        conn_ctx = self._create_connection_ssl_context()
        ctrl_ssl: ssl.SSLSocket | None = None
        pasv_listener: socket.socket | None = None
        try:
            ctrl_ssl = conn_ctx.wrap_socket(raw_ctrl, server_side=True)
            # Control socket already received its 8 reusable TLS 1.3 session tickets; suppress
            # unsolicited server->client NewSessionTicket records on passive STOR/LIST/RETR data
            # sockets so storbinary_no_unwrap close() never triggers Linux unread-queue TCP RST.
            if hasattr(conn_ctx, "num_tickets"):
                conn_ctx.num_tickets = 0
            self._register_socket(ctrl_ssl)
            self._send_line(ctrl_ssl, "220 Bambu Lab vsftpd 3.0.5")

            pending_user: str | None = None
            authenticated = False
            prot_p = False
            cwd = "/"
            line_buf = b""

            while self._running.is_set():
                if b"\n" not in line_buf:
                    try:
                        chunk = ctrl_ssl.recv(4096)
                    except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                        break
                    except OSError:
                        break
                    if not chunk:
                        break
                    line_buf += chunk
                    if len(line_buf) > 65536:
                        break
                    if b"\n" not in line_buf:
                        continue

                raw_line, line_buf = line_buf.split(b"\n", 1)
                cmdline = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                if not cmdline:
                    continue

                parts = cmdline.split(" ", 1)
                verb = parts[0].upper()
                arg = parts[1] if len(parts) > 1 else ""

                with self._lock:
                    if verb == "PASS":
                        self.command_log.append("PASS [REDACTED]")
                    else:
                        self.command_log.append(cmdline)

                if verb == "USER":
                    pending_user = arg.strip()
                    authenticated = False
                    self._send_line(ctrl_ssl, "331 Please specify the password.")
                    continue

                if verb == "PASS":
                    if pending_user == "bblp" and arg == self.access_code:
                        authenticated = True
                        self._send_line(ctrl_ssl, "230 Login successful.")
                    else:
                        authenticated = False
                        with self._lock:
                            self.auth_failures += 1
                        self._send_line(ctrl_ssl, "530 Login incorrect.")
                    continue

                if verb == "SYST":
                    self._send_line(ctrl_ssl, "215 UNIX Type: L8")
                    continue

                if verb == "FEAT":
                    ctrl_ssl.sendall(
                        b"211-Features:\r\n"
                        b" PASV\r\n"
                        b" EPSV\r\n"
                        b" PBSZ\r\n"
                        b" PROT\r\n"
                        b" UTF8\r\n"
                        b" SIZE\r\n"
                        b"211 End\r\n"
                    )
                    continue

                if verb == "OPTS":
                    self._send_line(ctrl_ssl, "200 Always in UTF8 mode.")
                    continue

                if verb == "PBSZ":
                    if arg.strip() == "0":
                        self._send_line(ctrl_ssl, "200 PBSZ set to 0.")
                    else:
                        self._send_line(ctrl_ssl, "501 Invalid PBSZ argument.")
                    continue

                if verb == "PROT":
                    mode = arg.strip().upper()
                    if mode == "P":
                        prot_p = True
                        self._send_line(ctrl_ssl, "200 PROT now Private.")
                    elif mode == "C":
                        prot_p = False
                        self._send_line(
                            ctrl_ssl,
                            "521 Data connection cannot be opened with this PROT setting.",
                        )
                    else:
                        self._send_line(ctrl_ssl, "504 Unsupported PROT level.")
                    continue

                if verb == "TYPE":
                    tmode = arg.strip().upper()
                    if tmode.startswith("A"):
                        self._send_line(ctrl_ssl, "200 Switching to ASCII mode.")
                    else:
                        self._send_line(ctrl_ssl, "200 Switching to Binary mode.")
                    continue

                if verb == "NOOP":
                    self._send_line(ctrl_ssl, "200 NOOP ok.")
                    continue

                if verb == "QUIT":
                    self._send_line(ctrl_ssl, "221 Goodbye.")
                    break

                # All remaining commands require authentication
                if not authenticated:
                    self._send_line(ctrl_ssl, "530 Please login with USER and PASS.")
                    continue

                if verb in ("PWD", "XPWD"):
                    self._send_line(ctrl_ssl, f'257 "{cwd}" is the current directory.')
                    continue

                if verb in ("CWD", "XCWD"):
                    target_raw = arg.strip() or "/"
                    if self.cloud_chroot_locked and target_raw not in ("/", "."):
                        self._send_line(ctrl_ssl, "550 Permission denied.")
                    else:
                        cwd = self._norm_virtual_path(cwd, target_raw)
                        with self._lock:
                            self.directories.add(cwd)
                        self._send_line(ctrl_ssl, "250 Directory successfully changed.")
                    continue

                if verb in ("CDUP", "XCUP"):
                    cwd = posixpath.dirname(cwd.rstrip("/")) or "/"
                    self._send_line(ctrl_ssl, "250 Directory successfully changed.")
                    continue

                if verb in ("MKD", "XMKD"):
                    if self.cloud_chroot_locked:
                        self._send_line(ctrl_ssl, "550 Permission denied.")
                    else:
                        new_dir = self._norm_virtual_path(cwd, arg)
                        with self._lock:
                            self.directories.add(new_dir)
                        self._send_line(ctrl_ssl, f'257 "{new_dir}" created.')
                    continue

                if verb == "SIZE":
                    target = self._norm_virtual_path(cwd, arg)
                    with self._lock:
                        data = self.uploaded_files.get(target)
                    if data is not None:
                        self._send_line(ctrl_ssl, f"213 {len(data)}")
                    else:
                        self._send_line(ctrl_ssl, "550 Could not get file size.")
                    continue

                if verb == "DELE":
                    target = self._norm_virtual_path(cwd, arg)
                    with self._lock:
                        existed = self.uploaded_files.pop(target, None) is not None
                    if existed:
                        self._send_line(ctrl_ssl, "250 Delete operation successful.")
                    else:
                        self._send_line(ctrl_ssl, "550 Delete operation failed.")
                    continue

                if verb in ("PASV", "EPSV"):
                    self._unregister_socket(pasv_listener)
                    self._close_quietly(pasv_listener)
                    pasv_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    pasv_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    pasv_listener.bind(("127.0.0.1", 0))
                    pasv_listener.listen(1)
                    pasv_listener.settimeout(8.0)
                    self._register_socket(pasv_listener)
                    data_port = int(pasv_listener.getsockname()[1])
                    if verb == "PASV":
                        p1, p2 = divmod(data_port, 256)
                        self._send_line(
                            ctrl_ssl,
                            f"227 Entering Passive Mode (127,0,0,1,{p1},{p2}).",
                        )
                    else:
                        self._send_line(
                            ctrl_ssl,
                            f"229 Entering Extended Passive Mode (|||{data_port}|).",
                        )
                    continue

                if verb == "STOR":
                    if not prot_p:
                        self._send_line(
                            ctrl_ssl,
                            "521 Data connection cannot be opened with this PROT setting.",
                        )
                        continue
                    if pasv_listener is None:
                        self._send_line(ctrl_ssl, "425 Use PASV or EPSV first.")
                        continue
                    norm_path = self._norm_virtual_path(cwd, arg)
                    if self.cloud_chroot_locked and posixpath.dirname(norm_path) not in ("/", ""):
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                        self._send_line(ctrl_ssl, "550 Permission denied.")
                        continue
                    if self.simulate_disk_full:
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                        self._send_line(ctrl_ssl, "552 Exceeded storage allocation.")
                        continue

                    # CRITICAL: Send 150 on control channel BEFORE accept()/wrap_socket()
                    self._send_line(ctrl_ssl, "150 Ok to send data.")
                    d_raw: socket.socket | None = None
                    d_ssl: ssl.SSLSocket | None = None
                    try:
                        d_raw, _ = pasv_listener.accept()
                        d_raw.settimeout(10.0)
                        d_ssl = conn_ctx.wrap_socket(d_raw, server_side=True)
                        self._register_socket(d_ssl)

                        if self.require_session_reuse and not d_ssl.session_reused:
                            with self._lock:
                                self.session_reuse_rejections += 1
                            self._unregister_socket(d_ssl)
                            self._close_quietly(d_ssl)
                            d_ssl = None
                            self._send_line(
                                ctrl_ssl,
                                "522 SSL connection failed: session reuse required",
                            )
                            continue

                        payload = bytearray()
                        aborted = False
                        while True:
                            if self.drop_mid_transfer and len(payload) > 0:
                                aborted = True
                                break
                            try:
                                chunk = d_ssl.recv(65536)
                            except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                                break
                            if not chunk:
                                break
                            payload.extend(chunk)

                        self._unregister_socket(d_ssl)
                        self._close_quietly(d_ssl)
                        d_ssl = None

                        if aborted:
                            self._send_line(ctrl_ssl, "426 Failure reading network stream.")
                            continue

                        with self._lock:
                            self.uploaded_files[norm_path] = bytes(payload)
                        self._send_line(ctrl_ssl, "226 Transfer complete.")
                    except OSError:
                        self._send_line(ctrl_ssl, "425 Failed to establish data connection.")
                    finally:
                        self._unregister_socket(d_ssl)
                        self._close_quietly(d_ssl)
                        if d_ssl is None and d_raw is not None:
                            self._close_quietly(d_raw)
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                    continue

                if verb in ("LIST", "NLST"):
                    if not prot_p:
                        self._send_line(
                            ctrl_ssl,
                            "521 Data connection cannot be opened with this PROT setting.",
                        )
                        continue
                    if pasv_listener is None:
                        self._send_line(ctrl_ssl, "425 Use PASV or EPSV first.")
                        continue

                    self._send_line(ctrl_ssl, "150 Here comes the directory listing.")
                    d_raw = None
                    d_ssl = None
                    try:
                        d_raw, _ = pasv_listener.accept()
                        d_raw.settimeout(10.0)
                        d_ssl = conn_ctx.wrap_socket(d_raw, server_side=True)
                        if self.require_session_reuse and not d_ssl.session_reused:
                            with self._lock:
                                self.session_reuse_rejections += 1
                            self._close_quietly(d_ssl)
                            d_ssl = None
                            self._send_line(
                                ctrl_ssl,
                                "522 SSL connection failed: session reuse required",
                            )
                            continue

                        target_dir = self._norm_virtual_path(cwd, arg) if arg.strip() else cwd
                        lines: list[str] = []
                        with self._lock:
                            for fpath, fbytes in sorted(self.uploaded_files.items()):
                                if posixpath.dirname(fpath) == target_dir:
                                    fname = posixpath.basename(fpath)
                                    if verb == "NLST":
                                        lines.append(fname)
                                    else:
                                        lines.append(
                                            f"-rw-r--r-- 1 bblp bblp {len(fbytes):10d} Jan 01 00:00 {fname}"
                                        )
                        listing_bytes = ("\r\n".join(lines) + ("\r\n" if lines else "")).encode("utf-8")
                        if listing_bytes:
                            d_ssl.sendall(listing_bytes)
                        self._close_quietly(d_ssl)
                        d_ssl = None
                        self._send_line(ctrl_ssl, "226 Directory send OK.")
                    except OSError:
                        self._send_line(ctrl_ssl, "425 Failed to establish data connection.")
                    finally:
                        self._close_quietly(d_ssl)
                        if d_ssl is None and d_raw is not None:
                            self._close_quietly(d_raw)
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                    continue

                if verb == "RETR":
                    if not prot_p:
                        self._send_line(
                            ctrl_ssl,
                            "521 Data connection cannot be opened with this PROT setting.",
                        )
                        continue
                    if pasv_listener is None:
                        self._send_line(ctrl_ssl, "425 Use PASV or EPSV first.")
                        continue
                    norm_path = self._norm_virtual_path(cwd, arg)
                    with self._lock:
                        file_bytes = self.uploaded_files.get(norm_path)
                    if file_bytes is None:
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                        self._send_line(ctrl_ssl, "550 Failed to open file.")
                        continue

                    self._send_line(
                        ctrl_ssl,
                        f"150 Opening BINARY mode data connection for {norm_path} ({len(file_bytes)} bytes).",
                    )
                    d_raw = None
                    d_ssl = None
                    try:
                        d_raw, _ = pasv_listener.accept()
                        d_raw.settimeout(10.0)
                        d_ssl = conn_ctx.wrap_socket(d_raw, server_side=True)
                        if self.require_session_reuse and not d_ssl.session_reused:
                            with self._lock:
                                self.session_reuse_rejections += 1
                            self._close_quietly(d_ssl)
                            d_ssl = None
                            self._send_line(
                                ctrl_ssl,
                                "522 SSL connection failed: session reuse required",
                            )
                            continue
                        d_ssl.sendall(file_bytes)
                        self._close_quietly(d_ssl)
                        d_ssl = None
                        self._send_line(ctrl_ssl, "226 Transfer complete.")
                    except OSError:
                        self._send_line(ctrl_ssl, "425 Failed to establish data connection.")
                    finally:
                        self._close_quietly(d_ssl)
                        if d_ssl is None and d_raw is not None:
                            self._close_quietly(d_raw)
                        self._unregister_socket(pasv_listener)
                        self._close_quietly(pasv_listener)
                        pasv_listener = None
                    continue

                self._send_line(ctrl_ssl, f"502 Command {verb} not implemented.")
        except OSError:
            pass
        finally:
            self._unregister_socket(pasv_listener)
            self._close_quietly(pasv_listener)
            self._unregister_socket(ctrl_ssl)
            self._unregister_socket(raw_ctrl)
            if ctrl_ssl is not None:
                self._close_quietly(ctrl_ssl)
            else:
                self._close_quietly(raw_ctrl)
