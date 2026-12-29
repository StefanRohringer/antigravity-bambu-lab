"""Tier 2 Boundary, Protocol-Pitfall & Security E2E Tests for Multi-Transport, MCP & UI F12–F16 (28 tests)."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

import pytest

from tests.e2e.helpers import (
    LocalBridgeDaemon,
    assert_cli_error,
    assert_cli_ok,
    assert_no_secret_leak,
    create_gdrive_cli_shim,
    run_install_global,
    write_binary_stl_box,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


# ---------------------------------------------------------------------------
# F12 — LAN SSDP Auto-Discovery & Implicit FTPS (:990) Uploader Bounds (5)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_bound_ssdp_timeout_with_no_responders_returns_empty_list_cleanly(
    cli_runner, plugin_root_guard
) -> None:
    idle_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    idle_sock.bind(("127.0.0.1", 0))
    idle_port = idle_sock.getsockname()[1]
    try:
        t0 = time.monotonic()
        res = assert_cli_ok(
            cli_runner("bambu_discover_printers", {"timeout_seconds": 0.3, "ssdp_port": idle_port})
        )
        elapsed = time.monotonic() - t0
    finally:
        idle_sock.close()
    assert res["printers"] == []
    assert elapsed < 2.5


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_bound_ssdp_ignores_non_bambu_upnp_and_malformed_packets(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness(model_id="N7") as harness:
        harness.ssdp.inject_garbage_prefix = True
        res = assert_cli_ok(
            cli_runner("bambu_discover_printers", {"timeout_seconds": 0.6, "ssdp_port": harness.ssdp_port})
        )
    assert res["count"] == 1
    assert res["printers"][0]["model_id"] == "N7"


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_bound_ftps_530_wrong_access_code_aborts_before_mqtt_project_file(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ftps530.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness(access_code="Wrong999") as harness:
        # Set FTPS server password to Right123 so MQTT pre-flight passes and FTPS triggers 530 Login incorrect
        harness.ftps.access_code = "Right123"
        env = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": "Wrong999"})
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        cli_res = cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
        assert_cli_error(cli_res, expected_exit=2)
        assert_no_secret_leak(cli_res.stdout + cli_res.stderr, ["Wrong999"])
        assert len(harness.received_project_files) == 0
        assert harness.ftps.auth_failures >= 1


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_bound_ftps_522_session_reuse_rejection_handled_cleanly(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ftps522.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        # Custom Implicit FTPS stub emitting 522 SSL session reuse rejection on STOR
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(harness.cert_path), keyfile=str(harness.key_path))
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(4)
        srv_sock.settimeout(15.0)
        ftps_522_port = srv_sock.getsockname()[1]

        def _ftps_522_worker() -> None:
            try:
                raw_c, _ = srv_sock.accept()
                with ctx.wrap_socket(raw_c, server_side=True) as c:
                    c.settimeout(5.0)
                    c.sendall(b"220 vsftpd\r\n")
                    pasv_sock: socket.socket | None = None
                    while True:
                        data = c.recv(1024)
                        if not data:
                            break
                        cmd = data.decode("ascii", errors="ignore").strip().upper()
                        if cmd.startswith("USER"):
                            c.sendall(b"331 Password required\r\n")
                        elif cmd.startswith("PASS"):
                            c.sendall(b"230 Login successful\r\n")
                        elif cmd.startswith(("PBSZ", "PROT", "TYPE")):
                            c.sendall(b"200 OK\r\n")
                        elif cmd.startswith("CWD"):
                            c.sendall(b"250 Directory changed\r\n")
                        elif cmd.startswith("PASV"):
                            pasv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                            pasv_sock.bind(("127.0.0.1", 0))
                            pasv_sock.listen(1)
                            dp = pasv_sock.getsockname()[1]
                            c.sendall(f"227 Entering Passive Mode (127,0,0,1,{dp >> 8},{dp & 0xFF}).\r\n".encode("ascii"))
                        elif cmd.startswith("STOR"):
                            if pasv_sock is not None:
                                pasv_sock.close()
                            c.sendall(b"522 SSL connection failed: session reuse required.\r\n")
                            break
                        else:
                            c.sendall(b"200 OK\r\n")
            except Exception:
                pass
            finally:
                srv_sock.close()

        t = threading.Thread(target=_ftps_522_worker, daemon=True)
        t.start()

        cfg_args = harness.configure_args()
        cfg_args["ftps_port"] = ftps_522_port
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", cfg_args, env_overrides=env))
        err = assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )
        t.join(timeout=3.0)
        assert "522" in err["message"] or "session reuse" in err["message"].lower()
        assert len(harness.received_project_files) == 0


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_bound_ftps_550_p2s_cloud_mode_locked_chroot_surfaces_lan_only_guidance(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ftps550.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness(cloud_chroot_locked=True) as harness:
        # Lock /cache too so CWD /cache triggers 550 Permission denied
        harness.ftps.directories.discard("/cache")
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        err = assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )
        assert "LAN Only Mode" in err["message"] and "Developer Mode" in err["message"]


# ---------------------------------------------------------------------------
# F13 — LAN TLS MQTT (:8883) Control, Telemetry, AMS & HMS Boundaries (6)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_developer_mode_off_fun_bit_0x20000000_blocks_start_print(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "devoff.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness(developer_mode=False) as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        assert st["developer_mode_ready"] is False
        assert st["signature_required"] is True
        assert st["guidance_message"] and "Developer Mode" in st["guidance_message"]

        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )
        assert len(harness.uploaded_files) == 0
        assert len(harness.received_project_files) == 0


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_ams_empty_slot_or_out_of_range_index_blocks_print_preventing_stg_cur_77_hang(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ams_empty.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        harness.set_ams_trays([{"id": 0, "tray_type": "PLA"}, {"id": 1, "tray_type": ""}])
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        for bad_map in ([1], [4]):
            assert_cli_error(
                cli_runner(
                    "bambu_start_print",
                    {
                        "slice_sha256": sha,
                        "use_ams": True,
                        "ams_slot_mapping": bad_map,
                        "human_confirmed": True,
                    },
                    env_overrides=env,
                ),
                expected_exit=2,
            )
        assert len(harness.received_project_files) == 0


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_ams_filament_type_mismatch_pla_slice_vs_petg_tray_rejected(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ams_mis.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        harness.set_ams_trays([{"id": 0, "tray_type": "PETG"}])
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        err = assert_cli_error(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "use_ams": True, "ams_slot_mapping": [0], "human_confirmed": True},
                env_overrides=env,
            ),
            expected_exit=2,
        )
        assert "PETG" in err["message"] and "PLA" in err["message"]


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_busy_printer_running_or_fatal_hms_fault_blocks_new_print(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "busy.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))

        harness.set_gcode_state("RUNNING", mc_percent=50)
        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )

        harness.set_gcode_state("IDLE")
        harness.inject_hms_fault(0x03001000, 0x00010002)  # severity 1 == fatal
        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_start_print_without_human_confirmed_true_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "no_hc.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    assert_cli_error(
        cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": False}),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_bound_control_print_invalid_action_invalid_speed_5_and_remain_minus_1_ams(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_error(cli_runner("bambu_control_print", {"action": "self_destruct"}), expected_exit=2)
    assert_cli_error(cli_runner("bambu_control_print", {"action": "set_speed", "value": 5}), expected_exit=2)
    assert_cli_error(cli_runner("bambu_control_print", {"action": "skip_objects", "value": []}), expected_exit=2)

    with MockBambuP2SHarness() as harness:
        harness.set_ams_trays([{"id": 0, "tray_type": "PLA", "remain": -1}])
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
    assert st["ams_trays"][0]["remain_pct"] == -1


# ---------------------------------------------------------------------------
# F14 — Dual-Protocol Printer Camera Snapshot Boundaries (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_bound_rtsps_ipcam_disabled_on_h2d_p2s_surfaces_liveview_toggle_guidance(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        harness.mqtt.set_rtsp_url("disable")
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        err = assert_cli_error(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env), expected_exit=2)
    assert "LAN Mode Liveview" in err["message"]


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_bound_tls_6000_wrong_access_code_disconnect_handled_cleanly(
    cli_runner, plugin_root_guard
) -> None:
    wrong_pw = "BadCam88"
    with MockBambuP2SHarness(access_code="RealCam1", printer_model="Bambu Lab P1S", model_id="C12") as harness:
        env = harness.env_vars(camera_protocol="tls_6000", extra={"BAMBU_LAN_ACCESS_CODE": wrong_pw})
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab P1S"),
                env_overrides=env,
            )
        )
        cli_res = cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env)
        assert_cli_error(cli_res, expected_exit=2)
        assert_no_secret_leak(cli_res.stdout + cli_res.stderr, [wrong_pw])


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_bound_tls_6000_truncated_jpeg_missing_ffd9_eoi_rejected(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    out_jpg = tmp_path / "trunc_cam.jpg"
    with MockBambuP2SHarness(printer_model="Bambu Lab P1S", model_id="C12") as harness:
        harness.tls6000.truncate_frame_bytes = 120
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab P1S"),
                env_overrides=env,
            )
        )
        assert_cli_error(
            cli_runner("bambu_capture_camera_snapshot", {"output_path": str(out_jpg)}, env_overrides=env),
            expected_exit=2,
        )
    assert not out_jpg.exists()


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_bound_camera_socket_stall_times_out_within_bounded_deadline(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness(printer_model="Bambu Lab P1S", model_id="C12") as harness:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(harness.cert_path), keyfile=str(harness.key_path))
        stall_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        stall_sock.bind(("127.0.0.1", 0))
        stall_sock.listen(2)
        stall_sock.settimeout(8.0)
        stall_port = stall_sock.getsockname()[1]

        def _staller() -> None:
            try:
                c, _ = stall_sock.accept()
                with ctx.wrap_socket(c, server_side=True) as sc:
                    sc.recv(80)
                    time.sleep(6.5)
            except Exception:
                pass
            finally:
                stall_sock.close()

        t = threading.Thread(target=_staller, daemon=True)
        t.start()

        cfg = harness.configure_args(printer_model="Bambu Lab P1S")
        cfg["camera_port"] = stall_port
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(cli_runner("bambu_configure_printer", cfg, env_overrides=env))
        t0 = time.monotonic()
        err = assert_cli_error(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env), expected_exit=2)
        elapsed = time.monotonic() - t0
        t.join(timeout=2.0)

    assert elapsed < 10.0
    assert "TIMEOUT" in err["error_code"]


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_bound_rtsps_401_unauthorized_redacts_url_credentials(
    cli_runner, plugin_root_guard
) -> None:
    bad_pw = "CamPass77"
    with MockBambuP2SHarness(access_code="RealPass1") as harness:
        # Disconnect MQTT port so RTSPS 401 is tested directly
        cfg = harness.configure_args()
        cfg["mqtt_port"] = 1
        env = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": bad_pw})
        assert_cli_ok(cli_runner("bambu_configure_printer", cfg, env_overrides=env))
        cli_res = cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env)
        assert_cli_error(cli_res, expected_exit=2)
        assert_no_secret_leak(cli_res.stdout + cli_res.stderr, [bad_pw])


# ---------------------------------------------------------------------------
# F15 — Multi-Transport Switcher, Local Bridge, Air-Gap & gedruckt Bounds (6)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_local_bridge_rejects_missing_or_wrong_bearer_token_401(
    cli_runner, plugin_root_guard
) -> None:
    with MockBambuP2SHarness() as harness:
        with LocalBridgeDaemon(harness, bridge_token="CorrectBridgeToken") as bridge:
            # 1) Direct unauthenticated HTTP GET -> 401
            req = urllib.request.Request(f"{bridge.url}/v1/state")
            with pytest.raises(urllib.error.HTTPError) as http_exc:
                urllib.request.urlopen(req, timeout=5.0)
            assert http_exc.value.code in (401, 403)

            # 2) Wrong Bearer token via plugin CLI -> exit 2 + redacted
            wrong = "WrongBridgeToken"
            env = {"BAMBU_BRIDGE_TOKEN": wrong}
            assert_cli_ok(
                cli_runner(
                    "bambu_configure_printer",
                    {"transport_mode": "local_bridge", "bridge_url": bridge.url},
                    env_overrides=env,
                )
            )
            cli_res = cli_runner("bambu_get_printer_state", {}, env_overrides=env)
            assert_cli_error(cli_res, expected_exit=2)
            assert_no_secret_leak(cli_res.stdout + cli_res.stderr, [wrong])


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_cloud_readonly_transport_blocks_start_print_and_control_print(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "cld.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    assert_cli_ok(cli_runner("bambu_configure_printer", {"transport_mode": "cloud_readonly"}))

    err = assert_cli_error(
        cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}),
        expected_exit=2,
    )
    assert "lan_direct" in err["message"] and "offline_3mf" in err["message"]
    assert_cli_error(cli_runner("bambu_control_print", {"action": "pause"}), expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_export_offline_3mf_rejects_path_traversal_part_id_and_bad_version(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "exp_b.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    assert_cli_error(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sha, "part_id": "../../evil", "version": 1}),
        expected_exit=2,
    )
    assert_cli_error(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sha, "part_id": "P007", "version": 0}),
        expected_exit=2,
    )
    assert not (tmp_path / "evil_v1.gcode.3mf").exists()


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_export_offline_3mf_rejects_tampered_or_unknown_slice_sha256(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    assert_cli_error(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": "f" * 64, "part_id": "P009"}),
        expected_exit=2,
    )

    stl = write_binary_stl_box(tmp_path / "tamp_exp.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    gpath = Path(sliced["gcode_3mf_path"])
    raw = bytearray(gpath.read_bytes())
    raw[-1] ^= 0x55
    gpath.write_bytes(bytes(raw))

    assert_cli_error(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sliced["slice_sha256"], "part_id": "P009"}),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_record_print_outcome_rejects_invalid_status_negative_weight_and_unparseable_duration(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    for bad in (
        {"job_id": "J1", "status": "maybe"},
        {"job_id": "J1", "status": "ok", "actual_weight_g": -15.0},
        {"job_id": "J1", "status": "ok", "actual_duration_str": "not_a_time"},
    ):
        assert_cli_error(cli_runner("bambu_record_print_outcome", bad), expected_exit=2)
    assert not (plugin_data_dir / "print_history.jsonl").exists()


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_bound_export_offline_3mf_gdrive_upload_failure_reported_cleanly(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "gd_fail_bin"
    create_gdrive_cli_shim(shim_dir, exit_code=1)
    stl = write_binary_stl_box(tmp_path / "gd_fail.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    err = assert_cli_error(
        cli_runner(
            "bambu_export_offline_3mf",
            {
                "slice_sha256": sha,
                "part_id": "P010",
                "upload_gdrive_folder_id": "bad_folder_id",
            },
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )
    assert "gdrive" in err["message"].lower()


# ---------------------------------------------------------------------------
# F16 — FastMCP Server, Zero-CDN UI, Skills & Global Installer Bounds (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_cli_unknown_tool_and_malformed_args_json_return_exit2_json(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_error(cli_runner("bambu_nonexistent_tool", {}), expected_exit=2)
    assert_cli_error(
        cli_runner("bambu_setup_environment", None, raw_args_json="{broken"),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_mcp_stdio_survives_invalid_tool_call_and_unknown_resource_uri(
    mcp_stdio_client_factory, plugin_root_guard
) -> None:
    client = mcp_stdio_client_factory()
    r1 = client.call_tool("bambu_no_such_tool", {})
    assert r1["is_error"] is True

    r2 = client.request("resources/read", {"uri": "ui://bambu-lab/nonexistent"})
    assert "error" in r2

    r3 = client.call_tool("bambu_setup_environment", {})
    assert r3["is_error"] is False
    assert r3["result"]["ready"] is True


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_render_ui_preview_rejects_unknown_mode_and_missing_inputs(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_error(cli_runner("bambu_render_ui_preview", {"mode": "vr_headset"}), expected_exit=2)
    assert_cli_error(
        cli_runner("bambu_render_ui_preview", {"mode": "safety_approval_card", "slice_sha256": None}),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_rendered_html_escapes_xss_in_part_and_printer_names_and_leaks_zero_secrets(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    secret = "HtmlSecret55"
    env = {"BAMBU_LAN_ACCESS_CODE": secret}
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {"transport_mode": "lan_direct", "printer_ip": "127.0.0.1", "mqtt_port": 1},
            env_overrides=env,
        )
    )
    stl = write_binary_stl_box(tmp_path / "xss_part.stl", sx=20.0, sy=20.0, sz=10.0)
    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl)}, env_overrides=env))
    ing["part_name"] = "<script>alert(1)</script>"
    ing["printer_model"] = "<script>alert(1)</script>"

    u1 = assert_cli_ok(
        cli_runner(
            "bambu_render_ui_preview",
            {"mode": "plate_viewer_3d", "model_artifact_json": ing},
            env_overrides=env,
        )
    )
    h1 = Path(u1["html_path"]).read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in h1
    assert_no_secret_leak(h1, [secret])

    sha = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}, env_overrides=env)
    )["slice_sha256"]
    u2 = assert_cli_ok(
        cli_runner(
            "bambu_render_ui_preview",
            {"mode": "safety_approval_card", "slice_sha256": sha},
            env_overrides=env,
        )
    )
    h2 = Path(u2["html_path"]).read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in h2
    assert_no_secret_leak(h2, [secret])


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_install_global_sh_rejects_unknown_flag_and_missing_target_arg(
    plugin_root_guard,
) -> None:
    p1 = run_install_global(["--unknown-flag"])
    assert p1.returncode != 0
    p2 = run_install_global(["--target-dir"])
    assert p2.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_bound_install_global_sh_excludes_pycache_and_runtime_secrets(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    target = tmp_path / "clean_install"
    r1 = run_install_global(["--target-dir", str(target)])
    assert r1.returncode == 0
    r2 = run_install_global(["--target-dir", str(target)])
    assert r2.returncode == 0

    assert list(target.rglob("__pycache__")) == []
    assert list(target.rglob("*.pyc")) == []
    for forbidden in ("secrets", "receipts", "printers.json", "print_history.jsonl"):
        assert not (target / forbidden).exists()
