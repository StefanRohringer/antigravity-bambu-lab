"""Tier 4 Real-World End-to-End User Workflow Opaque-Box E2E Tests (10 workflows: W01–W10)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

import pytest

from tests.e2e.helpers import (
    CANONICAL_14_TOOLS,
    LocalBridgeDaemon,
    McpStdioClient,
    assert_cli_error,
    assert_cli_ok,
    assert_no_secret_leak,
    create_bambu_studio_cli_shim,
    inspect_jpeg,
    inspect_png,
    run_install_global,
    run_safety_hook,
    write_binary_stl_box,
    write_meter_scale_glb_box,
    write_multicolor_3mf,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


@pytest.mark.tier4
@pytest.mark.feature("F2", "F3", "F4", "F5", "F7", "F8", "F9", "F10", "F11", "F12", "F13", "F14", "F16")
def test_w01_parametric_cable_clip_batch_lan_direct_p2s(
    cli_runner, safety_hook_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    """User Story: 'Erstelle mir 4 stabile Kabelhalter für eine 28-mm-Tischkante und drucke sie in schwarzem PLA auf meinem Bambu Lab P2S.'"""
    secret = "W01Lan88"
    assert_cli_ok(cli_runner("bambu_setup_environment", {}))

    with MockBambuP2SHarness(access_code=secret, printer_name="Buero P2S", model_id="N7") as harness:
        harness.set_ams_trays([{"id": 0, "tray_type": "PLA", "tray_color": "202020FF", "remain": 88}])
        env = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": secret})

        disc = assert_cli_ok(
            cli_runner("bambu_discover_printers", {"timeout_seconds": 0.6, "ssdp_port": harness.ssdp_port})
        )
        assert disc["count"] == 1 and disc["printers"][0]["model_id"] == "N7"

        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        assert st["ams_trays"][0]["color_hex"] == "#202020"

        clip_code = (
            "desk_t = float(parameters.get('desk_t', 28.0))\n"
            "wall = 3.2\n"
            "with BuildPart() as bp:\n"
            "    Box(26.0, 18.0, desk_t + 2 * wall)\n"
            "    with Locations((3.0, 0.0, 0.0)):\n"
            "        Box(22.0, 20.0, desk_t, mode=Mode.SUBTRACT)\n"
            "result = bp.part\n"
        )
        cad = assert_cli_ok(
            cli_runner(
                "bambu_generate_parametric_cad",
                {
                    "engine": "build123d",
                    "part_name": "kabelhalter_28mm",
                    "parameters": {"desk_t": 28.0},
                    "code": clip_code,
                },
            )
        )
        ing = assert_cli_ok(
            cli_runner(
                "bambu_ingest_and_verify_model",
                {"input_path": cad["stl_path"], "printer_model": "Bambu Lab P2S", "quantity": 4},
            )
        )
        assert ing["printability"]["passed"] is True
        assert (inspect_png(ing["contact_sheet_png_path"])["width"], inspect_png(ing["contact_sheet_png_path"])["height"]) == (1600, 1066)

        sliced = assert_cli_ok(
            cli_runner(
                "bambu_auto_slice_and_audit",
                {
                    "model_path": cad["stl_path"],
                    "printer_model": "Bambu Lab P2S",
                    "part_intent": "structural",
                    "quantity": 4,
                    "filament_colors": ["#202020"],
                },
                env_overrides=env,
            )
        )
        sha = sliced["slice_sha256"]
        assert (plugin_data_dir / "receipts" / f"{sha}.json").is_file()

        ui3d = assert_cli_ok(
            cli_runner("bambu_render_ui_preview", {"mode": "plate_viewer_3d", "model_artifact_json": ing}, env_overrides=env)
        )
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert inspect_jpeg(cam["snapshot_path"])["width"] > 0

        uicard = assert_cli_ok(
            cli_runner("bambu_render_ui_preview", {"mode": "safety_approval_card", "slice_sha256": sha}, env_overrides=env)
        )
        for hp in (ui3d["html_path"], uicard["html_path"]):
            htxt = Path(hp).read_text(encoding="utf-8")
            assert re.findall(r"https?://[^\s\"'<>]+", htxt) == [
                "https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"
            ]
            assert_no_secret_leak(htxt, [secret])

        rc, hdoc, _, _ = safety_hook_runner(
            {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha, "ams_slot_mapping": [0]}}}
        )
        assert rc == 0 and hdoc is not None and hdoc["decision"] == "force_ask"

        job = assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "use_ams": True, "ams_slot_mapping": [0], "human_confirmed": True},
                env_overrides=env,
            )
        )
        assert job["dispatched"] is True
        assert harness.ftps.session_reuse_rejections == 0
        assert len(harness.uploaded_files) == 1
        pf = harness.received_project_files[0]
        assert pf["url"].startswith("ftp:///cache/")
        assert pf["ams_mapping2"] == [{"ams_id": 0, "slot_id": 0}]


@pytest.mark.tier4
@pytest.mark.feature("F1", "F2", "F3", "F5", "F7", "F8", "F9", "F10", "F11", "F15")
def test_w02_offline_airgap_firma_3mf_handoff_and_gedruckt_ok_feedback(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    """Exact reproduction of ORIGINAL_REQUEST.md Offline-VM firma.py + firma_3mf.py P007_v1.gcode.3mf + gedruckt ok 41g 1h50."""
    assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    assert_cli_ok(
        cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "default",
                "printer_model": "Bambu Lab P2S",
                "transport_mode": "offline_3mf",
                "nozzle_diameter_mm": 0.4,
            },
        )
    )
    cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "build123d",
                "part_name": "P007",
                "code": (
                    "with BuildPart() as bp:\n"
                    "    Box(45.0, 35.0, 18.0)\n"
                    "    with Locations((0.0, 0.0, 3.0)):\n"
                    "        Box(39.0, 29.0, 16.0, mode=Mode.SUBTRACT)\n"
                    "result = bp.part\n"
                ),
            },
        )
    )
    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": cad["stl_path"]}))
    assert ing["printability"]["passed"] is True

    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": cad["stl_path"], "printer_model": "Bambu Lab P2S", "part_intent": "standard"},
            env_overrides={"PATH": "/usr/bin:/bin"},
        )
    )
    assert sliced["printer_model_id"] == "N7"
    sha = sliced["slice_sha256"]
    flow = sliced["estimated_weight_g"] / (sliced["estimated_time_s"] / 3600.0)
    assert 2.0 <= flow <= 60.0

    exp = assert_cli_ok(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sha, "part_id": "P007", "version": 1})
    )
    p3mf = plugin_data_dir / "druckdateien" / "P007_v1.gcode.3mf"
    pstl = plugin_data_dir / "druckdateien" / "P007_v1.stl"
    assert p3mf.is_file() and pstl.is_file()
    assert hashlib.sha256(p3mf.read_bytes()).hexdigest() == sha
    assert exp["gcode_3mf_export_path"] == str(p3mf.resolve())

    fb = assert_cli_ok(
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
    assert fb["duration_minutes"] == pytest.approx(110.0)
    assert fb["actual_weight_g"] == pytest.approx(41.0)
    assert (plugin_data_dir / "print_history.jsonl").is_file()


@pytest.mark.tier4
@pytest.mark.feature("F6", "F7", "F8", "F10", "F11", "F16")
def test_w03_organic_external_mesh_normalization_repair_and_fine_detail_slice(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    glb = write_meter_scale_glb_box(
        tmp_path / "figurine.glb",
        sx_m=0.035,
        sy_m=0.035,
        sz_m=0.080,
        missing_triangles=1,
        tilt_deg=32.0,
    )
    ing = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(glb), "auto_orient": True, "auto_repair": True},
        )
    )
    assert max(ing["printability"]["bbox_mm"]) == pytest.approx(80.0, abs=2.0)
    assert ing["auto_repaired"] is True
    assert ing["printability"]["watertight"] is True
    assert ing["auto_oriented"] is True
    assert ing["printability"]["bed_contact_area_mm2"] >= 25.0
    assert inspect_png(ing["contact_sheet_png_path"])["width"] == 1600

    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": ing["canonical_stl_path"], "part_intent": "fine_detail"},
            env_overrides={"PATH": "/usr/bin:/bin"},
        )
    )
    assert sliced["checks_passed"] is True
    ui = assert_cli_ok(
        cli_runner("bambu_render_ui_preview", {"mode": "plate_viewer_3d", "model_artifact_json": ing})
    )
    assert Path(ui["html_path"]).is_file()


@pytest.mark.tier4
@pytest.mark.feature("F4", "F6", "F7", "F9", "F10", "F11", "F13")
def test_w04_multicolor_3mf_sign_ams_mapping2_and_slot_mismatch_guard(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    sign_3mf = write_multicolor_3mf(tmp_path / "nameplate.3mf", extruders=(1, 2))
    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(sign_3mf)}))
    checks = {c["check_id"]: c for c in ing["printability"]["checks"]}
    assert checks["multicolor_3mf_extruders"]["passed"] is True

    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": str(sign_3mf),
                "part_intent": "multi_color_batch",
                "filament_colors": ["#000000", "#FFFFFF"],
            },
        )
    )
    sha = sliced["slice_sha256"]
    assert len(sliced["filaments"]) == 2

    _, hdoc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}})
    assert hdoc is not None and hdoc["decision"] == "force_ask"

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))

        # Slot 1 has PETG instead of PLA -> must reject pre-flight
        harness.set_ams_trays(
            [
                {"id": 0, "tray_type": "PLA", "tray_color": "000000FF"},
                {"id": 1, "tray_type": "PETG", "tray_color": "FFFFFFFF"},
            ]
        )
        assert_cli_error(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "use_ams": True, "ams_slot_mapping": [0, 1], "human_confirmed": True},
                env_overrides=env,
            ),
            expected_exit=2,
        )

        # Reload Slot 1 with PLA -> dispatch succeeds with ams_mapping2
        harness.set_ams_trays(
            [
                {"id": 0, "tray_type": "PLA", "tray_color": "000000FF"},
                {"id": 1, "tray_type": "PLA", "tray_color": "FFFFFFFF"},
            ]
        )
        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sha, "use_ams": True, "ams_slot_mapping": [0, 1], "human_confirmed": True},
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]
    assert pf["ams_mapping"] == [0, 1]
    assert pf["ams_mapping2"] == [{"ams_id": 0, "slot_id": 0}, {"ams_id": 0, "slot_id": 1}]


@pytest.mark.tier4
@pytest.mark.feature("F3", "F4", "F11", "F12", "F13", "F14", "F15", "F16")
def test_w05_remote_sandbox_to_local_bridge_authenticated_print(
    cli_runner, safety_hook_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    ac = "HomeLan77"
    bt = "RemoteBrg88"
    stl = write_binary_stl_box(tmp_path / "remote_part.stl", sx=24.0, sy=24.0, sz=12.0)

    with MockBambuP2SHarness(access_code=ac) as harness:
        with LocalBridgeDaemon(harness, bridge_token=bt) as bridge:
            env = {"BAMBU_BRIDGE_TOKEN": bt}
            assert_cli_ok(
                cli_runner(
                    "bambu_configure_printer",
                    {"transport_mode": "local_bridge", "bridge_url": bridge.url},
                    env_overrides=env,
                )
            )
            st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
            assert st["connected"] is True

            cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
            assert inspect_jpeg(cam["snapshot_path"])["width"] > 0

            sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}, env_overrides=env))
            sha = sliced["slice_sha256"]
            card = assert_cli_ok(
                cli_runner("bambu_render_ui_preview", {"mode": "safety_approval_card", "slice_sha256": sha}, env_overrides=env)
            )
            _, hdoc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}})
            assert hdoc is not None and hdoc["decision"] == "force_ask"

            job = assert_cli_ok(
                cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
            )
            assert job["dispatched"] is True

        assert len(harness.uploaded_files) == 1
        assert len(harness.received_project_files) == 1

    assert_no_secret_leak(Path(card["html_path"]), [ac, bt])
    assert_no_secret_leak(plugin_data_dir / "printers.json", [ac, bt])
    assert_no_secret_leak(plugin_data_dir / "receipts" / f"{sha}.json", [ac, bt])


@pytest.mark.tier4
@pytest.mark.feature("F3", "F9", "F10", "F11", "F12", "F13", "F14")
def test_w06_fleet_switch_p2s_to_p1s_external_spool_and_tls6000_camera(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p1s_spool.stl", sx=22.0, sy=22.0, sz=14.0)

    with MockBambuP2SHarness(printer_model="Bambu Lab P1S", model_id="C12") as harness:
        harness.set_ams_trays(None)
        harness.set_external_spool(tray_type="PLA")
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab P1S", ams_enabled=False),
                env_overrides=env,
            )
        )
        sliced = assert_cli_ok(
            cli_runner(
                "bambu_auto_slice_and_audit",
                {"model_path": str(stl), "printer_model": "Bambu Lab P1S"},
                env_overrides=env,
            )
        )
        assert sliced["printer_model_id"] == "C12"

        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert cam["protocol"] == "tls_6000"
        assert inspect_jpeg(cam["snapshot_path"])["width"] > 0

        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sliced["slice_sha256"], "use_ams": False, "human_confirmed": True},
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]
    assert pf["url"].startswith("file:///sdcard/cache/")
    assert pf["use_ams"] is False


@pytest.mark.tier4
@pytest.mark.feature("F4", "F13", "F15")
def test_w07_mid_print_hms_fault_emergency_pause_stop_and_gedruckt_fehl_remediation(
    cli_runner, safety_hook_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "w07.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert_cli_ok(cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env))

        harness.set_gcode_state("RUNNING", mc_percent=28)
        harness.inject_hms_fault(0x0C001000, 0x00020005)

        st = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        f0 = st["hms_faults"][0]
        assert f0["hms_code"] == "0C00_1000_0002_0005"
        assert f0["severity"] == "serious" and f0["module"] == "xcam"
        assert "0C00_1000_0002_0005" in f0["wiki_url"]

        for act in ("pause", "stop"):
            rc, hdoc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_control_print", "args": {"action": act}}})
            assert rc == 0 and hdoc is not None and hdoc["decision"] == "allow"
            assert_cli_ok(cli_runner("bambu_control_print", {"action": act}, env_overrides=env))

        assert [c["command"] for c in harness.received_controls] == ["pause", "stop"]

    out = assert_cli_ok(
        cli_runner(
            "bambu_record_print_outcome",
            {
                "job_id": "P008",
                "status": "fehl",
                "actual_weight_g": 14.0,
                "actual_duration_str": "0h35",
                "failure_mode": "bed_adhesion",
            },
        )
    )
    assert (plugin_data_dir / "print_history.jsonl").is_file()
    assert "brim" in " ".join(out["remediation_advice"]).lower()


@pytest.mark.tier4
@pytest.mark.feature("F1", "F2", "F4", "F5", "F7", "F10", "F11", "F15", "F16")
def test_w08_global_install_and_full_mcp_stdio_jsonrpc_lifecycle_with_tamper_defense(
    tmp_path: Path, plugin_root_guard
) -> None:
    inst_dir = tmp_path / "global" / "bambu-lab"
    assert run_install_global(["--target-dir", str(inst_dir)]).returncode == 0

    iso_data = tmp_path / "w08_data"
    srv = inst_dir / "scripts" / "bambu_mcp_server.py"
    hook = inst_dir / "scripts" / "pre_print_safety_hook.py"

    with McpStdioClient(data_dir=iso_data, script_path=srv) as client:
        assert tuple(t["name"] for t in client.list_tools()) == CANONICAL_14_TOOLS
        assert len(client.list_resources()) == 2
        assert "tailwindcss.min.js" in client.read_resource("ui://bambu-lab/studio-viewer")[0]["text"]
        assert "tailwindcss.min.js" in client.read_resource("ui://bambu-lab/safety-card")[0]["text"]

        cad = client.call_tool(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "w08_cube", "code": "result = Box(22.0, 22.0, 12.0)\n"},
        )
        assert cad["is_error"] is False

        ing = client.call_tool("bambu_ingest_and_verify_model", {"input_path": cad["result"]["stl_path"]})
        assert ing["is_error"] is False and ing["result"]["printability"]["passed"] is True

        s1 = client.call_tool("bambu_auto_slice_and_audit", {"model_path": cad["result"]["stl_path"]})
        assert s1["is_error"] is False
        sha1 = s1["result"]["slice_sha256"]
        gpath1 = Path(s1["result"]["gcode_3mf_path"])

        # Tamper 1 byte -> both safety hook and MCP export reject
        raw = bytearray(gpath1.read_bytes())
        raw[-1] ^= 0xFF
        gpath1.write_bytes(bytes(raw))

        rc_bad, h_bad, _, _ = run_safety_hook(
            {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha1}}},
            data_dir=iso_data,
            cwd=inst_dir,
            script_path=hook,
        )
        assert rc_bad == 0 and h_bad is not None and h_bad["decision"] == "deny"

        exp_bad = client.call_tool("bambu_export_offline_3mf", {"slice_sha256": sha1, "part_id": "W08"})
        assert exp_bad["is_error"] is True

        # Re-slice cleanly -> export succeeds
        s2 = client.call_tool("bambu_auto_slice_and_audit", {"model_path": cad["result"]["stl_path"]})
        assert s2["is_error"] is False
        exp_ok = client.call_tool(
            "bambu_export_offline_3mf",
            {"slice_sha256": s2["result"]["slice_sha256"], "part_id": "W08", "version": 1},
        )
        assert exp_ok["is_error"] is False
        assert Path(exp_ok["result"]["gcode_3mf_export_path"]).is_file()


@pytest.mark.tier4
@pytest.mark.feature("F3", "F4", "F11", "F12", "F13", "F16")
def test_w09_developer_mode_off_onboarding_recovery_to_successful_lan_print(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "w09.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]

    with MockBambuP2SHarness(developer_mode=False) as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))

        st1 = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        assert st1["developer_mode_ready"] is False
        assert st1["signature_required"] is True
        assert "Developer Mode" in st1["guidance_message"] and "offline_3mf" in st1["guidance_message"]

        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )
        assert len(harness.uploaded_files) == 0
        assert len(harness.unsigned_dropped_commands) == 0

        # User toggles Developer Mode ON on touchscreen
        harness.set_developer_mode(True)
        st2 = assert_cli_ok(cli_runner("bambu_get_printer_state", {}, env_overrides=env))
        assert st2["developer_mode_ready"] is True

        _, hdoc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}})
        assert hdoc is not None and hdoc["decision"] == "force_ask"

        job = assert_cli_ok(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
        )
        assert job["dispatched"] is True
        assert len(harness.uploaded_files) == 1
        assert len(harness.received_project_files) == 1


@pytest.mark.tier4
@pytest.mark.feature("F5", "F7", "F8", "F9", "F10", "F11", "F15", "F16")
def test_w10_high_temp_asa_outdoor_enclosure_auto_brim_and_bambu_02_08_forensics(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    encl_code = (
        "with BuildPart() as bp:\n"
        "    Box(50.0, 40.0, 22.0)\n"
        "    with Locations((0.0, 0.0, 2.5)):\n"
        "        Box(45.2, 35.2, 20.0, mode=Mode.SUBTRACT)\n"
        "result = bp.part\n"
    )
    cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "outdoor_enclosure", "code": encl_code},
        )
    )
    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": cad["stl_path"]}))
    assert ing["printability"]["passed"] is True
    assert ing["printability"]["min_wall_thickness_mm"] >= 1.6
    assert inspect_png(ing["contact_sheet_png_path"])["width"] == 1600

    shim_dir = tmp_path / "bs_0208"
    create_bambu_studio_cli_shim(
        shim_dir,
        double_quotes_xml=True,
        empty_weight=True,
        include_plate_png=False,
        used_m_override=12.0,
        prediction_s_override=2200,
    )
    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": cad["stl_path"],
                "printer_model": "Bambu Lab P2S",
                "part_intent": "high_temp_engineering",
            },
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert sliced["brim_used"] is True
    assert 85 <= sliced["filaments"][0]["bed_temp_c"] <= 110
    wa = set(sliced["workarounds_applied"])
    assert {"xml_double_quote_sanitized", "weight_computed_from_used_m", "plate_png_injected"}.issubset(wa)

    with zipfile.ZipFile(sliced["gcode_3mf_path"], "r") as zf:
        assert inspect_png(zf.read("Metadata/plate_1.png"))["width"] == 512

    card = assert_cli_ok(
        cli_runner("bambu_render_ui_preview", {"mode": "safety_approval_card", "slice_sha256": sliced["slice_sha256"]})
    )
    assert Path(card["html_path"]).is_file()

    assert_cli_ok(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": sliced["slice_sha256"], "part_id": "ENCL", "version": 1})
    )
    assert (plugin_data_dir / "druckdateien" / "ENCL_v1.gcode.3mf").is_file()
