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


def test_m4_p2s_ftps_mkd_cache_rtsps_digest_h264_and_bambu_studio_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    import hashlib
    import shutil
    import socket
    import ssl
    import struct
    import threading
    import time

    from bambu_runtime.transports.camera_client import (
        _parse_www_authenticate_digest,
        capture_rtsps_322_jpeg_snapshot,
    )
    from bambu_runtime.transports.ftps_client import upload_gcode_3mf_via_ftps

    data_dir = tmp_path / "plugin_data_v140"
    receipt = _slice_test_cube(tmp_path, data_dir, "Bambu Lab P2S")

    # 1. Freshly formatted P2S USB flash drive where `CWD /cache` initially returns 550 until `MKD /cache` creates it
    with MockBambuP2SHarness(access_code="UsbP2s99") as harness:
        ctx_srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx_srv.load_cert_chain(certfile=str(harness.cert_path), keyfile=str(harness.key_path))
        ctx_srv.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if hasattr(ctx_srv, "num_tickets"):
            ctx_srv.num_tickets = 4

        ftps_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ftps_sock.bind(("127.0.0.1", 0))
        ftps_sock.listen(2)
        ftps_sock.settimeout(5.0)
        fresh_ftps_port = ftps_sock.getsockname()[1]
        received_cmds: list[str] = []
        stored_bytes = bytearray()

        def _fresh_usb_ftps_server() -> None:
            cache_exists = False
            pasv_sock: socket.socket | None = None
            try:
                raw_c, _ = ftps_sock.accept()
                raw_c.settimeout(5.0)
                with ctx_srv.wrap_socket(raw_c, server_side=True) as ctrl:
                    if hasattr(ctx_srv, "num_tickets"):
                        ctx_srv.num_tickets = 0
                    ctrl.sendall(b"220 Bambu P2S Fresh USB vsftpd\r\n")
                    f_in = ctrl.makefile("r", encoding="utf-8")
                    while True:
                        ln = f_in.readline()
                        if not ln:
                            break
                        cmd_str = ln.strip()
                        verb = cmd_str.split(" ", 1)[0].upper()
                        arg = cmd_str.split(" ", 1)[1].strip() if " " in cmd_str else ""
                        received_cmds.append(verb if verb == "PASS" else cmd_str)
                        if verb == "USER":
                            ctrl.sendall(b"331 Specify password.\r\n")
                        elif verb == "PASS":
                            ctrl.sendall(b"230 Login successful.\r\n")
                        elif verb in ("PBSZ", "PROT", "TYPE"):
                            ctrl.sendall(b"200 OK.\r\n")
                        elif verb == "CWD":
                            if arg == "/cache" and not cache_exists:
                                ctrl.sendall(b"550 Failed to change directory.\r\n")
                            else:
                                ctrl.sendall(b"250 Directory changed.\r\n")
                        elif verb == "MKD":
                            if arg == "/cache":
                                cache_exists = True
                                ctrl.sendall(b'257 "/cache" created.\r\n')
                            else:
                                ctrl.sendall(b"550 Permission denied.\r\n")
                        elif verb == "PASV":
                            pasv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                            pasv_sock.bind(("127.0.0.1", 0))
                            pasv_sock.listen(1)
                            pasv_sock.settimeout(5.0)
                            dp = pasv_sock.getsockname()[1]
                            ctrl.sendall(f"227 Entering Passive Mode (127,0,0,1,{dp // 256},{dp % 256}).\r\n".encode("ascii"))
                        elif verb == "STOR" and pasv_sock is not None:
                            ctrl.sendall(b"150 Ok to send data.\r\n")
                            d_raw, _ = pasv_sock.accept()
                            d_raw.settimeout(5.0)
                            with ctx_srv.wrap_socket(d_raw, server_side=True) as d_tls:
                                while True:
                                    try:
                                        chunk = d_tls.recv(16384)
                                    except (ssl.SSLEOFError, OSError):
                                        break
                                    if not chunk:
                                        break
                                    stored_bytes.extend(chunk)
                            pasv_sock.close()
                            pasv_sock = None
                            ctrl.sendall(b"226 Transfer complete.\r\n")
                        elif verb == "QUIT":
                            ctrl.sendall(b"221 Goodbye.\r\n")
                            break
            finally:
                if pasv_sock is not None:
                    pasv_sock.close()
                ftps_sock.close()

        t_ftps = threading.Thread(target=_fresh_usb_ftps_server, daemon=True)
        t_ftps.start()
        up_res = upload_gcode_3mf_via_ftps(
            host="127.0.0.1",
            port=fresh_ftps_port,
            access_code="UsbP2s99",
            local_gcode_3mf_path=Path(receipt.gcode_3mf_path),
        )
        t_ftps.join(timeout=5.0)
        assert up_res["remote_dir"] == "/cache"
        assert "MKD /cache" in received_cmds
        assert len(stored_bytes) == Path(receipt.gcode_3mf_path).stat().st_size

        # 2. Live555 RTSPS `:322` server requiring RFC 2617 Digest Auth + streaming H.264 (`PT=96` FU-A keyframe)
        parsed_d = _parse_www_authenticate_digest('Digest realm="LIVE555 Streaming Media", nonce="deadbeef1234"')
        assert parsed_d == {"realm": "LIVE555 Streaming Media", "nonce": "deadbeef1234"}

        ffmpeg_bin = shutil.which("ffmpeg")
        h264_annexb_sample = b""
        if ffmpeg_bin:
            gen_p = subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=0.1:size=320x240:rate=10",
                    "-frames:v",
                    "1",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-profile:v",
                    "baseline",
                    "-f",
                    "h264",
                    "pipe:1",
                ],
                capture_output=True,
                timeout=10.0,
                check=False,
            )
            if gen_p.returncode == 0:
                h264_annexb_sample = gen_p.stdout

        if h264_annexb_sample:
            # Split Annex-B sample into raw NAL units (strip 00 00 00 01 / 00 00 01 start codes)
            raw_nals: list[bytes] = []
            i = 0
            n = len(h264_annexb_sample)
            starts: list[tuple[int, int]] = []
            while i < n - 3:
                if h264_annexb_sample[i : i + 4] == b"\x00\x00\x00\x01":
                    starts.append((i, 4))
                    i += 4
                elif h264_annexb_sample[i : i + 3] == b"\x00\x00\x01":
                    starts.append((i, 3))
                    i += 3
                else:
                    i += 1
            for idx_s, (pos, sc_len) in enumerate(starts):
                end_p = starts[idx_s + 1][0] if idx_s + 1 < len(starts) else n
                nal_u = h264_annexb_sample[pos + sc_len : end_p]
                if nal_u:
                    raw_nals.append(nal_u)

            sps_nals = [u for u in raw_nals if (u[0] & 0x1F) == 7]
            pps_nals = [u for u in raw_nals if (u[0] & 0x1F) == 8]
            idr_nals = [u for u in raw_nals if (u[0] & 0x1F) == 5]
            assert sps_nals and pps_nals and idr_nals

            rtsp_pw = "DigP2s77"
            realm = "LIVE555 Streaming Media"
            nonce = "a1b2c3d4e5f6"
            rtsp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            rtsp_sock.bind(("127.0.0.1", 0))
            rtsp_sock.listen(2)
            rtsp_sock.settimeout(6.0)
            digest_rtsp_port = rtsp_sock.getsockname()[1]

            def _expected_digest(method: str, uri: str) -> str:
                ha1 = hashlib.md5(f"bblp:{realm}:{rtsp_pw}".encode("utf-8")).hexdigest()
                ha2 = hashlib.md5(f"{method}:{uri}".encode("utf-8")).hexdigest()
                return hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode("utf-8")).hexdigest()

            def _digest_h264_rtsps_server() -> None:
                try:
                    rc, _ = rtsp_sock.accept()
                    rc.settimeout(6.0)
                    with ctx_srv.wrap_socket(rc, server_side=True) as ts:
                        while True:
                            buf = bytearray()
                            while b"\r\n\r\n" not in buf:
                                b1 = ts.recv(1)
                                if not b1:
                                    return
                                buf.extend(b1)
                            lines = buf.decode("utf-8", errors="replace").split("\r\n")
                            req_parts = lines[0].split()
                            if len(req_parts) < 2:
                                return
                            method, req_uri = req_parts[0].upper(), req_parts[1]
                            hdr_map = {
                                l.split(":", 1)[0].strip().lower(): l.split(":", 1)[1].strip()
                                for l in lines[1:]
                                if ":" in l
                            }
                            cseq_v = hdr_map.get("cseq", "1")
                            if method == "TEARDOWN":
                                ts.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq_v}\r\n\r\n".encode("ascii"))
                                return

                            auth_v = hdr_map.get("authorization", "")
                            exp_resp = _expected_digest(method, req_uri)
                            if not auth_v.lower().startswith("digest ") or f'response="{exp_resp}"' not in auth_v:
                                ts.sendall(
                                    (
                                        f"RTSP/1.0 401 Unauthorized\r\n"
                                        f"CSeq: {cseq_v}\r\n"
                                        f'WWW-Authenticate: Digest realm="{realm}", nonce="{nonce}"\r\n\r\n'
                                    ).encode("ascii")
                                )
                                continue

                            if method == "OPTIONS":
                                ts.sendall(
                                    f"RTSP/1.0 200 OK\r\nCSeq: {cseq_v}\r\nPublic: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n\r\n".encode(
                                        "ascii"
                                    )
                                )
                            elif method == "DESCRIBE":
                                sprop = (
                                    base64.b64encode(sps_nals[0]).decode("ascii")
                                    + ","
                                    + base64.b64encode(pps_nals[0]).decode("ascii")
                                )
                                # Advertise `rtsp://` in SDP `a=control:` to also verify client `rtsps://` rewrite
                                sdp = (
                                    "v=0\r\n"
                                    "m=video 0 RTP/AVP 96\r\n"
                                    "a=rtpmap:96 H264/90000\r\n"
                                    f"a=fmtp:96 packetization-mode=1;sprop-parameter-sets={sprop}\r\n"
                                    f"a=control:rtsp://127.0.0.1:{digest_rtsp_port}/streaming/live/1/trackID=1\r\n"
                                ).encode("ascii")
                                ts.sendall(
                                    (
                                        f"RTSP/1.0 200 OK\r\nCSeq: {cseq_v}\r\n"
                                        f"Content-Type: application/sdp\r\nContent-Length: {len(sdp)}\r\n\r\n"
                                    ).encode("ascii")
                                    + sdp
                                )
                            elif method == "SETUP":
                                assert req_uri.startswith("rtsps://")
                                ts.sendall(
                                    (
                                        f"RTSP/1.0 200 OK\r\nCSeq: {cseq_v}\r\n"
                                        "Session: 998877\r\nTransport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n\r\n"
                                    ).encode("ascii")
                                )
                            elif method == "PLAY":
                                ts.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq_v}\r\nSession: 998877\r\n\r\n".encode("ascii"))
                                # Stream IDR NAL split into two RFC 6184 FU-A fragments (`PT=96`)
                                idr = idr_nals[0]
                                mid = max(2, len(idr) // 2)
                                nri = idr[0] & 0xE0
                                fu_ind = bytes([nri | 28])
                                frag1 = fu_ind + bytes([0x80 | 5]) + idr[1:mid]
                                frag2 = fu_ind + bytes([0x40 | 5]) + idr[mid:]
                                for seq_i, (frag, m_bit) in enumerate(((frag1, 0), (frag2, 0x80)), start=1):
                                    rtp_hdr = struct.pack(">BBHII", 0x80, m_bit | 96, seq_i, 9000, 0x12345678)
                                    pkt = rtp_hdr + frag
                                    ts.sendall(b"$" + struct.pack(">BH", 0, len(pkt)) + pkt)
                                time.sleep(0.2)
                                return
                finally:
                    rtsp_sock.close()

            t_rtsp = threading.Thread(target=_digest_h264_rtsps_server, daemon=True)
            t_rtsp.start()
            out_h264_jpg = tmp_path / "p2s_digest_h264.jpg"
            cam_info = capture_rtsps_322_jpeg_snapshot(
                host="127.0.0.1",
                port=digest_rtsp_port,
                access_code=rtsp_pw,
                output_path=out_h264_jpg,
                timeout_seconds=6.0,
            )
            t_rtsp.join(timeout=5.0)
            assert cam_info["protocol"] == "rtsps_322"
            assert cam_info["width"] == 320 and cam_info["height"] == 240
            assert out_h264_jpg.is_file()

    # 3. `open_in_bambu_studio=True` launches local Bambu Studio binary detached with the exported `.gcode.3mf`
    fake_bs_log = tmp_path / "bambu_studio_launched.txt"
    fake_bs = tmp_path / "fake_bambu_studio.sh"
    fake_bs.write_text(f'#!/usr/bin/env bash\necho "$1" > "{fake_bs_log}"\n', encoding="utf-8")
    fake_bs.chmod(0o755)
    monkeypatch.setenv("BAMBU_STUDIO_BIN", str(fake_bs))
    monkeypatch.setenv("DISPLAY", ":0")

    exp_bs = export_offline_3mf_bundle(
        slice_sha256=receipt.slice_sha256,
        part_id="TPU01",
        version=1,
        open_in_bambu_studio=True,
        data_dir=data_dir,
    )
    assert exp_bs["bambu_studio_launch"]["opened"] is True
    for _ in range(30):
        if fake_bs_log.is_file() and fake_bs_log.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.05)
    assert fake_bs_log.read_text(encoding="utf-8").strip() == exp_bs["gcode_3mf_export_path"]


def test_m4_p2s_ftps_root_fallback_sdcard_telemetry_and_external_spool_mapping(
    tmp_path: Path,
) -> None:
    import socket
    import ssl
    import threading

    from bambu_runtime.slicer_pipeline.fleet_registry import resolve_printer_model_spec
    from bambu_runtime.transports.ftps_client import upload_gcode_3mf_via_ftps
    from bambu_runtime.transports.mqtt_client import (
        build_project_file_mqtt_command,
        parse_mqtt_print_dict_to_live_state,
    )

    data_dir = tmp_path / "plugin_data_v150"
    receipt = _slice_test_cube(tmp_path, data_dir, "Bambu Lab P2S")
    p2s_spec = resolve_printer_model_spec("Bambu Lab P2S")

    # 1. External spool (`use_ams=False`) on P2S uses Bambu Studio DevMapping.cpp runtime encoding ([-1] + ams_id 255)
    ext_cmd = build_project_file_mqtt_command(
        printer_spec=p2s_spec,
        receipt=receipt.receipt,
        remote_filename="oring.gcode.3mf",
        use_ams=False,
        mapped_global_slots=[],
        ams_mapping2=None,
        remote_path="/oring.gcode.3mf",
    )
    assert ext_cmd["print"]["url"] == "ftp:///oring.gcode.3mf"
    assert ext_cmd["print"]["ams_mapping"] == [-1]
    assert ext_cmd["print"]["ams_mapping2"] == [{"ams_id": 255, "slot_id": 0}]

    # 2. Live MQTT `sdcard: False` surfaces `sdcard_present=False` and proactive USB flash drive guidance
    st_no_usb = parse_mqtt_print_dict_to_live_state(
        {"gcode_state": "FINISH", "sdcard": False},
        printer_id="default",
        printer_name="Bambu Lab P2S",
        printer_spec=p2s_spec,
        serial="22E00A000000999",
    )
    assert st_no_usb.sdcard_present is False
    assert st_no_usb.guidance_message and "sdcard=false" in st_no_usb.guidance_message

    # 3. P2S USB stick where BOTH `CWD /cache` AND `MKD /cache` return 550 (MKD disabled in vsftpd),
    #    falling back cleanly to FTPS root `/` (`STOR <file>.gcode.3mf` -> `remote_path='/<file>.gcode.3mf'`)
    with MockBambuP2SHarness(access_code="RootUsb8") as harness:
        ctx_srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx_srv.load_cert_chain(certfile=str(harness.cert_path), keyfile=str(harness.key_path))
        ctx_srv.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if hasattr(ctx_srv, "num_tickets"):
            ctx_srv.num_tickets = 4

        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(2)
        srv_sock.settimeout(5.0)
        root_ftps_port = srv_sock.getsockname()[1]
        root_stored = bytearray()

        def _root_only_usb_ftps() -> None:
            pasv_s: socket.socket | None = None
            try:
                rc, _ = srv_sock.accept()
                rc.settimeout(5.0)
                with ctx_srv.wrap_socket(rc, server_side=True) as ctrl:
                    if hasattr(ctx_srv, "num_tickets"):
                        ctx_srv.num_tickets = 0
                    ctrl.sendall(b"220 Bambu P2S Root-Only USB vsftpd\r\n")
                    fin = ctrl.makefile("r", encoding="utf-8")
                    while True:
                        ln = fin.readline()
                        if not ln:
                            break
                        parts = ln.strip().split(" ", 1)
                        verb = parts[0].upper()
                        arg = parts[1].strip() if len(parts) > 1 else ""
                        if verb == "USER":
                            ctrl.sendall(b"331 Password.\r\n")
                        elif verb == "PASS":
                            ctrl.sendall(b"230 Login successful.\r\n")
                        elif verb in ("PBSZ", "PROT", "TYPE"):
                            ctrl.sendall(b"200 OK.\r\n")
                        elif verb == "CWD":
                            if arg == "/":
                                ctrl.sendall(b"250 Root.\r\n")
                            else:
                                ctrl.sendall(b"550 No /cache folder.\r\n")
                        elif verb == "MKD":
                            ctrl.sendall(b"550 MKD disabled in vsftpd.\r\n")
                        elif verb == "PASV":
                            pasv_s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                            pasv_s.bind(("127.0.0.1", 0))
                            pasv_s.listen(1)
                            pasv_s.settimeout(5.0)
                            dp = pasv_s.getsockname()[1]
                            ctrl.sendall(f"227 Entering Passive Mode (127,0,0,1,{dp // 256},{dp % 256}).\r\n".encode("ascii"))
                        elif verb == "STOR" and pasv_s is not None:
                            ctrl.sendall(b"150 Ok.\r\n")
                            dr, _ = pasv_s.accept()
                            dr.settimeout(5.0)
                            with ctx_srv.wrap_socket(dr, server_side=True) as dt:
                                while True:
                                    try:
                                        ch = dt.recv(16384)
                                    except (ssl.SSLEOFError, OSError):
                                        break
                                    if not ch:
                                        break
                                    root_stored.extend(ch)
                            pasv_s.close()
                            pasv_s = None
                            ctrl.sendall(b"226 Transfer complete.\r\n")
                        elif verb == "QUIT":
                            ctrl.sendall(b"221 Bye.\r\n")
                            break
            finally:
                if pasv_s is not None:
                    pasv_s.close()
                srv_sock.close()

        t = threading.Thread(target=_root_only_usb_ftps, daemon=True)
        t.start()
        up_root = upload_gcode_3mf_via_ftps(
            host="127.0.0.1",
            port=root_ftps_port,
            access_code="RootUsb8",
            local_gcode_3mf_path=Path(receipt.gcode_3mf_path),
            remote_filename="oring.gcode.3mf",
        )
        t.join(timeout=5.0)
        assert up_root["remote_dir"] == "/"
        assert up_root["remote_path"] == "/oring.gcode.3mf"
        assert len(root_stored) == Path(receipt.gcode_3mf_path).stat().st_size


def test_m4_ftps_strict_openssl3_close_notify_prevents_426_across_tls12_and_tls13(tmp_path: Path) -> None:
    """Verify 400+ KB `.gcode.3mf` FTPS uploads succeed with 226 against strict OpenSSL 3 vsftpd + Bambu Connect URL."""
    import contextlib
    import socket
    import ssl
    import threading

    from bambu_runtime.transports.ftps_client import upload_gcode_3mf_via_ftps
    from bambu_runtime.transports.offline_and_outcomes import build_bambu_connect_import_url

    sample_path = Path("/tmp/cube.gcode.3mf")
    assert (
        build_bambu_connect_import_url(sample_path, "Cube")
        == "bambu-connect://import-file?path=%2Ftmp%2Fcube.gcode.3mf&name=Cube&version=1.0.0"
    )

    large_3mf = tmp_path / "TPU95A_ORING_16x2_5_FLAT0_3_v1.gcode.3mf"
    expected_bytes = b"PK\x03\x04" + (b"G1 X12.345 Y67.890 E0.12345\n" * 15000)
    large_3mf.write_bytes(expected_bytes)
    assert len(expected_bytes) > 400_000

    with MockBambuP2SHarness(access_code="StrictP8") as harness:
        for mode in ("strict_reciprocal", "strict_no_reciprocal", "tls13_only"):
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(certfile=str(harness.cert_path), keyfile=str(harness.key_path))
            ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
            if srv_ctx.options & ignore_eof:
                srv_ctx.options &= ~ignore_eof
            if mode == "tls13_only" and hasattr(ssl, "TLSVersion"):
                srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_3

            ctrl_ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            ctrl_ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            ctrl_ls.bind(("127.0.0.1", 0))
            ctrl_ls.listen(4)
            ctrl_ls.settimeout(5.0)
            cport = ctrl_ls.getsockname()[1]
            received = bytearray()

            def _strict_vsftpd(m: str = mode, ls: socket.socket = ctrl_ls, ctx: ssl.SSLContext = srv_ctx) -> None:
                try:
                    while True:
                        try:
                            raw, _ = ls.accept()
                        except OSError:
                            return
                        raw.settimeout(5.0)
                        try:
                            cs = ctx.wrap_socket(raw, server_side=True)
                        except ssl.SSLError:
                            raw.close()
                            continue
                        with cs:
                            cs.sendall(b"220 Bambu strict vsftpd\r\n")
                            pasv_ls: socket.socket | None = None
                            buf = b""
                            try:
                                while True:
                                    chunk = cs.recv(1024)
                                    if not chunk:
                                        break
                                    buf += chunk
                                    while b"\r\n" in buf:
                                        line, buf = buf.split(b"\r\n", 1)
                                        cmd = line.decode("utf-8", errors="replace").strip()
                                        u = cmd.upper()
                                        if u.startswith("USER"):
                                            cs.sendall(b"331 Password.\r\n")
                                        elif u.startswith("PASS"):
                                            cs.sendall(b"230 Login successful.\r\n")
                                        elif u.startswith(("PBSZ", "PROT", "TYPE")):
                                            cs.sendall(b"200 OK.\r\n")
                                        elif u.startswith("CWD"):
                                            cs.sendall(b"250 Directory changed.\r\n")
                                        elif u == "PASV":
                                            pasv_ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                                            pasv_ls.bind(("127.0.0.1", 0))
                                            pasv_ls.listen(1)
                                            pasv_ls.settimeout(5.0)
                                            pp = pasv_ls.getsockname()[1]
                                            cs.sendall(
                                                f"227 Entering Passive Mode (127,0,0,1,{pp >> 8},{pp & 255}).\r\n".encode(
                                                    "ascii"
                                                )
                                            )
                                        elif u.startswith("STOR") and pasv_ls is not None:
                                            cs.sendall(b"150 Ok to send data.\r\n")
                                            draw, _ = pasv_ls.accept()
                                            draw.settimeout(5.0)
                                            ds = ctx.wrap_socket(draw, server_side=True)
                                            if not ds.session_reused:
                                                ds.close()
                                                pasv_ls.close()
                                                pasv_ls = None
                                                cs.sendall(b"522 SSL session reuse required.\r\n")
                                                continue
                                            received.clear()
                                            clean_eof = False
                                            try:
                                                while True:
                                                    b = ds.recv(65536)
                                                    if not b:
                                                        clean_eof = True
                                                        break
                                                    received.extend(b)
                                                if m == "strict_reciprocal":
                                                    with contextlib.suppress(Exception):
                                                        ds.unwrap()
                                            except Exception:
                                                clean_eof = False
                                            finally:
                                                with contextlib.suppress(Exception):
                                                    ds.close()
                                                pasv_ls.close()
                                                pasv_ls = None
                                            if clean_eof and len(received) == len(expected_bytes):
                                                cs.sendall(b"226 Transfer complete.\r\n")
                                            else:
                                                cs.sendall(b"426 Failure reading network stream.\r\n")
                                        elif u == "QUIT":
                                            cs.sendall(b"221 Goodbye.\r\n")
                                            return
                            finally:
                                if pasv_ls is not None:
                                    pasv_ls.close()
                        return
                finally:
                    with contextlib.suppress(OSError):
                        ls.close()

            t = threading.Thread(target=_strict_vsftpd, daemon=True)
            t.start()
            res = upload_gcode_3mf_via_ftps(
                host="127.0.0.1",
                port=cport,
                access_code="StrictP8",
                local_gcode_3mf_path=large_3mf,
            )
            t.join(timeout=5.0)
            assert res["ftp_response"].startswith("226")
            assert res["bytes_uploaded"] == len(expected_bytes)
            assert bytes(received) == expected_bytes


