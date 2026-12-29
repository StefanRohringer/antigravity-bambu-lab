"""Zero-leak Fernet encrypted credential vault, printer profile store, and recursive output redactor."""

from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import re
import secrets
import stat
import threading
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - bare stdlib fallback
    Fernet = None  # type: ignore[assignment,misc]

    class InvalidToken(Exception):  # type: ignore[no-redef]
        """Placeholder when `cryptography` is not installed in bare stdlib Python."""

try:
    from pydantic import BaseModel as _PydanticBaseModel
except ImportError:  # pragma: no cover - bare stdlib fallback
    _PydanticBaseModel = None  # type: ignore[assignment,misc]

from .env_bootstrap import _clean_path_value, resolve_plugin_paths
from .models import (
    DEFAULT_PRINTER_ID,
    FORBIDDEN_RAW_SECRET_KEYS,
    REDACTED_PLACEHOLDER,
    BambuBaseModel,
    PrinterConfig,
    is_sensitive_secret_key,
    mask_serial,
)

_MODEL_BASE_TYPES: tuple[type, ...] = tuple(
    dict.fromkeys(t for t in (_PydanticBaseModel, BambuBaseModel) if isinstance(t, type))
)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]


class SecretStoreError(RuntimeError):
    """Raised on corrupt master key, tampered ciphertext, or unsafe symlinked secret storage."""


def _require_fernet() -> Any:
    if Fernet is None:
        raise SecretStoreError(
            "Encrypted secret vault requires the 'cryptography' package; "
            "run bambu_setup_environment(install_missing_python_deps=True) or provide credentials via environment variables."
        )
    return Fernet


_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

STANDARD_ENV_FALLBACKS: dict[str, str] = {
    "access_code": "BAMBU_LAN_ACCESS_CODE",
    "lan_access_code": "BAMBU_LAN_ACCESS_CODE",
    "bridge_token": "BAMBU_BRIDGE_TOKEN",
    "cloud_token": "BAMBU_CLOUD_TOKEN",
    "serial": "BAMBU_SERIAL",
}

RAW_SECRET_CONFIG_FIELDS: dict[str, str] = {
    "access_code": "access_code",
    "lan_access_code": "access_code",
    "bambu_lan_access_code": "access_code",
    "password": "access_code",
    "passwd": "access_code",
    "bridge_token": "bridge_token",
    "bambu_bridge_token": "bridge_token",
    "token": "bridge_token",
    "bearer_token": "bridge_token",
    "authorization": "bridge_token",
    "proxy-authorization": "bridge_token",
    "proxy_authorization": "bridge_token",
    "x-auth-token": "bridge_token",
    "x_auth_token": "bridge_token",
    "cloud_token": "cloud_token",
    "bambu_cloud_token": "cloud_token",
    "api_key": "api_key",
    "apikey": "api_key",
    "x-api-key": "api_key",
    "x_api_key": "api_key",
    "secret": "secret",
}

_CANONICAL_PRIMARY_SECRET_FIELDS: frozenset[str] = frozenset(
    {"access_code", "bridge_token", "cloud_token", "api_key", "secret"}
)

SENSITIVE_REDACT_DICT_KEYS: frozenset[str] = frozenset(
    {
        "access_code",
        "lan_access_code",
        "bridge_token",
        "cloud_token",
        "bambu_lan_access_code",
        "bambu_bridge_token",
        "bambu_cloud_token",
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "x-auth-token",
        "bearer_token",
        "token",
    }
)

_PRESERVED_NON_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "access_code_env",
        "bridge_token_env",
        "cloud_token_env",
        "has_access_code",
        "has_bridge_token",
        "has_cloud_token",
        "has_vaulted_access_code",
        "has_vaulted_bridge_token",
        "has_vaulted_cloud_token",
        "secret_configured",
    }
)

_NON_SECRET_WORDS: frozenset[str] = frozenset(
    {
        "true",
        "false",
        "null",
        "none",
        "[redacted]",
        "redacted",
        "[unconfigured]",
    }
)

_THREAD_LOCK = threading.RLock()
_LOCK_DEPTH = threading.local()


def normalize_secret_key(key: str) -> str:
    """Validate and canonicalize a secret key or printer_id, rejecting path traversal or control chars."""
    if not isinstance(key, str):
        raise ValueError("Secret key must be a string")
    stripped = key.strip()
    if not stripped or ".." in stripped or "/" in stripped or "\\" in stripped:
        raise ValueError(f"Invalid secret key {key!r}: path traversal or empty key prohibited")
    if not _SAFE_KEY_RE.fullmatch(stripped):
        raise ValueError(f"Invalid secret key {key!r}: must match {_SAFE_KEY_RE.pattern}")
    return stripped.lower()


@contextlib.contextmanager
def _lock_store(data_dir: Path) -> Iterator[None]:
    """Reentrant thread + POSIX flock guard over `${PLUGIN_DATA}/.secret_store.lock`."""
    with _THREAD_LOCK:
        depth = getattr(_LOCK_DEPTH, "count", 0)
        if depth > 0:
            _LOCK_DEPTH.count = depth + 1
            try:
                yield
            finally:
                _LOCK_DEPTH.count = depth
            return

        data_dir.mkdir(parents=True, exist_ok=True)
        lock_path = data_dir / ".secret_store.lock"
        if os.path.islink(lock_path):
            raise SecretStoreError(f"Refusing symlinked lock file: {lock_path}")

        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(lock_path), flags, 0o600)
        try:
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    os.fchmod(fd, 0o600)
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            _LOCK_DEPTH.count = 1
            try:
                yield
            finally:
                _LOCK_DEPTH.count = 0
                if fcntl is not None:
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _ensure_private_file_permissions(path: Path) -> None:
    """Reject symlinks and tighten owner-only 0600 permissions on POSIX."""
    if os.path.islink(path):
        raise SecretStoreError(f"Refusing symlinked secret file: {path}")
    if os.name != "nt" and path.exists():
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise SecretStoreError(f"Refusing symlinked secret file: {path}")
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.chmod(path, 0o600)


def _write_private_bytes(path: Path, payload: bytes, *, enforce_parent_0700: bool = False) -> None:
    """Atomically write `0600`-permissioned bytes via exclusive temp sibling + `os.replace`."""
    parent = path.parent
    if os.path.islink(parent):
        raise SecretStoreError(f"Refusing symlinked parent directory: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if enforce_parent_0700 and os.name != "nt":
        os.chmod(parent, 0o700)
    if os.path.islink(path):
        raise SecretStoreError(f"Refusing to overwrite symlinked file: {path}")

    tmp_name = f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    tmp_path = parent / tmp_name
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp_path), open_flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    finally:
        if tmp_path.exists() or os.path.islink(tmp_path):
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def _get_or_create_master_key(secrets_dir: Path) -> bytes:
    """Load or atomically initialize `${PLUGIN_DATA}/secrets/.master.key` (`0600`)."""
    fernet_cls = _require_fernet()
    if os.path.islink(secrets_dir):
        raise SecretStoreError(f"Refusing symlinked secrets_dir: {secrets_dir}")
    secrets_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(secrets_dir, 0o700)

    key_path = secrets_dir / ".master.key"
    if os.path.islink(key_path):
        raise SecretStoreError(f"Refusing symlinked master key: {key_path}")

    if not key_path.exists():
        tmp_path = secrets_dir / f"..master.key.tmp.{os.getpid()}.{secrets.token_hex(6)}"
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(tmp_path), open_flags, 0o600)
        try:
            generated = fernet_cls.generate_key() + b"\n"
            with os.fdopen(fd, "wb") as fh:
                fh.write(generated)
                fh.flush()
                os.fsync(fh.fileno())
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            try:
                os.link(tmp_path, key_path)
            except FileExistsError:
                pass
            except OSError as exc:
                if exc.errno in {
                    errno.EPERM,
                    getattr(errno, "EOPNOTSUPP", errno.EPERM),
                    getattr(errno, "ENOTSUP", errno.EPERM),
                    errno.EMLINK,
                    errno.ENOSYS,
                    errno.EXDEV,
                }:
                    if not key_path.exists():
                        os.replace(tmp_path, key_path)
                else:
                    raise
        finally:
            if tmp_path.exists() or os.path.islink(tmp_path):
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    _ensure_private_file_permissions(key_path)
    try:
        raw_key = key_path.read_bytes().strip()
        fernet_cls(raw_key)
    except Exception as exc:
        raise SecretStoreError(f"Corrupt or unreadable Fernet master key at {key_path}") from exc
    return raw_key


def store_secret(
    key: str,
    value: str,
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Encrypt and store `value` under `${PLUGIN_DATA}/secrets/<key>.enc` with `0600` permissions."""
    fernet_cls = _require_fernet()
    norm_key = normalize_secret_key(key)
    if not isinstance(value, str) or not value:
        raise ValueError("Secret value must be a non-empty string")

    paths = resolve_plugin_paths(data_dir, initialize=True, env=env)
    with _lock_store(paths.data_dir):
        master_key = _get_or_create_master_key(paths.secrets_dir)
        token = fernet_cls(master_key).encrypt(value.encode("utf-8"))
        sec_path = paths.secrets_dir / f"{norm_key}.enc"
        _write_private_bytes(sec_path, token, enforce_parent_0700=True)

    return {
        "stored": True,
        "key": norm_key,
        "path": str(sec_path),
        "backend": "fernet_0600",
    }


set_secret = store_secret


def delete_secret(
    key: str,
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Delete an encrypted secret from `${PLUGIN_DATA}/secrets/<key>.enc` if present."""
    norm_key = normalize_secret_key(key)
    paths = resolve_plugin_paths(data_dir, initialize=False, env=env)
    sec_path = paths.secrets_dir / f"{norm_key}.enc"
    if not paths.data_dir.exists():
        return False
    with _lock_store(paths.data_dir):
        if os.path.islink(sec_path):
            raise SecretStoreError(f"Refusing symlinked secret file: {sec_path}")
        if sec_path.is_file():
            sec_path.unlink()
            return True
    return False


def _read_raw_printers_store(printer_config_file: Path) -> dict[str, dict[str, Any]]:
    """Read raw printers dict from `${PLUGIN_DATA}/printers.json` without creating files."""
    if not printer_config_file.exists():
        return {}
    if os.path.islink(printer_config_file):
        raise SecretStoreError(f"Refusing symlinked printers.json: {printer_config_file}")
    _ensure_private_file_permissions(printer_config_file)
    try:
        raw = json.loads(printer_config_file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SecretStoreError(f"Corrupt printers.json at {printer_config_file}") from exc
    if isinstance(raw, dict):
        printers = raw.get("printers")
        if isinstance(printers, dict):
            return {str(k): dict(v) for k, v in printers.items() if isinstance(v, dict)}
    return {}


def _configured_env_var_for_key(norm_key: str, printer_config_file: Path) -> str | None:
    """Look up printer-specific custom `*_env` name in `printers.json` for `<printer_id>.<kind>`."""
    suffix_to_field = {
        "access_code": "access_code_env",
        "lan_access_code": "access_code_env",
        "bridge_token": "bridge_token_env",
        "cloud_token": "cloud_token_env",
    }
    printer_id = DEFAULT_PRINTER_ID
    suffix = norm_key
    if "." in norm_key:
        pid_part, suf_part = norm_key.rsplit(".", 1)
        if suf_part in suffix_to_field:
            printer_id = pid_part
            suffix = suf_part
    if suffix not in suffix_to_field:
        return None
    with contextlib.suppress(Exception):
        printers = _read_raw_printers_store(printer_config_file)
        entry = printers.get(printer_id)
        if isinstance(entry, dict):
            env_name = entry.get(suffix_to_field[suffix])
            if isinstance(env_name, str) and env_name.strip():
                return env_name.strip()
    return None


def get_secret(
    key: str,
    data_dir: str | Path | None = None,
    *,
    env_var: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Retrieve decrypted secret from `${PLUGIN_DATA}/secrets/` with environment-variable fallback."""
    norm_key = normalize_secret_key(key)
    eff_env: Mapping[str, str] = os.environ if env is None else env
    paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)

    if os.path.islink(paths.secrets_dir):
        raise SecretStoreError(f"Refusing symlinked secrets_dir: {paths.secrets_dir}")

    sec_path = paths.secrets_dir / f"{norm_key}.enc"
    if os.path.islink(sec_path):
        raise SecretStoreError(f"Refusing symlinked secret file: {sec_path}")

    if sec_path.is_file():
        fernet_cls = _require_fernet()
        with _lock_store(paths.data_dir):
            _ensure_private_file_permissions(sec_path)
            master_key = _get_or_create_master_key(paths.secrets_dir)
            try:
                plaintext_bytes = fernet_cls(master_key).decrypt(sec_path.read_bytes().strip())
                return plaintext_bytes.decode("utf-8")
            except InvalidToken as exc:
                raise SecretStoreError(f"Tampered or undecryptable secret ciphertext for {norm_key!r}") from exc
            except UnicodeDecodeError as exc:
                raise SecretStoreError(f"Invalid UTF-8 payload in secret {norm_key!r}") from exc

    # Environment variable fallback chain
    candidate_env_vars: list[str] = []
    if env_var and env_var.strip():
        candidate_env_vars.append(env_var.strip())

    cfg_env = _configured_env_var_for_key(norm_key, paths.printer_config_file)
    if cfg_env and cfg_env not in candidate_env_vars:
        candidate_env_vars.append(cfg_env)

    suffix = norm_key.rsplit(".", 1)[-1] if "." in norm_key else norm_key
    std_env = STANDARD_ENV_FALLBACKS.get(norm_key) or STANDARD_ENV_FALLBACKS.get(suffix)
    if std_env and std_env not in candidate_env_vars:
        candidate_env_vars.append(std_env)

    exact_upper = key.strip().upper()
    if exact_upper not in candidate_env_vars:
        candidate_env_vars.append(exact_upper)

    prefixed_upper = "BAMBU_SECRET_" + re.sub(r"[^A-Z0-9]+", "_", norm_key.upper()).strip("_")
    if prefixed_upper not in candidate_env_vars:
        candidate_env_vars.append(prefixed_upper)

    for cand in candidate_env_vars:
        raw_val = eff_env.get(cand)
        if isinstance(raw_val, str) and raw_val != "":
            return raw_val

    return None


def _classify_raw_secret_field(field_name: str) -> str | None:
    """Return vault suffix if `field_name` is a raw credential key that must be stripped & vaulted."""
    if not is_sensitive_secret_key(field_name):
        return None
    raw = field_name.strip().lower()
    norm = re.sub(r"[-\s]+", "_", raw)
    if raw in RAW_SECRET_CONFIG_FIELDS:
        return RAW_SECRET_CONFIG_FIELDS[raw]
    if norm in RAW_SECRET_CONFIG_FIELDS:
        return RAW_SECRET_CONFIG_FIELDS[norm]
    if norm.endswith(("_access_code", "_passwd")):
        return "access_code"
    if norm.endswith(("_apikey", "_api_key")):
        return "api_key"
    safe_suffix = re.sub(r"[^a-z0-9_.-]+", "_", norm).strip("._-")
    return safe_suffix[:64] if safe_suffix else "secret"


def _collect_nested_sensitive_strings(node: Any, out: list[str], seen: set[int]) -> None:
    """Harvest plaintext string values under nested sensitive keys before redacting config dicts."""
    if node is None or isinstance(node, (str, bytes, bytearray, bool, int, float)):
        return
    obj_id = id(node)
    if obj_id in seen:
        return
    seen.add(obj_id)
    try:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if isinstance(k, str) and is_sensitive_secret_key(k):
                    if isinstance(v, str):
                        cleaned = v.strip()
                        if cleaned and cleaned != REDACTED_PLACEHOLDER:
                            out.append(v)
                    else:
                        _collect_nested_sensitive_strings(v, out, seen)
                else:
                    _collect_nested_sensitive_strings(v, out, seen)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for item in node:
                _collect_nested_sensitive_strings(item, out, seen)
    finally:
        seen.discard(obj_id)


def save_printer_config(
    config: Mapping[str, Any] | Any = None,
    *,
    data_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Persist safe printer profile to `${PLUGIN_DATA}/printers.json` (`0600`), routing raw secrets to Fernet vault."""
    merged: dict[str, Any] = {}
    if _MODEL_BASE_TYPES and isinstance(config, _MODEL_BASE_TYPES):
        merged.update(config.model_dump())
    elif isinstance(config, Mapping):
        merged.update(config)
    elif config is not None:
        raise TypeError(f"Unsupported printer config type: {type(config)!r}")
    merged.update(kwargs)

    printer_id = normalize_secret_key(str(merged.get("printer_id") or DEFAULT_PRINTER_ID))
    merged["printer_id"] = printer_id

    paths = resolve_plugin_paths(data_dir, initialize=True, env=env)

    # Extract and vault any raw secret fields BEFORE validating or touching printers.json
    extracted_secrets: list[tuple[bool, str, str]] = []
    newly_vaulted_secrets: list[str] = []
    for k in list(merged.keys()):
        raw_k = str(k)
        vault_suffix = _classify_raw_secret_field(raw_k)
        if vault_suffix is not None:
            raw_val = merged.pop(k)
            if isinstance(raw_val, str):
                cleaned = raw_val.strip()
                if cleaned and cleaned != REDACTED_PLACEHOLDER:
                    is_primary = raw_k.strip().lower() in _CANONICAL_PRIMARY_SECRET_FIELDS
                    extracted_secrets.append((is_primary, vault_suffix, raw_val))
                    newly_vaulted_secrets.append(raw_val)

    # Also harvest any plaintext secrets inside nested extra dicts so value-based redaction scrubs every occurrence
    _collect_nested_sensitive_strings(merged, newly_vaulted_secrets, set())

    # Store alias fields first, canonical primary fields second so explicit primary keys win on collision
    extracted_secrets.sort(key=lambda item: 1 if item[0] else 0)

    raw_serial = merged.get("serial")
    clean_serial: str | None = None
    if isinstance(raw_serial, str) and raw_serial.strip():
        s_strip = raw_serial.strip()
        if "*" not in s_strip and not (s_strip.startswith("[") and s_strip.endswith("]")):
            clean_serial = s_strip

    with _lock_store(paths.data_dir):
        for _, vault_suffix, secret_val in extracted_secrets:
            store_secret(f"{printer_id}.{vault_suffix}", secret_val, data_dir=paths.data_dir, env=env)

        if clean_serial is not None:
            store_secret(f"{printer_id}.serial", clean_serial, data_dir=paths.data_dir, env=env)

        printers = _read_raw_printers_store(paths.printer_config_file)
        prior = printers.get(printer_id, {})

        # Preserve prior masked serial if caller didn't supply a new serial
        prior_masked_serial = prior.get("serial_masked") if isinstance(prior, dict) else None

        validated = PrinterConfig(**merged)
        validated.has_vaulted_access_code = (paths.secrets_dir / f"{printer_id}.access_code.enc").is_file()
        validated.has_vaulted_bridge_token = (paths.secrets_dir / f"{printer_id}.bridge_token.enc").is_file()
        validated.has_vaulted_cloud_token = (paths.secrets_dir / f"{printer_id}.cloud_token.enc").is_file()

        stored_entry = validated.to_redacted_dict()
        if clean_serial is not None:
            stored_entry["serial_masked"] = mask_serial(clean_serial)
        elif isinstance(raw_serial, str) and raw_serial.strip():
            stored_entry["serial_masked"] = mask_serial(raw_serial)
        elif isinstance(prior_masked_serial, str) and prior_masked_serial:
            stored_entry["serial_masked"] = prior_masked_serial

        # Hard invariant: zero raw credential fields, nested secrets, or plaintext serial in printers.json
        stored_entry.pop("serial", None)
        for key_check in list(stored_entry.keys()):
            if _classify_raw_secret_field(key_check) is not None:
                stored_entry.pop(key_check, None)

        stored_entry = redact_secrets(
            stored_entry,
            known_secrets=newly_vaulted_secrets,
            data_dir=paths.data_dir,
            env=env,
        )

        for key_check in list(stored_entry.keys()):
            if _classify_raw_secret_field(key_check) is not None:
                raise SecretStoreError(f"Refusing to persist raw secret key {key_check!r} to printers.json")

        printers[printer_id] = stored_entry
        payload_bytes = (json.dumps({"version": 1, "printers": printers}, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        )
        _write_private_bytes(paths.printer_config_file, payload_bytes)

    loaded = load_printer_config(printer_id, data_dir=paths.data_dir, env=env)
    assert loaded is not None
    return loaded


def load_printer_config(
    printer_id: str = DEFAULT_PRINTER_ID,
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    include_serial: bool = False,
) -> dict[str, Any] | None:
    """Load redacted printer configuration from `${PLUGIN_DATA}/printers.json`."""
    norm_id = normalize_secret_key(printer_id)
    eff_env: Mapping[str, str] = os.environ if env is None else env
    paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)

    printers = _read_raw_printers_store(paths.printer_config_file)
    entry = printers.get(norm_id)
    if entry is None:
        return None

    out = dict(entry)
    legacy_serial = out.pop("serial", None)
    for k in list(out.keys()):
        if _classify_raw_secret_field(k) is not None:
            out.pop(k, None)

    vault_serial = get_secret(f"{norm_id}.serial", data_dir=paths.data_dir, env=eff_env)
    effective_serial = vault_serial or (legacy_serial if isinstance(legacy_serial, str) else None)

    if effective_serial:
        out["serial_masked"] = mask_serial(effective_serial)
    else:
        out["serial_masked"] = mask_serial(out.get("serial_masked"))

    out["has_vaulted_access_code"] = (paths.secrets_dir / f"{norm_id}.access_code.enc").is_file()
    out["has_vaulted_bridge_token"] = (paths.secrets_dir / f"{norm_id}.bridge_token.enc").is_file()
    out["has_vaulted_cloud_token"] = (paths.secrets_dir / f"{norm_id}.cloud_token.enc").is_file()

    access_env = str(out.get("access_code_env") or "BAMBU_LAN_ACCESS_CODE")
    bridge_env = str(out.get("bridge_token_env") or "BAMBU_BRIDGE_TOKEN")
    cloud_env = str(out.get("cloud_token_env") or "BAMBU_CLOUD_TOKEN")

    out["has_access_code"] = bool(
        get_secret(f"{norm_id}.access_code", data_dir=paths.data_dir, env_var=access_env, env=eff_env)
    )
    out["has_bridge_token"] = bool(
        get_secret(f"{norm_id}.bridge_token", data_dir=paths.data_dir, env_var=bridge_env, env=eff_env)
    )
    out["has_cloud_token"] = bool(
        get_secret(f"{norm_id}.cloud_token", data_dir=paths.data_dir, env_var=cloud_env, env=eff_env)
    )

    out = redact_secrets(out, data_dir=paths.data_dir, env=eff_env)
    if include_serial:
        out["serial"] = effective_serial
    return out


def list_printer_configs(
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return all configured printer profiles (`default` first, then alphabetical), strictly redacted."""
    eff_env: Mapping[str, str] = os.environ if env is None else env
    paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)
    printers = _read_raw_printers_store(paths.printer_config_file)
    if not printers:
        return []

    ordered_ids = sorted(printers.keys(), key=lambda pid: (0 if pid == DEFAULT_PRINTER_ID else 1, pid))
    results: list[dict[str, Any]] = []
    for pid in ordered_ids:
        cfg = load_printer_config(pid, data_dir=paths.data_dir, env=eff_env)
        if cfg is not None:
            results.append(cfg)
    return results


def get_printer_credentials(
    printer_id: str = DEFAULT_PRINTER_ID,
    data_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, str | None]:
    """Internal helper for M4 transports resolving runtime credentials from vault or configured env vars."""
    norm_id = normalize_secret_key(printer_id)
    eff_env: Mapping[str, str] = os.environ if env is None else env
    paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)

    cfg = load_printer_config(norm_id, data_dir=paths.data_dir, env=eff_env, include_serial=True) or {}
    access_env = str(cfg.get("access_code_env") or "BAMBU_LAN_ACCESS_CODE")
    bridge_env = str(cfg.get("bridge_token_env") or "BAMBU_BRIDGE_TOKEN")
    cloud_env = str(cfg.get("cloud_token_env") or "BAMBU_CLOUD_TOKEN")

    serial_val = cfg.get("serial")
    if not serial_val:
        serial_val = (
            get_secret(f"{norm_id}.serial", data_dir=paths.data_dir, env=eff_env)
            or eff_env.get("BAMBU_SERIAL")
            or eff_env.get("BAMBU_PRINTER_SERIAL")
        )

    return {
        "serial": serial_val if isinstance(serial_val, str) and serial_val else None,
        "access_code": get_secret(
            f"{norm_id}.access_code",
            data_dir=paths.data_dir,
            env_var=access_env,
            env=eff_env,
        ),
        "bridge_token": get_secret(
            f"{norm_id}.bridge_token",
            data_dir=paths.data_dir,
            env_var=bridge_env,
            env=eff_env,
        ),
        "cloud_token": get_secret(
            f"{norm_id}.cloud_token",
            data_dir=paths.data_dir,
            env_var=cloud_env,
            env=eff_env,
        ),
    }


def _extract_explicit_secret_strings(known_secrets: Any) -> list[str]:
    """Normalize `known_secrets` into a list of strings without ever iterating a `str`/`bytes` char-by-char."""
    if known_secrets is None:
        return []
    if isinstance(known_secrets, str):
        return [known_secrets]
    if isinstance(known_secrets, (bytes, bytearray)):
        decoded = bytes(known_secrets).decode("utf-8", errors="ignore")
        return [decoded] if decoded else []
    if isinstance(known_secrets, Mapping):
        items: Iterable[Any] = known_secrets.values()
    elif isinstance(known_secrets, Iterable):
        items = known_secrets
    else:
        return []

    collected: list[str] = []
    for item in items:
        if isinstance(item, str):
            collected.append(item)
        elif isinstance(item, (bytes, bytearray)):
            decoded = bytes(item).decode("utf-8", errors="ignore")
            if decoded:
                collected.append(decoded)
    return collected


def _collect_redaction_tokens(
    known_secrets: Any,
    *,
    replacement: str,
    data_dir: str | Path | None,
    env: Mapping[str, str] | None,
) -> list[str]:
    """Collect deduplicated secret tokens (and URL/Base64/`bblp:` forms) sorted longest-first."""
    eff_env: Mapping[str, str] = os.environ if env is None else env
    tokens: set[str] = set()

    def _register_candidate(raw_secret: str, *, min_len: int, is_serial: bool = False) -> None:
        if not isinstance(raw_secret, str):
            return
        stripped = raw_secret.strip()
        if len(stripped) < min_len:
            return
        if stripped == replacement or stripped.lower() in _NON_SECRET_WORDS:
            return
        tokens.add(stripped)
        if len(raw_secret) >= min_len and raw_secret != stripped:
            tokens.add(raw_secret)
        if not is_serial and len(stripped) >= 6:
            url_enc = urllib.parse.quote(stripped, safe="")
            if len(url_enc) >= 6:
                tokens.add(url_enc)
            b64_raw = base64.b64encode(stripped.encode("utf-8")).decode("ascii")
            if len(b64_raw) >= 6:
                tokens.add(b64_raw)
            b64_bblp = base64.b64encode(f"bblp:{stripped}".encode("utf-8")).decode("ascii")
            tokens.add(b64_bblp)

    # 1. Explicit caller-supplied secrets (allowed down to len >= 2)
    for item in _extract_explicit_secret_strings(known_secrets):
        _register_candidate(item, min_len=2)

    # 2. Standard environment variables (min_len >= 4)
    env_var_names: set[str] = {
        "BAMBU_LAN_ACCESS_CODE",
        "BAMBU_BRIDGE_TOKEN",
        "BAMBU_CLOUD_TOKEN",
    }

    # 3. Vault secrets & custom *_env vars (never create directories during redaction!)
    with contextlib.suppress(Exception):
        paths = resolve_plugin_paths(data_dir, initialize=False, env=eff_env)
        if paths.data_dir.is_dir() and not os.path.islink(paths.data_dir):
            if paths.printer_config_file.is_file() and not os.path.islink(paths.printer_config_file):
                printers = _read_raw_printers_store(paths.printer_config_file)
                for p_cfg in printers.values():
                    for env_field in ("access_code_env", "bridge_token_env", "cloud_token_env"):
                        ev = p_cfg.get(env_field)
                        if isinstance(ev, str) and ev.strip():
                            env_var_names.add(ev.strip())

            if (
                Fernet is not None
                and paths.secrets_dir.is_dir()
                and not os.path.islink(paths.secrets_dir)
            ):
                key_file = paths.secrets_dir / ".master.key"
                if key_file.is_file() and not os.path.islink(key_file):
                    fernet = Fernet(key_file.read_bytes().strip())
                    for enc_file in paths.secrets_dir.glob("*.enc"):
                        if os.path.islink(enc_file):
                            continue
                        with contextlib.suppress(Exception):
                            dec = fernet.decrypt(enc_file.read_bytes().strip()).decode("utf-8")
                            is_serial = enc_file.stem.endswith(".serial")
                            if not is_serial:
                                _register_candidate(dec, min_len=4)

    for ev_name in env_var_names:
        ev_val = eff_env.get(ev_name)
        if isinstance(ev_val, str) and ev_val:
            _register_candidate(ev_val, min_len=4)

    return sorted(tokens, key=len, reverse=True)


def redact_secrets(
    obj: Any,
    known_secrets: Any = None,
    *,
    replacement: str = REDACTED_PLACEHOLDER,
    data_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Any:
    """Recursively scrub secret values and sensitive credential keys across Python/Pydantic structures."""
    sorted_tokens = _collect_redaction_tokens(
        known_secrets,
        replacement=replacement,
        data_dir=data_dir,
        env=env,
    )

    if sorted_tokens:
        # Place `replacement` first in alternation so existing `[REDACTED]` spans are preserved atomically
        pattern = re.compile("|".join([re.escape(replacement), *(re.escape(t) for t in sorted_tokens)]))
    else:
        pattern = None

    def _scrub_str(text: str) -> str:
        if pattern is None or not text:
            return text
        return pattern.sub(replacement, text)

    def _walk(node: Any, active_ids: set[int]) -> Any:
        if node is None or isinstance(node, (bool, int, float)):
            return node

        if isinstance(node, str):
            return _scrub_str(node)

        if isinstance(node, (bytes, bytearray)):
            decoded = bytes(node).decode("utf-8", errors="surrogateescape")
            scrubbed = _scrub_str(decoded).encode("utf-8", errors="surrogateescape")
            return bytearray(scrubbed) if isinstance(node, bytearray) else scrubbed

        obj_id = id(node)
        if obj_id in active_ids:
            return "[CIRCULAR]"

        if _MODEL_BASE_TYPES and isinstance(node, _MODEL_BASE_TYPES):
            active_ids.add(obj_id)
            try:
                dumped = node.to_dict() if hasattr(node, "to_dict") else node.model_dump(mode="json")
                walked_dict = _walk(dumped, active_ids)
                try:
                    return type(node).model_validate(walked_dict)
                except Exception:
                    return walked_dict
            finally:
                active_ids.discard(obj_id)

        if isinstance(node, Mapping):
            active_ids.add(obj_id)
            try:
                out_dict: dict[Any, Any] = {}
                for k, v in node.items():
                    clean_k = _scrub_str(k) if isinstance(k, str) else _walk(k, active_ids)
                    if isinstance(k, str) and (
                        is_sensitive_secret_key(k)
                        or (
                            k.strip().lower() in SENSITIVE_REDACT_DICT_KEYS
                            and k.strip().lower() not in _PRESERVED_NON_SECRET_KEYS
                            and not k.strip().lower().endswith("_env")
                        )
                    ):
                        out_dict[clean_k] = replacement if v not in (None, "") else v
                        continue
                    out_dict[clean_k] = _walk(v, active_ids)
                return out_dict
            finally:
                active_ids.discard(obj_id)

        if isinstance(node, list):
            active_ids.add(obj_id)
            try:
                return [_walk(x, active_ids) for x in node]
            finally:
                active_ids.discard(obj_id)

        if isinstance(node, tuple):
            active_ids.add(obj_id)
            try:
                items = (_walk(x, active_ids) for x in node)
                if hasattr(node, "_fields"):
                    return type(node)(*items)
                return tuple(items)
            finally:
                active_ids.discard(obj_id)

        if isinstance(node, set):
            active_ids.add(obj_id)
            try:
                return {_walk(x, active_ids) for x in node}
            finally:
                active_ids.discard(obj_id)

        if isinstance(node, frozenset):
            active_ids.add(obj_id)
            try:
                return frozenset(_walk(x, active_ids) for x in node)
            finally:
                active_ids.discard(obj_id)

        return node

    return _walk(obj, set())


__all__ = [
    "RAW_SECRET_CONFIG_FIELDS",
    "SENSITIVE_REDACT_DICT_KEYS",
    "STANDARD_ENV_FALLBACKS",
    "SecretStoreError",
    "delete_secret",
    "get_printer_credentials",
    "get_secret",
    "list_printer_configs",
    "load_printer_config",
    "mask_serial",
    "normalize_secret_key",
    "redact_secrets",
    "save_printer_config",
    "set_secret",
    "store_secret",
]
