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
