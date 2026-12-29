"""Tier 1 Happy-Path Opaque-Box E2E Tests for Multi-Transport, Camera, Local Bridge, MCP & UI F12–F16 (28 tests)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import threading

import pytest

from tests.e2e.helpers import (
    CANONICAL_14_TOOLS,
    LOCAL_BRIDGE_SCRIPT,
    PLUGIN_ROOT,
    LocalBridgeDaemon,
    PluginRootSnapshot,
    assert_cli_ok,
    assert_no_secret_leak,
    inspect_jpeg,
    resolve_host_python,
    run_cli_tool,
    run_install_global,
    write_binary_stl_box,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


# ---------------------------------------------------------------------------
# F12 — LAN SSDP Auto-Discovery & Implicit FTPS (:990) Uploader (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_ssdp_discover_printers_parses_single_p2s_responder(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness(
        serial="01P00A451800777",
        printer_name="StudioP2S",
        model_id="N7",
        connect_mode="lan",
    ) as harness:
        res = assert_cli_ok(
            cli_runner(
                "bambu_discover_printers",
                {"timeout_seconds": 0.6, "ssdp_port": harness.ssdp_port},
            )
        )
    assert res["count"] == 1
    p = res["printers"][0]
    assert p["ip"] == "127.0.0.1"
    assert p["model_id"] == "N7"
    assert p["name"] == "StudioP2S"
    assert p["connect_mode"] == "lan"
    assert "01P00A451800777" not in p["serial_masked"]
    assert "*" in p["serial_masked"]


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_ssdp_discover_multiple_bambu_printers_deduplicated_by_usn(
    cli_runner, plugin_root_guard
) -> None:
    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.bind(("127.0.0.1", 0))
    port = udp_sock.getsockname()[1]
    udp_sock.settimeout(15.0)
    ready = threading.Event()

    def _responder() -> None:
        try:
            ready.set()
            _, addr = udp_sock.recvfrom(4096)
            pkts = [
                (
                    "HTTP/1.1 200 OK\r\nLocation: 127.0.0.1\r\nUSN: 01P00A451800111\r\n"
                    "DevName.bambulab.com: AlphaP2S\r\nDevModel.bambulab.com: N7\r\n"
                    "DevConnect.bambulab.com: lan\r\n\r\n"
                ),
                (
                    "HTTP/1.1 200 OK\r\nLocation: 127.0.0.1\r\nUSN: 01P00A451800111\r\n"
                    "DevName.bambulab.com: AlphaP2S\r\nDevModel.bambulab.com: N7\r\n"
                    "DevConnect.bambulab.com: lan\r\n\r\n"
                ),
                (
                    "HTTP/1.1 200 OK\r\nLocation: 127.0.0.1\r\nUSN: 01S00C331100222\r\n"
                    "DevName.bambulab.com: BetaP1S\r\nDevModel.bambulab.com: C12\r\n"
                    "DevConnect.bambulab.com: lan\r\n\r\n"
                ),
            ]
            for p in pkts:
                udp_sock.sendto(p.encode("ascii"), addr)
        except OSError:
            pass
        finally:
            udp_sock.close()

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    ready.wait(timeout=2.0)
    res = assert_cli_ok(cli_runner("bambu_discover_printers", {"timeout_seconds": 1.0, "ssdp_port": port}))
    t.join(timeout=2.0)
    assert res["count"] == 2
    assert {p["model_id"] for p in res["printers"]} == {"N7", "C12"}


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_implicit_ftps_upload_authenticates_bblp_and_reuses_tls_session_on_pasv(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ftps_cube.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = sliced["slice_sha256"]
    disk_bytes = Path(sliced["gcode_3mf_path"]).read_bytes()

    with MockBambuP2SHarness(require_ftps_session_reuse=True) as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        job = assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "human_confirmed": True},
                env_overrides=env,
            )
        )
        assert job["dispatched"] is True
        assert harness.ftps.session_reuse_rejections == 0
        assert len(harness.uploaded_files) == 1
        uploaded_bytes = next(iter(harness.uploaded_files.values()))
        assert hashlib.sha256(uploaded_bytes).hexdigest() == sha
        assert uploaded_bytes == disk_bytes


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_ftps_storbinary_no_unwrap_completes_cleanly_without_close_notify_hang(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    import time

    stl = write_binary_stl_box(tmp_path / "fast_stor.stl", sx=18.0, sy=18.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        t0 = time.monotonic()
        job = assert_cli_ok(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
        )
        elapsed = time.monotonic() - t0
    assert job["dispatched"] is True
    assert elapsed < 4.0


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_ftps_remote_filename_sanitized_to_clean_cache_ascii_slug(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "Kabel Halterung ÄÖÜ #1.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert_cli_ok(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
        )
        remote_keys = list(harness.uploaded_files.keys())
    assert len(remote_keys) == 1
    assert remote_keys[0].startswith("/cache/")
    assert not remote_keys[0].startswith("/cache/cache/")
    fname = remote_keys[0][len("/cache/") :]
    assert re.fullmatch(r"^[A-Za-z0-9._-]+\.gcode\.3mf$", fname) is not None


# ---------------------------------------------------------------------------
# F13 — LAN TLS MQTT (:8883) Control, Telemetry, AMS Pre-Flight & HMS (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_mqtt_pushall_and_delta_report_deep_merge_preserves_omitted_fields(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        harness.set_gcode_state("IDLE", nozzle_temper=215.0, bed_temper=60.0)
        harness.set_ams_trays(
            [
                {"id": 0, "tray_type": "PLA"},
                {"id": 1, "tray_type": "PLA"},
                {"id": 2, "tray_type": "PETG"},
                {"id": 3, "tray_type": "ASA"},
            ]
        )
        harness.mqtt.queue_delta_after_pushall({"mc_percent": 42, "gcode_state": "RUNNING"})
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))

    assert st["progress_pct"] == 42
    assert st["gcode_state"] == "RUNNING"
    assert st["nozzle_temp_c"] == pytest.approx(215.0)
    assert st["bed_temp_c"] == pytest.approx(60.0)
    assert len(st["ams_trays"]) == 4
    assert st["developer_mode_ready"] is True


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_p2s_project_file_uses_3_slash_ftp_url_ams_mapping2_and_int_cali_flags(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p2s_pf.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        harness.set_ams_trays(
            [
                {"id": 0, "tray_type": "PLA"},
                {"id": 1, "tray_type": "PLA"},
                {"id": 2, "tray_type": "PLA"},
            ]
        )
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {
                    "slice_sha256": sha,
                    "use_ams": True,
                    "ams_slot_mapping": [2],
                    "bed_leveling": False,
                    "flow_cali": True,
                    "human_confirmed": True,
                },
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]

    assert pf["url"].startswith("ftp:///cache/")
    assert pf["bed_leveling"] is False
    assert pf["auto_bed_leveling"] == 0
    assert pf["flow_cali"] is True
    assert pf["extrude_cali_flag"] == 1
    assert pf["ams_mapping"] == [2]
    assert pf["ams_mapping2"] == [{"ams_id": 0, "slot_id": 2}]


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_legacy_x1c_p1s_project_file_uses_sdcard_url_and_5_elem_ams_mapping(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p1s_pf.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "printer_model": "Bambu Lab P1S"})
    )["slice_sha256"]

    with MockBambuP2SHarness(printer_model="Bambu Lab P1S", model_id="C12") as harness:
        harness.set_ams_trays([{"id": 0, "tray_type": "PLA"}, {"id": 1, "tray_type": "PLA"}])
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab P1S"),
                env_overrides=env,
            )
        )
        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {
                    "slice_sha256": sha,
                    "use_ams": True,
                    "ams_slot_mapping": [1],
                    "human_confirmed": True,
                },
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]

    assert pf["url"].startswith("file:///sdcard/cache/")
    assert len(pf["ams_mapping"]) >= 5
    assert pf["ams_mapping"][0] == 1
    assert pf["ams_mapping"][1:] == [-1, -1, -1, -1]


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_external_spool_vt_tray_254_dispatch_when_use_ams_false(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ext_spool.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        harness.set_external_spool(tray_type="PLA")
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        assert st["external_spool"] is not None
        assert st["external_spool"]["global_tray_id"] == 254

        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "use_ams": False, "human_confirmed": True},
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]
    assert pf["use_ams"] is False


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_control_print_qos1_pause_resume_stop_speed_led_and_skip_objects(
    cli_runner, plugin_root_guard
) -> None:
    seq = [
        ("pause", None),
        ("resume", None),
        ("set_speed", 3),
        ("light_on", None),
        ("light_off", None),
        ("skip_objects", [206]),
        ("stop", None),
    ]
    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        for act, val in seq:
            args = {"action": act} if val is None else {"action": act, "value": val}
            assert_cli_ok(cli_runner("bambu_control_print", args, env_overrides=env))
        ctrls = list(harness.received_controls)

    assert len(ctrls) == 7
    by_cmd = [c["command"] for c in ctrls]
    assert "pause" in by_cmd and "resume" in by_cmd and "stop" in by_cmd
    assert "print_speed" in by_cmd and "skip_objects" in by_cmd and "ledctrl" in by_cmd
    for c in ctrls:
        if c["command"] in ("pause", "resume", "stop"):
            assert c["qos"] == 1


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_hms_64bit_hex_decoder_formats_code_severity_module_and_wiki_url(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        harness.inject_hms_fault(0x07002000, 0x00020001)
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))

    f0 = st["hms_faults"][0]
    assert f0["hms_code"] == "0700_2000_0002_0001"
    assert f0["severity"] == "serious"
    assert f0["module"] == "ams"
    assert f0["wiki_url"] == "https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/0700_2000_0002_0001"


# ---------------------------------------------------------------------------
# F14 — Dual-Protocol Printer Camera Snapshot Client (:322 & :6000) (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_p2s_rtsps_322_camera_snapshot_writes_valid_jpeg(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
    assert cam["available"] is True
    assert cam["protocol"] == "rtsps_322"
    info = inspect_jpeg(cam["snapshot_path"])
    assert info["width"] > 0 and info["height"] > 0


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_p1s_tls_6000_binary_auth_and_16_byte_le_header_snapshot(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness(printer_model="Bambu Lab P1S", model_id="C12") as harness:
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab P1S"),
                env_overrides=env,
            )
        )
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert harness.tls6000.frames_sent >= 1
    assert cam["protocol"] == "tls_6000"
    info = inspect_jpeg(cam["snapshot_path"])
    assert info["width"] == cam["width"] and info["height"] == cam["height"]


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_a1_mini_and_x1c_auto_select_correct_camera_protocol(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_id="a1m", printer_model="Bambu Lab A1 Mini"),
                env_overrides=env,
            )
        )
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_id="x1c", printer_model="Bambu Lab X1C"),
                env_overrides=env,
            )
        )
        cam_a1m = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {"printer_id": "a1m"}, env_overrides=env))
        cam_x1c = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {"printer_id": "x1c"}, env_overrides=env))

    assert cam_a1m["protocol"] == "tls_6000"
    assert cam_x1c["protocol"] == "rtsps_322"


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_custom_output_path_writes_snapshot_to_requested_file(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    target = tmp_path / "bed_check.jpg"
    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        cam = assert_cli_ok(
            cli_runner("bambu_capture_camera_snapshot", {"output_path": str(target)}, env_overrides=env)
        )
    assert cam["snapshot_path"] == str(target.resolve())
    assert target.is_file() and inspect_jpeg(target)["scan_bytes"] > 0


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_offline_3mf_mode_returns_clean_unavailable_camera_status(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_ok(cli_runner("bambu_configure_printer", {"transport_mode": "offline_3mf"}))
    cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}))
    assert cam["available"] is False
    assert cam["transport_mode"] == "offline_3mf"


# ---------------------------------------------------------------------------
# F15 — Multi-Transport Switcher, Local Bridge, Air-Gap & gedruckt (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_local_bridge_daemon_relays_authenticated_state_and_camera(
    cli_runner, plugin_root_guard
) -> None:
    tok = "brg_live_token_1"
    with MockBambuP2SHarness() as harness:
        with LocalBridgeDaemon(harness, bridge_token=tok) as bridge:
            env = {"BAMBU_BRIDGE_TOKEN": tok}
            assert_cli_ok(
                cli_runner(
                    "bambu_configure_printer",
                    {"transport_mode": "local_bridge", "bridge_url": bridge.url},
                    env_overrides=env,
                )
            )
            st_cli = cli_runner("bambu_get_printer_state", {}, env_overrides=env)
            st = assert_cli_ok(st_cli)
            cam_cli = cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env)
            cam = assert_cli_ok(cam_cli)

    assert st["connected"] is True and st["transport_mode"] == "local_bridge"
    assert cam["available"] is True and inspect_jpeg(cam["snapshot_path"])["width"] > 0
    assert_no_secret_leak(st_cli.stdout + cam_cli.stdout, [tok])


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_local_bridge_relays_end_to_end_print_dispatch(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "brg_cube.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    tok = "brg_print_tok_22"

    with MockBambuP2SHarness() as harness:
        with LocalBridgeDaemon(harness, bridge_token=tok) as bridge:
            env = {"BAMBU_BRIDGE_TOKEN": tok}
            assert_cli_ok(
                cli_runner(
                    "bambu_configure_printer",
                    {"transport_mode": "local_bridge", "bridge_url": bridge.url},
                    env_overrides=env,
                )
            )
            job = assert_cli_ok(
                cli_runner(
                    "bambu_start_print",
                    {"slice_sha256": sha, "human_confirmed": True},
                    env_overrides=env,
                )
            )
        assert len(harness.uploaded_files) == 1
        assert len(harness.received_project_files) == 1
    assert job["dispatched"] is True and job["transport_mode"] == "local_bridge"


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_export_offline_3mf_writes_firma_druckdateien_gcode_3mf_and_stl(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p007.stl", sx=24.0, sy=24.0, sz=12.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    exp = assert_cli_ok(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sha, "part_id": "P007", "version": 1})
    )
    f_3mf = plugin_data_dir / "druckdateien" / "P007_v1.gcode.3mf"
    f_stl = plugin_data_dir / "druckdateien" / "P007_v1.stl"
    assert f_3mf.is_file() and f_stl.is_file()
    assert exp["gcode_3mf_export_path"] == str(f_3mf.resolve())
    assert hashlib.sha256(f_3mf.read_bytes()).hexdigest() == sha


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_record_print_outcome_gedruckt_ok_parses_1h50_and_updates_calibration(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "cal.stl", sx=25.0, sy=25.0, sz=15.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    out = assert_cli_ok(
        cli_runner(
            "bambu_record_print_outcome",
            {
                "job_id": "P007",
                "status": "ok",
                "actual_weight_g": 41.0,
                "actual_duration_str": "1h50",
                "slice_sha256": sha,
            },
        )
    )
    assert out["duration_minutes"] == pytest.approx(110.0)
    assert out["actual_weight_g"] == pytest.approx(41.0)
    assert out["running_weight_calibration_multiplier"] is not None
    hist = (plugin_data_dir / "print_history.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(hist) == 1


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_record_print_outcome_gedruckt_fehl_returns_targeted_remediation(
    cli_runner, plugin_root_guard
) -> None:
    out = assert_cli_ok(
        cli_runner(
            "bambu_record_print_outcome",
            {
                "job_id": "P008",
                "status": "fehl",
                "actual_weight_g": 12.0,
                "actual_duration_str": "0h25",
                "failure_mode": "bed_adhesion",
                "dimensional_delta_mm": -0.2,
            },
        )
    )
    joined = " ".join(out["remediation_advice"]).lower()
    assert "brim" in joined and "pei" in joined
    assert "clearance" in joined or "compensation" in joined


@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_transport_mode_runtime_switch_offline_to_lan_to_cloud_readonly(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_ok(cli_runner("bambu_configure_printer", {"transport_mode": "offline_3mf"}))
    assert assert_cli_ok(cli_runner("bambu_get_printer_state", {}))["transport_mode"] == "offline_3mf"

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))["transport_mode"] == "lan_direct"

    assert_cli_ok(cli_runner("bambu_configure_printer", {"transport_mode": "cloud_readonly"}))
    assert assert_cli_ok(cli_runner("bambu_get_printer_state", {}))["transport_mode"] == "cloud_readonly"


# ---------------------------------------------------------------------------
# F16 — FastMCP Server, Zero-CDN 3D/Safety UI, Skills & Installer (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_mcp_stdio_initialize_and_tools_list_exposes_all_14_tools_with_ui_meta(
    mcp_stdio_client_factory, plugin_root_guard
) -> None:
    client = mcp_stdio_client_factory()
    tools = client.list_tools()
    assert tuple(t["name"] for t in tools) == CANONICAL_14_TOOLS
    by_name = {t["name"]: t for t in tools}
    for t in tools:
        assert t["inputSchema"]["type"] == "object"
    assert by_name["bambu_ingest_and_verify_model"]["_meta"]["ui"]["resourceUri"] == "ui://bambu-lab/studio-viewer"
    assert ".3mf" in by_name["bambu_auto_slice_and_audit"]["_meta"]["extensions"]


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_mcp_stdio_resources_list_and_read_sep1865_ui_apps(
    mcp_stdio_client_factory, plugin_root_guard
) -> None:
    client = mcp_stdio_client_factory()
    res_list = client.list_resources()
    uris = {r["uri"]: r for r in res_list}
    for target in ("ui://bambu-lab/studio-viewer", "ui://bambu-lab/safety-card"):
        assert target in uris
        assert "text/html;profile=mcp-app" in uris[target]["mimeType"]
        contents = client.read_resource(target)
        html_doc = contents[0]["text"]
        assert len(html_doc) > 400
        urls = re.findall(r"https?://[^\s\"'<>]+", html_doc)
        assert urls == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_render_ui_preview_plate_viewer_3d_zero_cdn_csp_and_420px_budget(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ui_box.stl", sx=28.0, sy=20.0, sz=14.0)
    art = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl)}))
    ui = assert_cli_ok(
        cli_runner("bambu_render_ui_preview", {"mode": "plate_viewer_3d", "model_artifact_json": art})
    )
    html_doc = Path(ui["html_path"]).read_text(encoding="utf-8")
    urls = re.findall(r"https?://[^\s\"'<>]+", html_doc)
    assert urls == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]
    assert "100vh" not in html_doc and "h-screen" not in html_doc
    assert "themechange" in html_doc and "<canvas" in html_doc
    for label in ("Iso", "Top", "Front", "Overhang"):
        assert label in html_doc
    assert ui["max_height_px"] <= 420


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_render_ui_preview_safety_approval_card_embeds_preview_metrics_and_checklist(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "card_box.stl", sx=25.0, sy=25.0, sz=12.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    ui = assert_cli_ok(cli_runner("bambu_render_ui_preview", {"mode": "safety_approval_card", "slice_sha256": sha}))
    html_doc = Path(ui["html_path"]).read_text(encoding="utf-8")
    urls = re.findall(r"https?://[^\s\"'<>]+", html_doc)
    assert urls == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]
    assert "data:image/png;base64," in html_doc
    assert "Bambu Lab P2S" in html_doc
    assert "PLA" in html_doc
    assert "CLEAR" in html_doc


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_all_three_skill_md_files_have_valid_yaml_frontmatter_and_runbooks(
    plugin_root_guard,
) -> None:
    for sname in ("bambu-design-to-print", "bambu-dfm-and-slicing", "bambu-printer-connect"):
        p = PLUGIN_ROOT / "skills" / sname / "SKILL.md"
        assert p.is_file()
        txt = p.read_text(encoding="utf-8")
        assert txt.startswith("---\n")
        _, front, body = txt.split("---\n", 2)
        assert f"name: {sname}" in front and "description:" in front
        assert len(body.strip().encode("utf-8")) > 300

    assert LOCAL_BRIDGE_SCRIPT.is_file()
    proc = subprocess.run(
        [resolve_host_python(), str(LOCAL_BRIDGE_SCRIPT), "--help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10.0,
        check=False,
    )
    assert proc.returncode == 0 and "--port" in proc.stdout


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_install_global_sh_dry_run_and_target_dir_standalone_execution(
    tmp_path: Path, plugin_root_guard
) -> None:
    target = tmp_path / "global_bambu"
    dry = run_install_global(["--target-dir", str(target), "--dry-run"])
    assert dry.returncode == 0
    assert not target.exists()

    real = run_install_global(["--target-dir", str(target)])
    assert real.returncode == 0
    for rel in ("plugin.json", "mcp_config.json", "hooks.json", "assets/logo.svg", "rules/AGENTS.md"):
        assert (target / rel).is_file()

    iso_data = tmp_path / "iso_data"
    installed_srv = target / "scripts" / "bambu_mcp_server.py"
    res = assert_cli_ok(run_cli_tool("bambu_setup_environment", {}, data_dir=iso_data, script_path=installed_srv))
    assert res["ready"] is True
    _ = PluginRootSnapshot
