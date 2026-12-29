"""Zero-restart, zero-chat-leak local desktop password prompt & localhost one-time pairing vault.

Solves two fundamental local Antigravity Desktop App constraints:
1. Long-lived MCP `stdio` child processes inherit a frozen `os.environ` at startup and never see new
   `<credential-card>` secrets without restarting the entire Antigravity App.
2. Re-emitting `<credential-card>` for an existing key (e.g. `BAMBU_LAN_ACCESS_CODE`) collides when
   rotating the 8-character LAN Access Code on the Bambu printer touchscreen.

By prompting via a native local OS masked password dialog (`osascript` on macOS, `zenity` / `kdialog` /
`tkinter` on Linux, or an ephemeral `127.0.0.1` one-time browser form) inside the running MCP server,
the entered code is encrypted directly into `${PLUGIN_DATA}/secrets/<printer_id>.access_code.enc` (`0600`
Fernet) — active in 0 ms in the live session with zero chat plaintext and zero App restart.
"""

from __future__ import annotations

import contextlib
import html
import http.server
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.parse
from collections.abc import Mapping
from typing import Any

from ..env_bootstrap import resolve_plugin_paths
from ..models import DEFAULT_PRINTER_ID
from ..secret_store import load_printer_config, normalize_secret_key, store_secret

_TK_DIALOG_SNIPPET = r"""
import os, sys
import tkinter as tk

title = os.environ.get("BAMBU_DLG_TITLE", "3D Print Studio for Bambu Lab")
msg = os.environ.get("BAMBU_DLG_MSG", "Enter 8-character Bambu Lab LAN Access Code:")

root = tk.Tk()
root.title(title)
root.resizable(False, False)
root.configure(bg="#111820", padx=18, pady=16)
try:
    root.attributes("-topmost", True)
except Exception:
    pass

lbl = tk.Label(root, text=msg, fg="#E2E8F0", bg="#111820", justify="left", font=("Sans", 10))
lbl.pack(anchor="w", pady=(0, 10))

val_holder = {"code": ""}
entry = tk.Entry(root, show="•", width=32, font=("Monospace", 12), bg="#1E293B", fg="#F8FAFC", insertbackground="#00AE42")
entry.pack(fill="x", pady=(0, 12))
entry.focus_set()

def on_ok(event=None):
    val_holder["code"] = entry.get().strip()
    root.destroy()

def on_cancel(event=None):
    val_holder["code"] = ""
    root.destroy()

btn_frame = tk.Frame(root, bg="#111820")
btn_frame.pack(fill="x")
tk.Button(btn_frame, text="Cancel", command=on_cancel, bg="#334155", fg="#F8FAFC", relief="flat", padx=12, pady=5).pack(side="right", padx=(8, 0))
tk.Button(btn_frame, text="Save Encrypted (0600)", command=on_ok, bg="#00AE42", fg="#FFFFFF", relief="flat", padx=12, pady=5).pack(side="right")

root.bind("<Return>", on_ok)
root.bind("<Escape>", on_cancel)
root.mainloop()

if val_holder["code"]:
    sys.stdout.write(val_holder["code"] + "\n")
    sys.stdout.flush()
    sys.exit(0)
sys.exit(1)
"""


def resolve_env_access_code(
    preferred_env_var: str = "BAMBU_LAN_ACCESS_CODE",
    env: Mapping[str, str] | None = None,
    *,
    include_wildcard_scan: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve LAN Access Code from `preferred_env_var` with clean fallback to `BAMBU_LAN_ACCESS_CODE`."""
    eff_env: Mapping[str, str] = os.environ if env is None else env
    pref = (preferred_env_var or "BAMBU_LAN_ACCESS_CODE").strip()

    if pref in eff_env:
        raw_pref = eff_env.get(pref, "")
        if isinstance(raw_pref, str) and raw_pref.strip():
            return raw_pref.strip(), pref
        # If preferred var is explicitly set to "" in env (e.g. test clearing BAMBU_LAN_ACCESS_CODE=""),
        # only fall back if `pref` was a non-default custom key and BAMBU_LAN_ACCESS_CODE is non-empty.
        if pref == "BAMBU_LAN_ACCESS_CODE" and not include_wildcard_scan:
            return None, None

    if pref != "BAMBU_LAN_ACCESS_CODE":
        std_val = eff_env.get("BAMBU_LAN_ACCESS_CODE", "")
        if isinstance(std_val, str) and std_val.strip():
            return std_val.strip(), "BAMBU_LAN_ACCESS_CODE"

    if include_wildcard_scan:
        for k, v in eff_env.items():
            ku = str(k).upper()
            if ku.startswith("BAMBU_") and ku.endswith("_ACCESS_CODE") and isinstance(v, str) and v.strip():
                return v.strip(), str(k)

    return None, None


def sync_env_secrets_to_vault(
    *,
    printer_id: str = DEFAULT_PRINTER_ID,
    data_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Vault any Bambu credentials present in `env` directly into `${PLUGIN_DATA}/secrets/*.enc` (`0600`).

    Allows a `run_command` subprocess or terminal shell to push newly added environment secrets into the
    shared encrypted vault so an already-running MCP `stdio` server sees them immediately without restart.
    """
    norm_pid = normalize_secret_key(printer_id)
    eff_env: Mapping[str, str] = os.environ if env is None else env
    paths = resolve_plugin_paths(data_dir, initialize=True, env=eff_env)
    cfg = load_printer_config(norm_pid, data_dir=paths.data_dir, env=eff_env) or {}

    pref_ac_env = str(cfg.get("access_code_env") or "BAMBU_LAN_ACCESS_CODE")
    pref_bt_env = str(cfg.get("bridge_token_env") or "BAMBU_BRIDGE_TOKEN")

    synced: list[str] = []
    ac_val, ac_src = resolve_env_access_code(pref_ac_env, eff_env, include_wildcard_scan=True)
    if ac_val:
        store_secret(f"{norm_pid}.access_code", ac_val, data_dir=paths.data_dir, env=eff_env)
        synced.append(f"access_code (from {ac_src})")

    bt_val = eff_env.get(pref_bt_env, "").strip() or eff_env.get("BAMBU_BRIDGE_TOKEN", "").strip()
    if bt_val:
        store_secret(f"{norm_pid}.bridge_token", bt_val, data_dir=paths.data_dir, env=eff_env)
        synced.append("bridge_token")

    has_vaulted_ac = (paths.secrets_dir / f"{norm_pid}.access_code.enc").is_file()
    return {
        "printer_id": norm_pid,
        "data_dir": str(paths.data_dir),
        "synced_fields": synced,
        "has_vaulted_access_code": has_vaulted_ac,
    }


def _has_local_gui_session(eff_env: Mapping[str, str]) -> bool:
    if sys.platform == "darwin":
        return True
    return bool(eff_env.get("DISPLAY", "").strip() or eff_env.get("WAYLAND_DISPLAY", "").strip())


def run_localhost_ephemeral_pairing_vault(
    *,
    printer_model: str = "Bambu Lab P2S",
    printer_ip: str | None = None,
    timeout_seconds: float = 120.0,
    open_browser: bool = True,
    env: Mapping[str, str] | None = None,
    url_callback: Any | None = None,
) -> tuple[str | None, str]:
    """Start a single-use `127.0.0.1` loopback pairing form, optionally launch the user's browser, and return `(code, method)`."""
    eff_env = dict(os.environ if env is None else env)
    token = secrets.token_urlsafe(24)
    route_path = f"/pair/{token}"
    received: dict[str, str | None] = {"code": None}
    done_event = threading.Event()

    safe_model = html.escape(printer_model or "Bambu Lab P2S")
    safe_ip = html.escape(printer_ip or "Wi-Fi / LAN")

    page_html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>3D Print Studio for Bambu Lab — Local Access Code Vault</title>
<style>
  body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:#0f172a; color:#f8fafc; display:flex; min-height:100vh; align-items:center; justify-content:center; }}
  .card {{ background:#1e293b; border:1px solid #334155; border-radius:14px; padding:24px 28px; max-width:440px; width:92%; box-shadow:0 20px 40px rgba(0,0,0,.45); }}
  .badge {{ display:inline-block; background:#052e16; color:#4ade80; border:1px solid #166534; font-size:12px; font-weight:600; padding:3px 9px; border-radius:999px; margin-bottom:10px; }}
  h1 {{ font-size:18px; margin:0 0 6px; }}
  p {{ font-size:13px; color:#94a3b8; line-height:1.45; margin:0 0 16px; }}
  input[type=password] {{ width:100%; box-sizing:border-box; padding:11px 12px; border-radius:8px; border:1px solid #475569; background:#0f172a; color:#f8fafc; font-family:ui-monospace,monospace; font-size:16px; letter-spacing:2px; margin-bottom:14px; }}
  button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#00ae42; color:#fff; font-weight:600; font-size:14px; cursor:pointer; }}
  button:hover {{ background:#00993a; }}
</style>
</head>
<body>
  <form class="card" method="POST" action="{route_path}" autocomplete="off">
    <span class="badge">127.0.0.1 LOOPBACK · 0600 FERNET VAULT</span>
    <h1>{safe_model} ({safe_ip})</h1>
    <p>Enter your 8-character Bambu LAN Access Code from the printer touchscreen (<b>Settings &rarr; LAN Only</b>).<br>
    <i>8-stelligen Bambu-Zugangscode eingeben — sofort aktiv im laufenden Antigravity-Chat ohne App-Neustart!</i></p>
    <input type="hidden" name="csrf" value="{token}">
    <input type="password" name="access_code" placeholder="••••••••" minlength="4" maxlength="32" autofocus required autocomplete="new-password">
    <button type="submit">Save Encrypted &amp; Connect / Verschlüsselt speichern</button>
  </form>
</body>
</html>"""

    ok_html = """<!doctype html><html><head><meta charset="utf-8"><title>Saved</title>
<style>body{margin:0;font-family:system-ui,sans-serif;background:#0f172a;color:#4ade80;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center}
.box{background:#1e293b;border:1px solid #166534;border-radius:14px;padding:26px 30px;max-width:420px}p{color:#cbd5e1;font-size:14px}</style></head>
<body><div class="box"><h2>&#10003; Access Code Encrypted (0600)</h2>
<p>Active immediately in your running Antigravity chat (zero restart needed). You can close this tab.<br>
<i>Sofort aktiv im laufenden Chat — dieses Fenster kann geschlossen werden.</i></p></div></body></html>"""

    class _PairingHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: ARG002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != route_path:
                self.send_error(404)
                return
            body = page_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != route_path:
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            if length <= 0 or length > 4096:
                self.send_error(400)
                return
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            form = urllib.parse.parse_qs(raw, keep_blank_values=False)
            csrf_val = (form.get("csrf") or [""])[0]
            code_val = (form.get("access_code") or [""])[0].strip()
            if not secrets.compare_digest(csrf_val, token) or not code_val:
                self.send_error(403)
                return
            received["code"] = code_val
            body = ok_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done_event.set()

    srv = http.server.HTTPServer(("127.0.0.1", 0), _PairingHandler)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}{route_path}"
    if callable(url_callback):
        url_callback(url)

    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        if open_browser:
            opener = "open" if sys.platform == "darwin" else shutil.which("xdg-open", path=eff_env.get("PATH"))
            if opener:
                with contextlib.suppress(Exception):
                    subprocess.Popen(
                        [opener, url],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        env=eff_env,
                    )
        done_event.wait(timeout=max(1.0, float(timeout_seconds)))
    finally:
        with contextlib.suppress(Exception):
            srv.shutdown()
            srv.server_close()
        thread.join(timeout=2.0)

    if received["code"]:
        return received["code"], "localhost_browser_vault"
    return None, "localhost_pairing_timeout"


def prompt_local_access_code_dialog(
    *,
    printer_model: str = "Bambu Lab P2S",
    printer_ip: str | None = None,
    timeout_seconds: float = 120.0,
    env: Mapping[str, str] | None = None,
    open_browser_fallback: bool = True,
) -> tuple[str | None, str]:
    """Prompt the local desktop user for their 8-character Bambu LAN Access Code via masked OS dialog."""
    eff_env = dict(os.environ if env is None else env)
    eff_env["PYTHONDONTWRITEBYTECODE"] = "1"
    search_path = eff_env.get("PATH", "")

    ip_label = f" · {printer_ip}" if printer_ip else ""
    dlg_title = "3D Print Studio for Bambu Lab — WLAN Access Code"
    dlg_msg = (
        f"{printer_model}{ip_label}\n"
        "Enter 8-character LAN Access Code from printer touchscreen (Settings -> LAN Only):\n"
        "8-stelligen Zugangscode eingeben (wird lokal 0600-verschlüsselt, kein App-Neustart nötig):"
    )
    dlg_env = {**eff_env, "BAMBU_DLG_TITLE": dlg_title, "BAMBU_DLG_MSG": dlg_msg}
    forced_backend = eff_env.get("BAMBU_DIALOG_BACKEND", "").strip().lower()
    timeout_int = max(2, int(timeout_seconds))

    if not _has_local_gui_session(eff_env) and not forced_backend:
        return None, "no_local_gui_display"

    # 1. macOS native AppleScript hidden-answer dialog
    osascript_bin = shutil.which("osascript", path=search_path)
    if osascript_bin and (sys.platform == "darwin" or forced_backend == "osascript"):
        apple_script = (
            'set t to system attribute "BAMBU_DLG_TITLE"\n'
            'set m to system attribute "BAMBU_DLG_MSG"\n'
            'text returned of (display dialog m default answer "" with hidden answer with title t '
            'buttons {"Cancel", "Save Encrypted"} default button "Save Encrypted")'
        )
        with contextlib.suppress(Exception):
            p = subprocess.run(
                [osascript_bin, "-e", apple_script],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=dlg_env,
            )
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip(), "macos_osascript_dialog"
            if forced_backend == "osascript":
                return None, "dialog_cancelled"

    # 2. Linux GNOME / Ubuntu Desktop zenity masked entry dialog
    zenity_bin = shutil.which("zenity", path=search_path)
    if zenity_bin and forced_backend in ("", "zenity"):
        with contextlib.suppress(Exception):
            p = subprocess.run(
                [
                    zenity_bin,
                    "--entry",
                    "--hide-text",
                    f"--title={dlg_title}",
                    f"--text={dlg_msg}",
                    f"--timeout={timeout_int}",
                ],
                capture_output=True,
                text=True,
                timeout=timeout_seconds + 3.0,
                check=False,
                env=dlg_env,
            )
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip(), "linux_zenity_dialog"
            if p.returncode in (1, 5):
                return None, "dialog_cancelled_or_timeout"

    # 3. Linux KDE kdialog masked password dialog
    kdialog_bin = shutil.which("kdialog", path=search_path)
    if kdialog_bin and forced_backend in ("", "kdialog"):
        with contextlib.suppress(Exception):
            p = subprocess.run(
                [kdialog_bin, "--title", dlg_title, "--password", dlg_msg],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=dlg_env,
            )
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip(), "linux_kdialog"
            if p.returncode != 0 and forced_backend == "kdialog":
                return None, "dialog_cancelled"

    # 4. Cross-platform Python tkinter masked entry dialog
    if forced_backend in ("", "tkinter"):
        with contextlib.suppress(Exception):
            tk_probe = subprocess.run(
                [sys.executable, "-B", "-c", "import tkinter"],
                capture_output=True,
                timeout=5,
                check=False,
                env=dlg_env,
            )
            if tk_probe.returncode == 0:
                p = subprocess.run(
                    [sys.executable, "-B", "-c", _TK_DIALOG_SNIPPET],
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                    env=dlg_env,
                )
                if p.returncode == 0 and p.stdout.strip():
                    return p.stdout.strip(), "python_tkinter_dialog"
                if p.returncode == 1:
                    return None, "dialog_cancelled"

    # 5. Universal 127.0.0.1 ephemeral browser pairing fallback
    if open_browser_fallback and (forced_backend in ("", "browser")):
        return run_localhost_ephemeral_pairing_vault(
            printer_model=printer_model,
            printer_ip=printer_ip,
            timeout_seconds=timeout_seconds,
            open_browser=True,
            env=dlg_env,
        )

    return None, "no_dialog_backend_available"
