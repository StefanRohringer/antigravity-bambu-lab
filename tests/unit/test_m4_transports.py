"""Milestone M4 unit tests for Bambu Lab multi-transport connectivity & local bridge."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from PIL import Image
import pytest
import trimesh

from bambu_runtime.cad_pipeline.mesh_io import write_binary_stl
from bambu_runtime.models import PrintDispatchOptions
from bambu_runtime.slicer_pipeline.forensic_3mf import auto_slice_and_audit
from bambu_runtime.transports import (
    TransportError,
    capture_camera_snapshot_for_printer,
    configure_printer_profile,
    control_active_print,
    decode_hms_faults,
    discover_bambu_printers,
    export_offline_3mf_bundle,
    get_printer_live_state,
    record_empirical_print_outcome,
    sanitize_remote_3mf_filename,
    start_verified_print,
)
from tests.e2e.helpers import LOCAL_BRIDGE_SCRIPT, resolve_host_python
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


def _slice_test_cube(tmp_path: Path, data_dir: Path, printer_model: str = "Bambu Lab P2S"):
    stl_path = tmp_path / "Kabel Halterung ÄÖÜ #1.stl"
    box = trimesh.creation.box(extents=[22.0, 22.0, 12.0])
    box.apply_translation([0.0, 0.0, 6.0])
    write_binary_stl(box, stl_path)
    return auto_slice_and_audit(
        model_path=stl_path,
        printer_model=printer_model,
        part_intent="standard",
        data_dir=data_dir,
    )


def test_m4_ssdp_ftps_mqtt_camera_and_preflight_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "plugin_data"
    assert sanitize_remote_3mf_filename("Kabel Halterung ÄÖÜ #1.gcode.3mf") == "Kabel_Halterung_1.gcode.3mf"

    faults = decode_hms_faults([{"attr": 0x07002000, "code": 0x00020001}])
    assert len(faults) == 1
    assert faults[0].hms_code == "0700_2000_0002_0001"
    assert faults[0].severity == "serious"
    assert faults[0].module == "ams"

    with MockBambuP2SHarness(access_code="M4Sec888") as harness:
        monkeypatch.setenv("BAMBU_LAN_ACCESS_CODE", harness.access_code)

        # 1. SSDP discovery + garbage/Roku ignoring
        harness.ssdp.inject_garbage_prefix = True
        found = discover_bambu_printers(timeout_seconds=0.6, ssdp_port=harness.ssdp_port)
        assert len(found) == 1
        assert found[0].model_id == "N7"
        assert found[0].ip == "127.0.0.1"
        assert harness.serial not in found[0].serial_masked

        # 2. Configure P2S lan_direct and test MQTT delta deep-merge
        cfg = configure_printer_profile(
            printer_id="default",
            printer_model="Bambu Lab P2S",
            transport_mode="lan_direct",
            printer_ip="127.0.0.1",
            serial=harness.serial,
            ftps_port=harness.ftps_port,
            mqtt_port=harness.mqtt_port,
            camera_port=harness.rtsps_port,
            data_dir=data_dir,
        )
        assert harness.access_code not in json.dumps(cfg)

        harness.mqtt.queue_delta_after_pushall({"mc_percent": 37, "gcode_state": "IDLE"})
        st = get_printer_live_state("default", data_dir=data_dir)
        assert st.connected is True
        assert st.model_id == "N7"
        assert st.progress_pct == 37
        assert st.developer_mode_ready is True
        assert len(st.ams_trays) >= 1

        # 3. Camera snapshots: RTSPS :322 (P2S) and TLS :6000 (P1S)
        cam_p2s = capture_camera_snapshot_for_printer("default", tmp_path / "p2s.jpg", data_dir=data_dir)
        assert cam_p2s["available"] is True
        assert cam_p2s["protocol"] == "rtsps_322"
        with Image.open(cam_p2s["snapshot_path"]) as im:
            assert im.size[0] > 0 and im.size[1] > 0

        configure_printer_profile(
            printer_id="bench_p1s",
            printer_model="Bambu Lab P1S",
            transport_mode="lan_direct",
            printer_ip="127.0.0.1",
            serial=harness.serial,
            ftps_port=harness.ftps_port,
            mqtt_port=harness.mqtt_port,
            camera_port=harness.tls6000_port,
            data_dir=data_dir,
        )
        cam_p1s = capture_camera_snapshot_for_printer("bench_p1s", tmp_path / "p1s.jpg", data_dir=data_dir)
        assert cam_p1s["available"] is True
        assert cam_p1s["protocol"] == "tls_6000"

        # 4. Pre-flight safety rejections (human_confirmed=False, DevMode OFF, AMS mismatch)
        receipt = _slice_test_cube(tmp_path, data_dir, "Bambu Lab P2S")

        with pytest.raises(TransportError) as exc_hc:
            start_verified_print(
                PrintDispatchOptions(slice_sha256=receipt.slice_sha256, human_confirmed=False),
                data_dir=data_dir,
            )
        assert exc_hc.value.error_code == "HUMAN_CONFIRMATION_REQUIRED"

        harness.set_developer_mode(False)
        with pytest.raises(TransportError) as exc_dev:
            start_verified_print(
                PrintDispatchOptions(slice_sha256=receipt.slice_sha256, human_confirmed=True),
                data_dir=data_dir,
            )
        assert exc_dev.value.error_code == "DEVELOPER_MODE_REQUIRED"
        assert len(harness.uploaded_files) == 0
        harness.set_developer_mode(True)

        # 5. Full P2S FTPS (TLS session reuse) + MQTT project_file dispatch
        job = start_verified_print(
            PrintDispatchOptions(
                slice_sha256=receipt.slice_sha256,
                printer_id="default",
                use_ams=True,
                ams_slot_mapping=[0],
                bed_leveling=False,
                flow_cali=True,
                human_confirmed=True,
            ),
            data_dir=data_dir,
        )
        assert job.dispatched is True
        assert job.project_file_url.startswith("ftp:///cache/")
        assert job.ams_mapping == [0]
        assert job.ams_mapping2 == [{"ams_id": 0, "slot_id": 0}]
        assert len(harness.uploaded_files) == 1
        assert len(harness.received_project_files) == 1
        pf = harness.received_project_files[0]
        assert pf["auto_bed_leveling"] == 0
        assert pf["extrude_cali_flag"] == 1
        assert pf["_mqtt_qos"] == 1

        # 6. Legacy P1S sdcard URL + 5-elem ams_mapping
        p1s_rec = _slice_test_cube(tmp_path, data_dir, "Bambu Lab P1S")
        harness.set_gcode_state("IDLE")
        p1s_job = start_verified_print(
            PrintDispatchOptions(
                slice_sha256=p1s_rec.slice_sha256,
                printer_id="bench_p1s",
                use_ams=True,
                ams_slot_mapping=[0],
                human_confirmed=True,
            ),
            data_dir=data_dir,
        )
        assert p1s_job.project_file_url.startswith("file:///sdcard/cache/")
        assert p1s_job.ams_mapping == [0, -1, -1, -1, -1]

        # 7. QoS-1 print controls
        for act, val in (("pause", None), ("set_speed", 3), ("light_on", None), ("skip_objects", [206]), ("stop", None)):
            res = control_active_print(act, printer_id="default", value=val, data_dir=data_dir)
            assert res["dispatched"] is True
            assert res["qos"] == 1
        assert len(harness.received_controls) == 5


def test_m4_local_bridge_airgap_export_and_gedruckt_calibration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "plugin_data"
    receipt = _slice_test_cube(tmp_path, data_dir, "Bambu Lab P2S")

    # 1. Air-Gap offline_3mf export + gdrive shim
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    gdrive_log = tmp_path / "gdrive_args.txt"
    gdrive_shim = shim_dir / "gdrive"
    gdrive_shim.write_text(f'#!/usr/bin/env bash\necho "$@" > "{gdrive_log}"\necho "Uploaded id=123"\n', encoding="utf-8")
    gdrive_shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ.get('PATH', '')}")

    exp = export_offline_3mf_bundle(
        slice_sha256=receipt.slice_sha256,
        part_id="P007",
        version=1,
        upload_gdrive_folder_id="folder_abc",
        data_dir=data_dir,
    )
    assert Path(exp["gcode_3mf_export_path"]).is_file()
    assert Path(exp["stl_export_path"]).is_file()
    assert "folder_abc" in gdrive_log.read_text(encoding="utf-8")

    with pytest.raises(TransportError):
        export_offline_3mf_bundle(receipt.slice_sha256, "../../evil", 1, data_dir=data_dir)

    # 2. Empirical `gedruckt ok/fehl` calibration & remediation
    ok_rec = record_empirical_print_outcome(
        job_id="P007",
        status="ok",
        actual_weight_g=41.0,
        actual_duration_str="1h50",
        slice_sha256=receipt.slice_sha256,
        data_dir=data_dir,
    )
    assert ok_rec["succeeded"] is True
    assert ok_rec["duration_minutes"] == 110.0
    assert ok_rec["running_weight_calibration_multiplier"] is not None

    fehl_rec = record_empirical_print_outcome(
        job_id="P008",
        status="fehl",
        actual_weight_g=12.0,
        actual_duration_str="0h25",
        failure_mode="bed_adhesion",
        dimensional_delta_mm=-0.2,
        data_dir=data_dir,
    )
    assert fehl_rec["succeeded"] is False
    assert len(fehl_rec["remediation_advice"]) >= 2
    assert "brim_width" in fehl_rec["recommended_overrides"]
    assert "xy_hole_compensation" in fehl_rec["recommended_overrides"]

    # 3. Standalone bambu_local_bridge.py subprocess HTTP relay
    with MockBambuP2SHarness(access_code="BrgAc777") as harness:
        bridge_env = dict(os.environ)
        bridge_env.update(harness.env_vars(extra={"BAMBU_BRIDGE_TOKEN": "BridgeBearer999"}))
        proc = subprocess.Popen(
            [
                resolve_host_python(),
                str(LOCAL_BRIDGE_SCRIPT),
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--printer-ip",
                "127.0.0.1",
                "--serial",
                harness.serial,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=bridge_env,
        )
        try:
            ready_line = proc.stdout.readline().strip()
            ready_doc = json.loads(ready_line)
            bridge_url = ready_doc["bridge_url"]

            # Wrong token -> BRIDGE_AUTH_FAILED
            monkeypatch.setenv("BAMBU_BRIDGE_TOKEN", "WrongBearer000")
            configure_printer_profile(
                printer_id="brg_bad",
                transport_mode="local_bridge",
                bridge_url=bridge_url,
                data_dir=data_dir,
            )
            with pytest.raises(TransportError) as exc_auth:
                get_printer_live_state("brg_bad", data_dir=data_dir)
            assert exc_auth.value.error_code == "BRIDGE_AUTH_FAILED"

            # Correct token -> state, camera, and print dispatch succeed end-to-end
            monkeypatch.setenv("BAMBU_BRIDGE_TOKEN", "BridgeBearer999")
            configure_printer_profile(
                printer_id="brg_ok",
                transport_mode="local_bridge",
                bridge_url=bridge_url,
                data_dir=data_dir,
            )
            st_b = get_printer_live_state("brg_ok", data_dir=data_dir)
            assert st_b.connected is True
            assert st_b.transport_mode == "local_bridge"

            cam_b = capture_camera_snapshot_for_printer("brg_ok", tmp_path / "bridge_cam.jpg", data_dir=data_dir)
            assert cam_b["available"] is True
            assert Path(cam_b["snapshot_path"]).is_file()

            job_b = start_verified_print(
                PrintDispatchOptions(
                    slice_sha256=receipt.slice_sha256,
                    printer_id="brg_ok",
                    human_confirmed=True,
                ),
                data_dir=data_dir,
            )
            assert job_b.dispatched is True
            assert job_b.transport_mode == "local_bridge"
            assert len(harness.uploaded_files) == 1
            assert len(harness.received_project_files) == 1
        finally:
            proc.terminate()
            proc.wait(timeout=5.0)


def test_m4_tls_8883_cert_probe_notify_inference_and_auto_serial_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil
    import socket
    import ssl
    import threading

    from bambu_runtime.transports import probe_bambu_tls_printer
    from bambu_runtime.transports.ssdp_discovery import _parse_ssdp_packet
    from tests.e2e.mock_bambu_harness.mqtt_broker import MockBambuMQTTBroker

    # 1. Unsolicited NOTIFY packet without DevModel header infers P2S (N7) from 22E serial prefix
    notify_pkt = (
        "NOTIFY * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1990\r\n"
        "NT: urn:bambulab-com:device:3dprinter:1\r\n"
        "USN: 22E00A987654321\r\n"
        "Location: 192.168.178.44\r\n"
        "\r\n"
    ).encode("utf-8")
    parsed_notify = _parse_ssdp_packet(notify_pkt, "192.168.178.44")
    assert parsed_notify is not None
    assert parsed_notify.model_id == "N7"
    assert parsed_notify.printer_model == "Bambu Lab P2S"
    assert parsed_notify.serial_masked == "22E***321"
    assert parsed_notify.ip == "192.168.178.44"

    # 2. Generate Bambu-style P2S certificate and non-Bambu NAS certificate via openssl
    openssl_bin = shutil.which("openssl") or "/usr/bin/openssl"
    bambu_cert = tmp_path / "bambu_p2s_cert.pem"
    bambu_key = tmp_path / "bambu_p2s_key.pem"
    nas_cert = tmp_path / "nas_cert.pem"
    nas_key = tmp_path / "nas_key.pem"

    for subj, c_path, k_path in (
        ("/CN=22E00A987654321/O=BBL Technologies Co., Ltd", bambu_cert, bambu_key),
        ("/CN=nas.local/O=Synology", nas_cert, nas_key),
    ):
        proc = subprocess.run(
            [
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
                subj,
                "-keyout",
                str(k_path),
                "-out",
                str(c_path),
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=True,
        )
        assert proc.returncode == 0

    # 3. Real-printer-style MQTT broker with Bambu P2S cert + omitted serial auto-resolution
    broker = MockBambuMQTTBroker(
        cert_path=bambu_cert,
        key_path=bambu_key,
        serial="22E00A987654321",
        access_code="Tpu95A88",
        rtsps_port=0,
        developer_mode=True,
    )
    broker_port = broker.start()
    try:
        probed = probe_bambu_tls_printer("127.0.0.1", port=broker_port, timeout_seconds=1.5)
        assert probed is not None
        probed_serial, discovered = probed
        assert probed_serial == "22E00A987654321"
        assert discovered.model_id == "N7"
        assert discovered.printer_model == "Bambu Lab P2S"
        assert discovered.serial_masked == "22E***321"

        data_dir = tmp_path / "plugin_data_autoserial"
        monkeypatch.setenv("BAMBU_LAN_ACCESS_CODE", "Tpu95A88")
        cfg = configure_printer_profile(
            printer_id="auto_p2s",
            printer_model="Bambu Lab P2S",
            transport_mode="lan_direct",
            printer_ip="127.0.0.1",
            serial=None,
            mqtt_port=broker_port,
            data_dir=data_dir,
        )
        assert cfg["serial_masked"] == "22E***321"
        assert "Tpu95A88" not in json.dumps(cfg)

        st = get_printer_live_state("auto_p2s", data_dir=data_dir)
        assert st.connected is True
        assert st.serial_masked == "22E***321"
    finally:
        broker.stop()

    # 4. Non-Bambu TLS server on :8883 must be rejected cleanly
    nas_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    nas_ctx.load_cert_chain(certfile=str(nas_cert), keyfile=str(nas_key))
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    srv.settimeout(5.0)
    nas_port = srv.getsockname()[1]

    def _serve_nas() -> None:
        try:
            conn, _ = srv.accept()
            with nas_ctx.wrap_socket(conn, server_side=True) as tls_c:
                tls_c.settimeout(2.0)
                tls_c.recv(16)
        except Exception:
            pass
        finally:
            srv.close()

    t = threading.Thread(target=_serve_nas, daemon=True)
    t.start()
    try:
        assert probe_bambu_tls_printer("127.0.0.1", port=nas_port, timeout_seconds=1.5) is None
    finally:
        t.join(timeout=3.0)


def test_m4_lan_access_code_touchscreen_rotation_vault_reset_and_hot_rotation(tmp_path: Path) -> None:
    from bambu_runtime.secret_store import get_secret
    from tests.e2e.helpers import assert_cli_error, assert_cli_ok, assert_no_secret_leak, run_cli_tool

    data_dir = tmp_path / "rotation_data"
    old_code = "OldPin11"
    new_code = "NewPin22"
    third_code = "RotPin33"

    with MockBambuP2SHarness(access_code=old_code) as harness:
        # 1) Initial setup vaults `old_code` under 0600 Fernet without leaking to stdout or printers.json
        env1 = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": old_code})
        r_cfg1 = run_cli_tool("bambu_configure_printer", harness.configure_args(), data_dir=data_dir, env_overrides=env1)
        cfg1 = assert_cli_ok(r_cfg1)
        assert cfg1["has_vaulted_access_code"] is True
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == old_code
        assert_no_secret_leak(r_cfg1.stdout + r_cfg1.stderr, [old_code])

        # 2) User taps "Refresh Access Code" on Bambu touchscreen -> printer now requires `new_code`!
        harness.mqtt.access_code = new_code
        harness.ftps.access_code = new_code
        harness.rtsps.access_code = new_code

        # Before user updates <credential-card>, old code is rejected cleanly with rotation guidance & zero leak
        r_fail = run_cli_tool("bambu_get_printer_state", {}, data_dir=data_dir, env_overrides=env1)
        err_doc = assert_cli_error(r_fail, expected_exit=2)
        assert err_doc["error_code"] == "MQTT_AUTH_FAILED"
        assert "rotate_access_code" in err_doc["message"]
        assert_no_secret_leak(r_fail.stdout + r_fail.stderr, [old_code, new_code])

        # 3) User enters `new_code` via <credential-card> (`BAMBU_LAN_ACCESS_CODE=new_code`) and queries state directly:
        #    Hot-rotation automatically retries with `new_code`, succeeds, and atomically overwrites the 0600 Fernet vault!
        env2 = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": new_code})
        r_hot = run_cli_tool("bambu_get_printer_state", {}, data_dir=data_dir, env_overrides=env2)
        st_hot = assert_cli_ok(r_hot)
        assert st_hot["connected"] is True
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == new_code
        assert_no_secret_leak(r_hot.stdout + r_hot.stderr, [old_code, new_code])

        # 4) Explicit `bambu_configure_printer({"rotate_access_code": True})` with no env code purges the vault while
        #    preserving existing `printer_ip`, `transport_mode="lan_direct"`, `printer_model`, and custom ports!
        env_empty = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": ""})
        r_purge = run_cli_tool(
            "bambu_configure_printer",
            {"printer_id": "default", "rotate_access_code": True},
            data_dir=data_dir,
            env_overrides=env_empty,
        )
        purged = assert_cli_ok(r_purge)
        assert purged["has_vaulted_access_code"] is False
        assert purged["has_access_code"] is False
        assert purged["transport_mode"] == "lan_direct"
        assert purged["printer_ip"] == "127.0.0.1"
        assert get_secret("default.access_code", data_dir=data_dir, env={}) is None

        # 5) Entering `third_code` and calling `rotate_access_code=True` vaults `third_code` cleanly
        harness.mqtt.access_code = third_code
        env3 = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": third_code})
        r_rot3 = run_cli_tool(
            "bambu_configure_printer",
            {"printer_id": "default", "rotate_access_code": True},
            data_dir=data_dir,
            env_overrides=env3,
        )
        cfg3 = assert_cli_ok(r_rot3)
        assert cfg3["has_vaulted_access_code"] is True
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == third_code
        st3 = assert_cli_ok(run_cli_tool("bambu_get_printer_state", {}, data_dir=data_dir, env_overrides=env_empty))
        assert st3["connected"] is True
        assert_no_secret_leak((data_dir / "printers.json").read_text(encoding="utf-8"), [old_code, new_code, third_code])


def test_m4_zero_restart_gui_pairing_cli_vault_helpers_and_agy_plugin_data_detection(tmp_path: Path) -> None:
    import hashlib
    import json
    import os
    import re
    import subprocess
    import sys
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request

    from bambu_runtime.env_bootstrap import resolve_plugin_paths
    from bambu_runtime.secret_store import get_secret
    from bambu_runtime.transports.local_pairing import run_localhost_ephemeral_pairing_vault
    from tests.e2e.helpers import MCP_SERVER_SCRIPT, assert_cli_ok, run_cli_tool

    gui_secret = "Gui8844A"
    cli_secret = "Cli9922B"
    sync_secret = "Syn7711C"
    browser_secret = "Web6633D"

    # 1. Native Desktop GUI dialog (`zenity`) vaults 0600 immediately, preserves IP & ams_enabled=False,
    #    heals stale `BAMBU_P2S_ACCESS_CODE` back to `BAMBU_LAN_ACCESS_CODE`, and connects with ZERO restart!
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_zenity = fake_bin / "zenity"
    fake_zenity.write_text(f"#!/bin/sh\nprintf '%s\\n' '{gui_secret}'\n", encoding="utf-8")
    fake_zenity.chmod(0o755)

    with MockBambuP2SHarness(access_code=gui_secret) as harness:
        data_dir = tmp_path / "pdata_gui"
        base_args = harness.configure_args(printer_id="default", transport_mode="lan_direct")
        base_args["ams_enabled"] = False
        base_args["access_code_env"] = "BAMBU_P2S_ACCESS_CODE"

        # Initial configure with NO env vars -> has_vaulted_access_code is False
        env_no_secret = {
            "BAMBU_LAN_ACCESS_CODE": "",
            "BAMBU_P2S_ACCESS_CODE": "",
            "DISPLAY": ":0",
            "BAMBU_DIALOG_BACKEND": "zenity",
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        }
        cfg_init = assert_cli_ok(
            run_cli_tool("bambu_configure_printer", base_args, data_dir=data_dir, env_overrides=env_no_secret)
        )
        assert cfg_init["has_vaulted_access_code"] is False

        # Now call ONLY `prompt_access_code_gui=True` + `rotate_access_code=True` (omitting IP & ams_enabled)
        cfg_gui = assert_cli_ok(
            run_cli_tool(
                "bambu_configure_printer",
                {"printer_id": "default", "rotate_access_code": True, "prompt_access_code_gui": True},
                data_dir=data_dir,
                env_overrides=env_no_secret,
            )
        )
        assert cfg_gui["has_vaulted_access_code"] is True
        assert cfg_gui["pairing_dialog_status"] == "linux_zenity_dialog"
        assert cfg_gui["printer_ip"] == "127.0.0.1"
        assert cfg_gui["ams_enabled"] is False
        assert cfg_gui["access_code_env"] == "BAMBU_LAN_ACCESS_CODE"
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == gui_secret

        # Live connection succeeds immediately with completely empty env (zero restart!)
        st_gui = assert_cli_ok(
            run_cli_tool(
                "bambu_get_printer_state",
                {"printer_id": "default"},
                data_dir=data_dir,
                env_overrides={"BAMBU_LAN_ACCESS_CODE": "", "BAMBU_P2S_ACCESS_CODE": ""},
            )
        )
        assert st_gui["connected"] is True

        # 2. `--set-access-code` terminal helper updates vault immediately without restart
        harness.mqtt.access_code = cli_secret
        p_set = subprocess.run(
            [sys.executable, "-B", str(MCP_SERVER_SCRIPT), "--data-dir", str(data_dir), "--set-access-code"],
            input=cli_secret + "\n",
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert p_set.returncode == 0, p_set.stderr
        assert json.loads(p_set.stdout.strip())["result"]["restart_required"] is False
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == cli_secret
        assert assert_cli_ok(
            run_cli_tool("bambu_get_printer_state", {}, data_dir=data_dir, env_overrides={"BAMBU_LAN_ACCESS_CODE": ""})
        )["connected"] is True

        # 3. `--sync-env-secrets` picks up `BAMBU_P2S_ACCESS_CODE` from env and vaults it immediately
        harness.mqtt.access_code = sync_secret
        p_sync = subprocess.run(
            [sys.executable, "-B", str(MCP_SERVER_SCRIPT), "--data-dir", str(data_dir), "--sync-env-secrets"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "BAMBU_LAN_ACCESS_CODE": "", "BAMBU_P2S_ACCESS_CODE": sync_secret},
        )
        assert p_sync.returncode == 0, p_sync.stderr
        assert get_secret("default.access_code", data_dir=data_dir, env={}) == sync_secret
        assert assert_cli_ok(
            run_cli_tool("bambu_get_printer_state", {}, data_dir=data_dir, env_overrides={"BAMBU_LAN_ACCESS_CODE": ""})
        )["connected"] is True

    # 4. Ephemeral `127.0.0.1` loopback pairing vault verifies CSRF token and returns entered code
    url_holder: dict[str, str] = {}
    url_ready = threading.Event()

    def _on_url(u: str) -> None:
        url_holder["url"] = u
        url_ready.set()

    def _client_submit() -> None:
        assert url_ready.wait(timeout=5.0)
        u = url_holder["url"]
        html_txt = urllib.request.urlopen(u, timeout=5).read().decode("utf-8")
        m = re.search(r'name="csrf"\s+value="([^"]+)"', html_txt)
        assert m is not None
        csrf_tok = m.group(1)

        # Bad CSRF rejected with 403
        bad_body = urllib.parse.urlencode({"csrf": "wrong", "access_code": browser_secret}).encode("utf-8")
        try:
            urllib.request.urlopen(urllib.request.Request(u, data=bad_body, method="POST"), timeout=5)
            raise AssertionError("Expected HTTP 403 on bad CSRF")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        # Valid CSRF accepted and shuts down server cleanly
        good_body = urllib.parse.urlencode({"csrf": csrf_tok, "access_code": browser_secret}).encode("utf-8")
        resp = urllib.request.urlopen(urllib.request.Request(u, data=good_body, method="POST"), timeout=5)
        assert resp.status == 200

    t = threading.Thread(target=_client_submit, daemon=True)
    t.start()
    got_code, got_method = run_localhost_ephemeral_pairing_vault(
        printer_model="Bambu Lab P2S",
        printer_ip="192.168.1.50",
        timeout_seconds=10.0,
        open_browser=False,
        url_callback=_on_url,
    )
    t.join(timeout=5.0)
    assert got_code == browser_secret
    assert got_method == "localhost_browser_vault"

    # 5. Unified `~/.gemini/antigravity/plugin_data/bambu-lab` auto-detection across runtime & PreToolUse hook
    fake_home = tmp_path / "agy_desktop_home"
    agy_pdata = fake_home / ".gemini" / "antigravity" / "plugin_data" / "bambu-lab"
    (agy_pdata / "receipts").mkdir(parents=True)
    (agy_pdata / "work").mkdir(parents=True)

    resolved = resolve_plugin_paths(None, initialize=False, env={"HOME": str(fake_home)})
    assert resolved.data_dir == agy_pdata.resolve()

    g3mf = agy_pdata / "work" / "tpu_seal.gcode.3mf"
    raw_bytes = b"PK\x03\x04tpu-gasket-verified"
    g3mf.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    (agy_pdata / "receipts" / f"{sha}.json").write_text(
        json.dumps(
            {
                "slice_sha256": sha,
                "gcode_3mf_path": str(g3mf),
                "checks_passed": True,
                "check_results": [{"check_id": "c1", "passed": True}],
                "printer_model": "Bambu Lab P2S",
                "estimated_weight_g": 0.70,
                "estimated_time_s": 212,
            }
        ),
        encoding="utf-8",
    )
    # Run safety hook WITHOUT --data-dir and WITHOUT PLUGIN_DATA env var -> auto-discovers ~/.gemini/antigravity/plugin_data/bambu-lab!
    hook_env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_DATA", "ANTIGRAVITY_PLUGIN_DATA")}
    hook_env["HOME"] = str(fake_home)
    hook_env["PYTHONDONTWRITEBYTECODE"] = "1"
    p_hook = subprocess.run(
        [sys.executable, "-B", str(MCP_SERVER_SCRIPT.parent / "pre_print_safety_hook.py")],
        input=json.dumps({"hookEventName": "PreToolUse", "toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=hook_env,
    )
    assert p_hook.returncode == 0
    assert json.loads(p_hook.stdout.strip())["decision"] == "force_ask"



