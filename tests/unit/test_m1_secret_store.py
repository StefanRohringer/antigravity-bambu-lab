"""Unit tests for M1 zero-leak Fernet credential vault, printer profile store, and recursive redactor."""

from __future__ import annotations

import base64
import os
import stat
import urllib.parse
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest

from bambu_runtime.models import PrintJobResult
from bambu_runtime.secret_store import (
    SecretStoreError,
    delete_secret,
    get_printer_credentials,
    get_secret,
    list_printer_configs,
    load_printer_config,
    normalize_secret_key,
    redact_secrets,
    save_printer_config,
    set_secret,
    store_secret,
)


def test_fernet_vault_roundtrip_permissions_and_tamper_detection(tmp_path: Path) -> None:
    data_dir = tmp_path / "vault_data"
    secret_val = "BblP2S-Acc3ss!üöä"

    meta = store_secret("default.access_code", secret_val, data_dir=data_dir)
    assert meta["stored"] is True
    assert meta["key"] == "default.access_code"
    assert secret_val not in str(meta)

    secrets_dir = data_dir / "secrets"
    master_key_file = secrets_dir / ".master.key"
    enc_file = secrets_dir / "default.access_code.enc"

    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(master_key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(enc_file.stat().st_mode) == 0o600

    # Raw ciphertext bytes on disk must never contain the plaintext secret
    raw_enc_bytes = enc_file.read_bytes()
    assert secret_val.encode("utf-8") not in raw_enc_bytes

    assert get_secret("default.access_code", data_dir=data_dir, env={}) == secret_val

    # Alias set_secret overwrites cleanly
    set_secret("default.access_code", "UpdatedCode99", data_dir=data_dir)
    assert get_secret("default.access_code", data_dir=data_dir, env={}) == "UpdatedCode99"

    # Tampering with ciphertext raises SecretStoreError
    enc_file.write_bytes(b"gAAAAABcorrupted_fernet_token_payload_bytes")
    os.chmod(enc_file, 0o600)
    with pytest.raises(SecretStoreError, match="Tampered or undecryptable"):
        get_secret("default.access_code", data_dir=data_dir, env={})

    assert delete_secret("default.access_code", data_dir=data_dir) is True
    assert delete_secret("default.access_code", data_dir=data_dir) is False
    assert get_secret("default.access_code", data_dir=data_dir, env={}) is None


def test_secret_key_validation_rejects_traversal_and_invalid_syntax(tmp_path: Path) -> None:
    for bad_key in ("", "   ", "../evil", "..", "a/b", "a\\b", ".leading_dot", "bad key!", "null\x00key"):
        with pytest.raises(ValueError):
            normalize_secret_key(bad_key)
        with pytest.raises(ValueError):
            store_secret(bad_key, "val", data_dir=tmp_path)

    with pytest.raises(ValueError):
        store_secret("valid_key", "", data_dir=tmp_path)


def test_env_var_fallbacks_and_vault_precedence(tmp_path: Path) -> None:
    data_dir = tmp_path / "env_data"
    fake_env = {
        "BAMBU_LAN_ACCESS_CODE": "env_lan_88990011",
        "BAMBU_BRIDGE_TOKEN": "env_bridge_tok_123",
        "BAMBU_CLOUD_TOKEN": "env_cloud_tok_456",
        "MY_CUSTOM_P2S_CODE": "custom_p2s_77665544",
    }

    assert get_secret("access_code", data_dir=data_dir, env=fake_env) == "env_lan_88990011"
    assert get_secret("default.access_code", data_dir=data_dir, env=fake_env) == "env_lan_88990011"
    assert get_secret("bridge_token", data_dir=data_dir, env=fake_env) == "env_bridge_tok_123"
    assert get_secret("cloud_token", data_dir=data_dir, env=fake_env) == "env_cloud_tok_456"

    # Printer configured with custom access_code_env resolves from MY_CUSTOM_P2S_CODE
    save_printer_config(
        printer_id="lab_p2s",
        printer_model="Bambu Lab P2S",
        transport_mode="lan_direct",
        access_code_env="MY_CUSTOM_P2S_CODE",
        data_dir=data_dir,
        env=fake_env,
    )
    assert get_secret("lab_p2s.access_code", data_dir=data_dir, env=fake_env) == "custom_p2s_77665544"

    # Vault secret takes precedence over environment fallback
    store_secret("lab_p2s.access_code", "vaulted_override_11223344", data_dir=data_dir, env=fake_env)
    assert get_secret("lab_p2s.access_code", data_dir=data_dir, env=fake_env) == "vaulted_override_11223344"


def test_printer_config_strips_raw_secrets_to_vault_and_masks_serial(tmp_path: Path) -> None:
    data_dir = tmp_path / "pconfig_data"
    raw_serial = "01P00A3B1200456"
    raw_access = "99887766"
    raw_bridge = "br_secret_token_xyz"
    raw_cloud = "cl_secret_token_abc"

    saved = save_printer_config(
        {
            "printer_id": "default",
            "printer_model": "Bambu Lab P2S",
            "transport_mode": "lan_direct",
            "printer_ip": "192.168.1.42",
            "serial": raw_serial,
            "access_code": raw_access,
            "bridge_token": raw_bridge,
            "cloud_token": raw_cloud,
            "password": raw_access,
            "api_key": "extra_api_secret",
        },
        data_dir=data_dir,
        env={},
    )

    printers_file = data_dir / "printers.json"
    assert printers_file.is_file()
    assert stat.S_IMODE(printers_file.stat().st_mode) == 0o600

    on_disk_text = printers_file.read_text(encoding="utf-8")
    for forbidden_plaintext in (raw_access, raw_bridge, raw_cloud, "extra_api_secret", raw_serial):
        assert forbidden_plaintext not in on_disk_text
        assert forbidden_plaintext not in str(saved)

    assert saved["printer_id"] == "default"
    assert saved["model_id"] == "N7"
    assert saved["serial_masked"] == "01P***456"
    assert "serial" not in saved
    assert saved["has_access_code"] is True
    assert saved["has_vaulted_access_code"] is True
    assert saved["has_bridge_token"] is True
    assert saved["has_cloud_token"] is True
    assert saved["access_code_env"] == "BAMBU_LAN_ACCESS_CODE"

    # Add a second fleet printer and verify list_printer_configs ordering ('default' first)
    save_printer_config(
        printer_id="alpha_p1s",
        printer_model="Bambu Lab P1S",
        transport_mode="offline_3mf",
        serial="01S00C998877665",
        data_dir=data_dir,
        env={},
    )
    all_cfgs = list_printer_configs(data_dir=data_dir, env={})
    assert [c["printer_id"] for c in all_cfgs] == ["default", "alpha_p1s"]
    assert all_cfgs[1]["model_id"] == "C12"
    assert all_cfgs[1]["serial_masked"] == "01S***665"

    # Internal M4 transport helper recovers full vaulted credentials & serial
    creds = get_printer_credentials("default", data_dir=data_dir, env={})
    assert creds == {
        "serial": raw_serial,
        "access_code": raw_access,
        "bridge_token": raw_bridge,
        "cloud_token": raw_cloud,
    }


def test_redact_secrets_nested_encodings_short_guards_and_cycles(tmp_path: Path) -> None:
    data_dir = tmp_path / "redact_data"
    access_code = "MyS3cr3t/Code+99"
    store_secret("default.access_code", access_code, data_dir=data_dir)

    url_form = urllib.parse.quote(access_code, safe="")
    b64_form = base64.b64encode(access_code.encode("utf-8")).decode("ascii")
    bblp_b64 = base64.b64encode(f"bblp:{access_code}".encode("utf-8")).decode("ascii")

    RowTuple = namedtuple("RowTuple", ["label", "payload"])
    job_model = PrintJobResult(
        job_id="j1",
        dispatched=True,
        message=f"Connected with {access_code} and Basic {bblp_b64}",
    )

    nested: dict[str, Any] = {
        "plain_msg": f"ftp://bblp:{access_code}@192.168.1.10:990/cache/part.3mf",
        "url_msg": f"https://bridge.local/?code={url_form}",
        "b64_msg": f"token={b64_form}",
        "access_code_env": "BAMBU_LAN_ACCESS_CODE",
        "has_access_code": True,
        "Authorization": "Bearer short",
        "password": "xy",
        "empty_secret_field": "",
        "tuple_val": RowTuple("auth", f"pw={access_code}"),
        "set_val": {f"in_set:{access_code}", "safe_item"},
        "frozenset_val": frozenset({f"in_fset:{access_code}"}),
        "bytes_val": f"raw_bytes={access_code}".encode("utf-8"),
        "pydantic_model": job_model,
    }

    scrubbed = redact_secrets(
        nested,
        known_secrets="ExplicitSingleSecret88",  # Single string: must NOT iterate char-by-char!
        data_dir=data_dir,
        env={"BAMBU_BRIDGE_TOKEN": "EnvBridgeToken4455"},
    )

    assert scrubbed["plain_msg"] == "ftp://bblp:[REDACTED]@192.168.1.10:990/cache/part.3mf"
    assert scrubbed["url_msg"] == "https://bridge.local/?code=[REDACTED]"
    assert scrubbed["b64_msg"] == "token=[REDACTED]"
    assert scrubbed["access_code_env"] == "BAMBU_LAN_ACCESS_CODE"
    assert scrubbed["has_access_code"] is True
    assert scrubbed["Authorization"] == "[REDACTED]"
    assert scrubbed["password"] == "[REDACTED]"
    assert scrubbed["empty_secret_field"] == ""
    assert isinstance(scrubbed["tuple_val"], RowTuple)
    assert scrubbed["tuple_val"].payload == "pw=[REDACTED]"
    assert scrubbed["set_val"] == {"in_set:[REDACTED]", "safe_item"}
    assert scrubbed["frozenset_val"] == frozenset({"in_fset:[REDACTED]"})
    assert scrubbed["bytes_val"] == b"raw_bytes=[REDACTED]"
    assert isinstance(scrubbed["pydantic_model"], PrintJobResult)
    assert scrubbed["pydantic_model"].message == "Connected with [REDACTED] and Basic [REDACTED]"

    # Single string & empty/1-char guards must never shred ordinary text, while explicit 2-char secret works
    sample_sentence = "Bambu Lab P2S 0.4 nozzle XY ready"
    assert redact_secrets(sample_sentence, known_secrets=["", "   ", None, "a", "B"], env={}) == sample_sentence
    assert redact_secrets(sample_sentence, known_secrets=["XY"], env={}) == "Bambu Lab P2S 0.4 nozzle [REDACTED] ready"
    assert redact_secrets("key=ExplicitSingleSecret88", known_secrets="ExplicitSingleSecret88", env={}) == "key=[REDACTED]"
    assert redact_secrets("key=BytesSecret99", known_secrets=b"BytesSecret99", env={}) == "key=[REDACTED]"

    # Cyclic container protection
    cyclic: dict[str, Any] = {"msg": f"hello {access_code}"}
    cyclic["self"] = cyclic
    cyclic_out = redact_secrets(cyclic, data_dir=data_dir, env={})
    assert cyclic_out["msg"] == "hello [REDACTED]"
    assert cyclic_out["self"] == "[CIRCULAR]"


def test_extra_sensitive_keys_and_nested_secrets_never_leak_to_printers_json_or_return_dict(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "extra_secrets_data"
    leaked_candidates = (
        "BambuLanLeak77",
        "PasswdLeak88",
        "ApiKeyLeak99",
        "AuthLeak00",
        "ProxyAuthLeak11",
        "XApiKeyLeak22",
        "XAuthTokLeak33",
        "CustomAccLeak44",
        "CustomAuthLeak55",
        "NestedHeaderSecret66",
        "NestedCustomPw77",
    )

    saved = save_printer_config(
        {
            "printer_id": "p2s_extra",
            "printer_model": "Bambu Lab P2S",
            "bambu_lan_access_code": "BambuLanLeak77",
            "passwd": "PasswdLeak88",
            "apikey": "ApiKeyLeak99",
            "authorization": "Bearer AuthLeak00",
            "proxy-authorization": "Basic ProxyAuthLeak11",
            "x-api-key": "XApiKeyLeak22",
            "x-auth-token": "XAuthTokLeak33",
            "mqtt_access_code": "CustomAccLeak44",
            "webhook_auth": "CustomAuthLeak55",
            "custom_headers": {
                "Authorization": "Bearer NestedHeaderSecret66",
                "custom_password": "NestedCustomPw77",
                "endpoint_note": "https://user:NestedCustomPw77@bridge.internal/api",
            },
        },
        data_dir=data_dir,
        env={},
    )

    on_disk_printers = (data_dir / "printers.json").read_text(encoding="utf-8")
    loaded = load_printer_config("p2s_extra", data_dir=data_dir, env={})
    listed = list_printer_configs(data_dir=data_dir, env={})

    for secret_str in leaked_candidates:
        assert secret_str not in on_disk_printers, f"Leaked {secret_str!r} into printers.json!"
        assert secret_str not in str(saved), f"Leaked {secret_str!r} into save_printer_config return!"
        assert secret_str not in str(loaded), f"Leaked {secret_str!r} into load_printer_config return!"
        assert secret_str not in str(listed), f"Leaked {secret_str!r} into list_printer_configs return!"

    assert saved["has_vaulted_access_code"] is True
    assert saved["has_vaulted_bridge_token"] is True
    assert saved["access_code_env"] == "BAMBU_LAN_ACCESS_CODE"
    assert saved["bridge_token_env"] == "BAMBU_BRIDGE_TOKEN"
    assert saved["custom_headers"]["Authorization"] == "[REDACTED]"
    assert saved["custom_headers"]["custom_password"] == "[REDACTED]"
    assert saved["custom_headers"]["endpoint_note"] == "https://user:[REDACTED]@bridge.internal/api"

    # Top-level extra secrets were routed into the encrypted Fernet vault
    assert get_secret("p2s_extra.access_code", data_dir=data_dir, env={}) in {
        "BambuLanLeak77",
        "PasswdLeak88",
        "CustomAccLeak44",
    }
    assert get_secret("p2s_extra.api_key", data_dir=data_dir, env={}) in {"ApiKeyLeak99", "XApiKeyLeak22"}
    assert get_secret("p2s_extra.webhook_auth", data_dir=data_dir, env={}) == "CustomAuthLeak55"

