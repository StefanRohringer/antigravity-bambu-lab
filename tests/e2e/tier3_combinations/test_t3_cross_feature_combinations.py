"""Tier 3 Cross-Feature Pairwise & Multi-Stage Interaction Opaque-Box E2E Tests (18 tests: C01–C18)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import zipfile

import pytest

from tests.e2e.helpers import (
    MCP_CONFIG_PATH,
    PLUGIN_ROOT,
    LocalBridgeDaemon,
    McpStdioClient,
    assert_cli_error,
    assert_cli_ok,
    assert_no_secret_leak,
    create_bambu_studio_cli_shim,
    create_gdrive_cli_shim,
    inspect_jpeg,
    inspect_png,
    run_install_global,
    run_safety_hook,
    write_binary_stl_box,
    write_meter_scale_glb_box,
    write_multicolor_3mf,
    write_thin_wall_stl,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


@pytest.mark.tier3
@pytest.mark.feature("F1", "F2", "F16")
def test_c01_f01_f02_f16_mcp_config_command_bootstraps_isolated_data_dir_over_stdio(
    tmp_path: Path, plugin_root_guard
) -> None:
    cfg = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    srv = next(iter(cfg["mcpServers"].values()))
    iso_data = tmp_path / "mcp_cfg_data"
    script_arg = next(a for a in srv["args"] if "${PLUGIN_ROOT}" in a).replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT))

    with McpStdioClient(data_dir=iso_data, script_path=Path(script_arg), env_overrides=srv.get("env", {})) as client:
        res = client.call_tool("bambu_setup_environment", {"install_missing_python_deps": False})
        assert res["is_error"] is False
        assert res["result"]["data_dir"] == str(iso_data.resolve())

    assert (iso_data / "secrets").is_dir()
    assert stat.S_IMODE((iso_data / "secrets").stat().st_mode) == 0o700


@pytest.mark.tier3
@pytest.mark.feature("F3", "F12", "F13")
def test_c02_f03_f12_f13_ssdp_discovered_printer_configured_into_redacted_vault_and_live_mqtt_state(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    secret = "DiscSec88"
    with MockBambuP2SHarness(access_code=secret, printer_name="LabP2S") as harness:
        disc = assert_cli_ok(
            cli_runner("bambu_discover_printers", {"timeout_seconds": 0.6, "ssdp_port": harness.ssdp_port})
        )
        p0 = disc["printers"][0]
        env = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": secret})
        cfg_cli = cli_runner(
            "bambu_configure_printer",
            {
                "printer_id": "discovered_p2s",
                "printer_model": p0["printer_model"],
                "transport_mode": "lan_direct",
                "printer_ip": p0["ip"],
                "serial": harness.serial,
                "ftps_port": harness.ftps_port,
                "mqtt_port": harness.mqtt_port,
            },
            env_overrides=env,
        )
        assert_cli_ok(cfg_cli)
        st_cli = cli_runner("bambu_get_printer_state", {"printer_id": "discovered_p2s"}, env_overrides=env)
        st = assert_cli_ok(st_cli)

    assert st["connected"] is True and st["model_id"] == "N7"
    assert_no_secret_leak(cfg_cli.stdout + st_cli.stdout, [secret, harness.serial])
    assert_no_secret_leak(plugin_data_dir / "printers.json", [secret, harness.serial])
    for ef in (plugin_data_dir / "secrets").glob("*.enc"):
        assert stat.S_IMODE(ef.stat().st_mode) == 0o600


@pytest.mark.tier3
@pytest.mark.feature("F5", "F6", "F7", "F8")
def test_c03_f05_f06_f07_f08_build123d_step_only_ingest_qa_and_6panel_contact_sheet(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    code = (
        "with BuildPart() as bp:\n"
        "    Box(36.0, 20.0, 6.0)\n"
        "    with Locations((-15.0, 0.0, 12.0)):\n"
        "        Box(6.0, 20.0, 24.0)\n"
        "    Cylinder(radius=2.5, height=20.0, mode=Mode.SUBTRACT)\n"
        "result = bp.part\n"
    )
    cad_dir = tmp_path / "l_bracket_cad"
    cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "l_bracket", "code": code, "output_dir": str(cad_dir)},
        )
    )
    Path(cad["stl_path"]).unlink()
    Path(cad["three_mf_path"]).unlink()
    assert Path(cad["step_path"]).is_file()

    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": cad["step_path"]}))
    assert len(ing["printability"]["checks"]) == 10
    assert ing["printability"]["watertight"] is True
    png = inspect_png(ing["contact_sheet_png_path"])
    assert (png["width"], png["height"]) == (1600, 1066)
    assert len(base64.b64decode(ing["viewer_mesh_b64"])) > 84


@pytest.mark.tier3
@pytest.mark.feature("F6", "F7", "F10")
def test_c04_f06_f07_f10_glb_meter_mesh_with_hole_healed_scaled_and_sliced_fine_detail(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    glb = write_meter_scale_glb_box(
        tmp_path / "mini_figurine.glb",
        sx_m=0.030,
        sy_m=0.030,
        sz_m=0.045,
        missing_triangles=1,
    )
    ing = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(glb), "auto_repair": True, "auto_orient": False},
        )
    )
    assert ing["printability"]["watertight"] is True
    assert ing["printability"]["bbox_mm"][2] == pytest.approx(45.0, abs=0.8)

    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": ing["canonical_stl_path"], "part_intent": "fine_detail"},
            env_overrides={"PATH": "/usr/bin:/bin"},
        )
    )
    assert sliced["checks_passed"] is True
    with zipfile.ZipFile(sliced["gcode_3mf_path"], "r") as zf:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert float(proj["layer_height"]) <= 0.12


@pytest.mark.tier3
@pytest.mark.feature("F7", "F8", "F16")
def test_c05_f07_f08_f16_packed_multi_copy_artifact_renders_interactive_3d_plate_viewer_html(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "pack4.stl", sx=22.0, sy=22.0, sz=10.0)
    ing = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl), "quantity": 4})
    )
    mesh_doc = json.loads(base64.b64decode(ing["viewer_mesh_b64"]).decode("utf-8"))
    assert mesh_doc["triangle_count"] >= 48
    _ = struct

    ui = assert_cli_ok(
        cli_runner("bambu_render_ui_preview", {"mode": "plate_viewer_3d", "model_artifact_json": ing})
    )
    assert ui["max_height_px"] <= 420
    html_txt = Path(ui["html_path"]).read_text(encoding="utf-8")
    assert "×4" in html_txt
    assert re.findall(r"https?://[^\s\"'<>]+", html_txt) == [
        "https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"
    ]


@pytest.mark.tier3
@pytest.mark.feature("F7", "F9", "F10")
def test_c06_f07_f09_f10_slender_and_thin_rib_qa_recommendations_flow_into_slicer_brim_and_arachne(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    # Tall slender thin-finned post: 10x10 mm pad with 0.55 mm rib rising to 72 mm
    fin = write_thin_wall_stl(tmp_path / "tall_fin.stl", thickness_mm=0.55, length_mm=10.0, height_mm=70.0)
    ing = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(fin), "auto_orient": False})
    )
    assert ing["printability"]["recommended_brim"] is True
    assert ing["printability"]["recommended_arachne"] is True

    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(fin)}))
    assert sliced["brim_used"] is True
    with zipfile.ZipFile(sliced["gcode_3mf_path"], "r") as zf:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert proj.get("wall_generator") == "arachne"


@pytest.mark.tier3
@pytest.mark.feature("F9", "F10", "F11")
def test_c07_f09_f10_f11_bambu_02_08_cli_quirks_repaired_and_sealed_into_cryptographic_receipt(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "quirk_bin"
    create_bambu_studio_cli_shim(
        shim_dir,
        double_quotes_xml=True,
        empty_weight=True,
        include_plate_png=False,
        used_m_override=8.0,
        prediction_s_override=1500,
    )
    stl = write_binary_stl_box(tmp_path / "quirk_part.stl", sx=28.0, sy=28.0, sz=18.0)
    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    wa = set(sliced["workarounds_applied"])
    assert {"xml_double_quote_sanitized", "weight_computed_from_used_m", "plate_png_injected"}.issubset(wa)
    disk_sha = hashlib.sha256(Path(sliced["gcode_3mf_path"]).read_bytes()).hexdigest()
    assert disk_sha == sliced["slice_sha256"]


@pytest.mark.tier3
@pytest.mark.feature("F4", "F11", "F13")
def test_c08_f04_f11_f13_hook_and_start_print_dual_gate_enforcement_before_ftps_mqtt(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "gate_cube.stl", sx=20.0, sy=20.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = sliced["slice_sha256"]
    gpath = Path(sliced["gcode_3mf_path"])

    rc1, h1, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}})
    assert rc1 == 0 and h1 is not None and h1["decision"] == "force_ask"

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))

        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": False}, env_overrides=env),
            expected_exit=2,
        )
        assert_cli_ok(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
        )
        assert len(harness.received_project_files) == 1

        # Tamper 1 byte -> both PreToolUse hook and start_print must reject
        harness.set_gcode_state("IDLE")
        raw = bytearray(gpath.read_bytes())
        raw[-1] ^= 0xAA
        gpath.write_bytes(bytes(raw))

        rc2, h2, _, _ = safety_hook_runner(
            {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}
        )
        assert rc2 == 0 and h2 is not None and h2["decision"] == "deny"
        assert_cli_error(
            cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env),
            expected_exit=2,
        )


@pytest.mark.tier3
@pytest.mark.feature("F11", "F14", "F16")
def test_c09_f11_f14_f16_safety_approval_card_combines_slice_receipt_and_live_printer_context(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    secret = "CardSec44"
    stl = write_binary_stl_box(tmp_path / "card_ctx.stl", sx=24.0, sy=24.0, sz=14.0)
    with MockBambuP2SHarness(access_code=secret) as harness:
        env = harness.env_vars(extra={"BAMBU_LAN_ACCESS_CODE": secret})
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert inspect_jpeg(cam["snapshot_path"])["width"] > 0

        sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}, env_overrides=env))
        ui = assert_cli_ok(
            cli_runner(
                "bambu_render_ui_preview",
                {"mode": "safety_approval_card", "slice_sha256": sliced["slice_sha256"], "printer_id": "default"},
                env_overrides=env,
            )
        )
    html_txt = Path(ui["html_path"]).read_text(encoding="utf-8")
    assert "data:image/png;base64," in html_txt
    assert "data:image/jpeg;base64," in html_txt
    assert "IDLE (lan_direct)" in html_txt
    assert_no_secret_leak(html_txt, [secret])


@pytest.mark.tier3
@pytest.mark.feature("F9", "F12", "F13", "F14")
def test_c10_f09_f12_f13_f14_h2d_large_format_300mm_part_slice_rtsps_and_ftp_ams_mapping2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    beam = write_binary_stl_box(tmp_path / "beam300.stl", sx=300.0, sy=100.0, sz=20.0)
    ing_p2s = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(beam), "printer_model": "Bambu Lab P2S"})
    )
    assert ing_p2s["printability"]["passed"] is False

    sliced_h2d = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(beam), "printer_model": "Bambu Lab H2D"})
    )
    assert sliced_h2d["printer_model_id"] == "O1D"

    with MockBambuP2SHarness(printer_model="Bambu Lab H2D", model_id="O1D") as harness:
        env = harness.env_vars(camera_protocol="rtsps_322")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab H2D"),
                env_overrides=env,
            )
        )
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert cam["protocol"] == "rtsps_322"

        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sliced_h2d["slice_sha256"], "human_confirmed": True},
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]
    assert pf["url"].startswith("ftp:///cache/")
    assert pf["ams_mapping2"] == [{"ams_id": 0, "slot_id": 0}]


@pytest.mark.tier3
@pytest.mark.feature("F9", "F12", "F13", "F14")
def test_c11_f09_f12_f13_f14_a1_mini_180mm_bed_slice_tls6000_camera_and_sdcard_ams_lite(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    org = write_binary_stl_box(tmp_path / "a1m_org.stl", sx=40.0, sy=40.0, sz=15.0)
    sliced = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(org), "printer_model": "Bambu Lab A1 Mini"})
    )
    assert sliced["printer_model_id"] == "N1"

    with MockBambuP2SHarness(printer_model="Bambu Lab A1 Mini", model_id="N1") as harness:
        env = harness.env_vars(camera_protocol="tls_6000")
        assert_cli_ok(
            cli_runner(
                "bambu_configure_printer",
                harness.configure_args(printer_model="Bambu Lab A1 Mini"),
                env_overrides=env,
            )
        )
        cam = assert_cli_ok(cli_runner("bambu_capture_camera_snapshot", {}, env_overrides=env))
        assert cam["protocol"] == "tls_6000"

        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sliced["slice_sha256"], "human_confirmed": True},
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]
    assert pf["url"].startswith("file:///sdcard/cache/")
    assert len(pf["ams_mapping"]) >= 5


@pytest.mark.tier3
@pytest.mark.feature("F6", "F10", "F11", "F13")
def test_c12_f06_f10_f11_f13_multicolor_3mf_to_ams_2_pro_dual_unit_global_tray_mapping(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    mc = write_multicolor_3mf(tmp_path / "dual_ams.3mf", extruders=(1, 2))
    assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(mc)}))
    sliced = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(mc), "part_intent": "multi_color_batch"},
        )
    )

    with MockBambuP2SHarness() as harness:
        # Populate 2 AMS units: ams_id=0 (slots 0..3) and ams_id=1 (slots 0..3 -> global 4..7)
        with harness.mqtt._lock:
            harness.mqtt._state["ams"] = {
                "ams": [
                    {
                        "id": "0",
                        "tray": [{"id": str(i), "tray_type": "PLA", "tray_color": "111111FF", "remain": 80} for i in range(4)],
                    },
                    {
                        "id": "1",
                        "tray": [{"id": str(i), "tray_type": "PLA", "tray_color": "EEEEEEFF", "remain": 90} for i in range(4)],
                    },
                ],
                "ams_exist_bits": "3",
                "version": 4,
            }
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {
                    "slice_sha256": sliced["slice_sha256"],
                    "use_ams": True,
                    "ams_slot_mapping": [0, 5],
                    "human_confirmed": True,
                },
                env_overrides=env,
            )
        )
        pf = harness.received_project_files[0]

    assert pf["ams_mapping"] == [0, 5]
    assert pf["ams_mapping2"] == [{"ams_id": 0, "slot_id": 0}, {"ams_id": 1, "slot_id": 1}]


@pytest.mark.tier3
@pytest.mark.feature("F3", "F4", "F12", "F13", "F15")
def test_c13_f03_f04_f12_f13_f15_local_bridge_full_security_chain_hook_to_mock_p2s(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "brg_chain.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    ac = "LanSecret55"
    bt = "BridgeSecret66"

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
            _, h_start, _, _ = safety_hook_runner(
                {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}}
            )
            assert h_start is not None and h_start["decision"] == "force_ask"

            job_cli = cli_runner("bambu_start_print", {"slice_sha256": sha, "human_confirmed": True}, env_overrides=env)
            assert_cli_ok(job_cli)

            for em in ("pause", "stop"):
                _, h_em, _, _ = safety_hook_runner(
                    {"toolCall": {"name": "bambu_control_print", "args": {"action": em}}}
                )
                assert h_em is not None and h_em["decision"] == "allow"
                assert_cli_ok(cli_runner("bambu_control_print", {"action": em}, env_overrides=env))

            assert_no_secret_leak(bridge.stdout_text + bridge.stderr_text + job_cli.stdout, [ac, bt])
        assert len(harness.received_project_files) == 1
        assert len(harness.received_controls) == 2


@pytest.mark.tier3
@pytest.mark.feature("F11", "F15")
def test_c14_f11_f15_airgap_export_and_gdrive_cli_shim_handoff(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    gd_log = tmp_path / "gdrive_log.json"
    shim_dir = tmp_path / "gd_bin"
    create_gdrive_cli_shim(shim_dir, log_file=gd_log)

    stl = write_binary_stl_box(tmp_path / "p042.stl", sx=20.0, sy=20.0, sz=10.0)
    sha = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))["slice_sha256"]
    exp = assert_cli_ok(
        cli_runner(
            "bambu_export_offline_3mf",
            {
                "slice_sha256": sha,
                "part_id": "P042",
                "version": 2,
                "upload_gdrive_folder_id": "1AbCdEfG",
            },
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    f_out = plugin_data_dir / "druckdateien" / "P042_v2.gcode.3mf"
    assert f_out.is_file()
    assert exp["gdrive"]["uploaded"] is True
    recorded = json.loads(gd_log.read_text(encoding="utf-8"))["argv"]
    assert "1AbCdEfG" in recorded and any("P042_v2.gcode.3mf" in a for a in recorded)


@pytest.mark.tier3
@pytest.mark.feature("F5", "F10", "F11", "F15")
def test_c15_f05_f10_f11_f15_dimensional_fit_fehl_outcome_drives_v2_parametric_reslice(
    cli_runner, plugin_data_dir: Path, plugin_root_guard
) -> None:
    bushing_code = (
        "hd = float(parameters.get('hole_d', 4.0))\n"
        "with BuildPart() as bp:\n"
        "    Cylinder(radius=8.0, height=12.0)\n"
        "    Cylinder(radius=hd / 2.0, height=14.0, mode=Mode.SUBTRACT)\n"
        "result = bp.part\n"
    )
    v1_cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "bushing_v1", "parameters": {"hole_d": 4.0}, "code": bushing_code},
        )
    )
    v1_slice = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": v1_cad["stl_path"]}))
    assert_cli_ok(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": v1_slice["slice_sha256"], "part_id": "BUSH", "version": 1})
    )

    outcome = assert_cli_ok(
        cli_runner(
            "bambu_record_print_outcome",
            {
                "job_id": "BUSH",
                "status": "fehl",
                "failure_mode": "dimensional_fit",
                "dimensional_delta_mm": -0.25,
                "slice_sha256": v1_slice["slice_sha256"],
            },
        )
    )
    comp = float(outcome["recommended_overrides"]["xy_hole_compensation"])
    assert comp == pytest.approx(0.25, abs=0.01)

    v2_cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "build123d",
                "part_name": "bushing_v2",
                "parameters": {"hole_d": 4.0 + comp},
                "code": bushing_code,
            },
        )
    )
    assert v2_cad["volume_mm3"] < v1_cad["volume_mm3"]
    v2_slice = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": v2_cad["stl_path"]}))
    assert v2_slice["slice_sha256"] != v1_slice["slice_sha256"]
    assert_cli_ok(
        cli_runner("bambu_export_offline_3mf", {"slice_sha256": v2_slice["slice_sha256"], "part_id": "BUSH", "version": 2})
    )
    assert (plugin_data_dir / "druckdateien" / "BUSH_v2.gcode.3mf").is_file()


@pytest.mark.tier3
@pytest.mark.feature("F10", "F11", "F15")
def test_c16_f10_f11_f15_multi_run_empirical_calibration_converges_weight_and_time_factors(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    last_out: dict = {}
    for idx in range(1, 4):
        stl = write_binary_stl_box(tmp_path / f"cal_{idx}.stl", sx=20.0 + idx * 4, sy=20.0, sz=12.0)
        sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
        act_w = round(sliced["estimated_weight_g"] * 1.05, 3)
        act_s = int(round(sliced["estimated_time_s"] * 1.10))
        last_out = assert_cli_ok(
            cli_runner(
                "bambu_record_print_outcome",
                {
                    "job_id": f"CAL{idx}",
                    "status": "ok",
                    "actual_weight_g": act_w,
                    "actual_duration_str": f"{act_s}s",
                    "slice_sha256": sliced["slice_sha256"],
                },
            )
        )
    assert last_out["history_sample_count"] == 3
    assert last_out["running_weight_calibration_multiplier"] == pytest.approx(1.05, abs=0.02)
    assert last_out["running_time_calibration_multiplier"] == pytest.approx(1.10, abs=0.02)


@pytest.mark.tier3
@pytest.mark.feature("F4", "F13")
def test_c17_f04_f13_mid_print_skip_objects_and_speed_change_gated_while_stop_immediate(
    cli_runner, safety_hook_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "batch3.stl", sx=18.0, sy=18.0, sz=10.0)
    sliced = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "quantity": 3}))

    with zipfile.ZipFile(sliced["gcode_3mf_path"], "r") as zf:
        s_info = zf.read("Metadata/slice_info.config").decode("utf-8")
    obj_ids = [int(x) for x in re.findall(r'identify_id="(\d+)"', s_info)]
    assert len(obj_ids) == 3

    with MockBambuP2SHarness() as harness:
        env = harness.env_vars()
        assert_cli_ok(cli_runner("bambu_configure_printer", harness.configure_args(), env_overrides=env))
        assert_cli_ok(
            cli_runner(
                "bambu_start_print",
                {"slice_sha256": sliced["slice_sha256"], "human_confirmed": True},
                env_overrides=env,
            )
        )

        for gated in (
            {"action": "skip_objects", "value": [obj_ids[0]]},
            {"action": "set_speed", "value": 3},
        ):
            _, h_doc, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_control_print", "args": gated}})
            assert h_doc is not None and h_doc["decision"] == "force_ask"
            assert_cli_ok(cli_runner("bambu_control_print", gated, env_overrides=env))

        _, h_stop, _, _ = safety_hook_runner({"toolCall": {"name": "bambu_control_print", "args": {"action": "stop"}}})
        assert h_stop is not None and h_stop["decision"] == "allow"
        assert_cli_ok(cli_runner("bambu_control_print", {"action": "stop"}, env_overrides=env))
        cmds = [c["command"] for c in harness.received_controls]
    assert cmds == ["skip_objects", "print_speed", "stop"]


@pytest.mark.tier3
@pytest.mark.feature("F1", "F2", "F4", "F16")
def test_c18_f01_f02_f04_f16_installed_global_copy_runs_hook_and_mcp_stdio_end_to_end(
    tmp_path: Path, plugin_root_guard
) -> None:
    install_target = tmp_path / "global_install" / "bambu-lab"
    inst = run_install_global(["--target-dir", str(install_target)])
    assert inst.returncode == 0

    iso_data = tmp_path / "global_data"
    srv_py = install_target / "scripts" / "bambu_mcp_server.py"
    hook_py = install_target / "scripts" / "pre_print_safety_hook.py"

    with McpStdioClient(data_dir=iso_data, script_path=srv_py) as client:
        cad = client.call_tool(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "global_cube", "code": "result = Box(18.0, 18.0, 10.0)\n"},
        )
        assert cad["is_error"] is False
        sliced = client.call_tool("bambu_auto_slice_and_audit", {"model_path": cad["result"]["stl_path"]})
        assert sliced["is_error"] is False
        sha = sliced["result"]["slice_sha256"]

    rc, h_doc, _, _ = run_safety_hook(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}},
        data_dir=iso_data,
        cwd=install_target,
        script_path=hook_py,
    )
    assert rc == 0 and h_doc is not None and h_doc["decision"] == "force_ask"
