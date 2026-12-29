"""Tier 1 Happy-Path Opaque-Box E2E Tests for Fleet Profiles, 8-Intent Slicer & 3MF Forensics F9–F11 (17 tests)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from tests.e2e.helpers import (
    PROFILES_BBL_DIR,
    assert_cli_ok,
    create_bambu_studio_cli_shim,
    inspect_png,
    write_binary_stl_box,
    write_multicolor_3mf,
    write_overhang_ledge_stl,
)

EXPECTED_22_RECEIPT_KEYS: frozenset[str] = frozenset({
    "slice_sha256",
    "gcode_3mf_path",
    "gcode_md5",
    "plate_index",
    "printer_model",
    "printer_model_id",
    "nozzle_diameter_mm",
    "bed_type",
    "part_intent",
    "slicer_backend_used",
    "estimated_time_s",
    "estimated_weight_g",
    "max_z_height_mm",
    "bbox_mm",
    "support_used",
    "brim_used",
    "filaments",
    "preview_png_path",
    "workarounds_applied",
    "checks_passed",
    "check_results",
    "verified_at_utc",
})


# ---------------------------------------------------------------------------
# F9 — Bambu Fleet Registry & 3-Layer Recursive JSON Profile Flattener (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f09_bundled_bbl_profile_tree_exists_under_skill_resources(plugin_root_guard) -> None:
    assert PROFILES_BBL_DIR.is_dir()
    assert (PROFILES_BBL_DIR / "machine" / "Bambu Lab P2S 0.4 nozzle.json").is_file()
    assert (PROFILES_BBL_DIR / "machine" / "Bambu Lab P2S.json").is_file()
    assert (PROFILES_BBL_DIR / "process" / "0.20mm Standard @BBL P2S.json").is_file()
    assert (PROFILES_BBL_DIR / "filament" / "Bambu PLA Basic @BBL P2S.json").is_file()


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f09_setup_environment_exposes_all_9_fleet_models_with_p2s_n7_default(
    cli_runner, plugin_root_guard
) -> None:
    res = assert_cli_ok(cli_runner("bambu_setup_environment", {}))
    assert res["default_printer_model"] == "Bambu Lab P2S"
    by_id = {p["model_id"]: p for p in res["supported_printers"]}
    for expected_id in ("N7", "BL-P001", "C13", "C12", "C11", "N2S", "N1", "O1S", "O1D"):
        assert expected_id in by_id
    assert by_id["N7"]["build_volume_mm"] == [256.0, 256.0, 256.0]
    assert by_id["N1"]["build_volume_mm"] == [180.0, 180.0, 180.0]
    assert by_id["O1D"]["build_volume_mm"] == [350.0, 320.0, 325.0]


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f09_flattened_p2s_profile_fixes_density_zero_and_200x200_bed_bug(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p2s_cube.stl", sx=20.0, sy=20.0, sz=20.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "printer_model": "Bambu Lab P2S"},
        )
    )
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert "inherits" not in proj
    assert "include" not in proj
    assert proj["printable_area"] == ["0x0", "256x0", "256x256", "0x256"]
    assert str(proj["printable_height"]) == "256"
    dens = proj["filament_density"]
    dens_val = float(dens[0] if isinstance(dens, list) else dens)
    assert dens_val >= 1.20
    fil_id = proj.get("filament_id")
    assert (fil_id[0] if isinstance(fil_id, list) else fil_id) == "GFA00"


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f09_flattener_merges_include_templates_and_strips_9699_compatible_printers(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    log_path = tmp_path / "cli_captured.json"
    shim_dir = tmp_path / "shim_bin"
    create_bambu_studio_cli_shim(shim_dir, log_file=log_path)
    stl = write_binary_stl_box(tmp_path / "shim_cube.stl", sx=20.0, sy=20.0, sz=10.0)

    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "printer_model": "Bambu Lab P2S"},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert res["slicer_backend_used"] == "bambu_studio_cli"
    captured = json.loads(log_path.read_text(encoding="utf-8"))
    assert len(captured["settings"]) >= 2
    machine_cfg = captured["settings"][0]
    process_cfg = captured["settings"][1]
    filament_cfg = captured["filaments"][0]

    assert machine_cfg.get("from") == "system"
    assert str(machine_cfg.get("instantiation")).lower() == "true"
    assert len(str(machine_cfg.get("machine_start_gcode", ""))) > 10
    assert process_cfg.get("compatible_printers", []) == []
    assert isinstance(filament_cfg.get("filament_extruder_variant"), list)
    assert len(filament_cfg["filament_extruder_variant"]) >= 1


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f09_fleet_slicing_across_a1_mini_p1s_x1c_and_h2d(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "fleet_part.stl", sx=20.0, sy=20.0, sz=10.0)
    expected = {
        "Bambu Lab A1 Mini": ("N1", "180x180"),
        "Bambu Lab P1S": ("C12", "256x256"),
        "Bambu Lab X1C": ("BL-P001", "256x256"),
        "Bambu Lab H2D": ("O1D", "350x320"),
    }
    for model_name, (exp_id, exp_area_pt) in expected.items():
        res = assert_cli_ok(
            cli_runner(
                "bambu_auto_slice_and_audit",
                {"model_path": str(stl), "printer_model": model_name},
            )
        )
        assert res["printer_model_id"] == exp_id
        with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
            proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        assert exp_area_pt in proj["printable_area"]


# ---------------------------------------------------------------------------
# F10 — 8-Archetype Part-Intent Auto-Slicer & Headless Slicer Runner (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_builtin_planar_slicer_generates_authentic_layered_gcode_without_external_binary(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "planar_box.stl", sx=20.0, sy=20.0, sz=10.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "part_intent": "standard"},
            env_overrides={"PATH": "/usr/bin:/bin"},
        )
    )
    assert res["slicer_backend_used"] == "builtin_planar_slicer"
    assert res["estimated_weight_g"] > 0.5
    assert res["estimated_time_s"] > 30
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        gcode = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    z_moves = set(re.findall(r"Z([0-9]+\.[0-9]+)", gcode))
    assert len(z_moves) >= 45
    assert " E" in gcode
    assert ("M104" in gcode or "M109" in gcode) and ("M140" in gcode or "M190" in gcode)


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_draft_vs_fine_detail_vs_structural_intent_layer_walls_infill_progression(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "prog.stl", sx=25.0, sy=25.0, sz=20.0)
    by_intent: dict[str, dict] = {}
    layer_counts: dict[str, int] = {}
    for intent in ("draft", "standard", "structural", "fine_detail"):
        r = assert_cli_ok(
            cli_runner(
                "bambu_auto_slice_and_audit",
                {"model_path": str(stl), "part_intent": intent},
                env_overrides={"PATH": "/usr/bin:/bin"},
            )
        )
        by_intent[intent] = r
        with zipfile.ZipFile(r["gcode_3mf_path"], "r") as zf:
            gc = zf.read("Metadata/plate_1.gcode").decode("utf-8")
        m = re.search(r"total layer number:\s*(\d+)", gc)
        assert m is not None
        layer_counts[intent] = int(m.group(1))

    assert layer_counts["fine_detail"] > layer_counts["standard"] > layer_counts["draft"]
    assert (
        by_intent["structural"]["estimated_weight_g"]
        > by_intent["standard"]["estimated_weight_g"]
        > by_intent["draft"]["estimated_weight_g"]
    )


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_flexible_tpu_high_temp_engineering_and_watertight_container_intents(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "cup.stl", sx=22.0, sy=22.0, sz=16.0)

    r_ht = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "part_intent": "high_temp_engineering"})
    )
    assert r_ht["brim_used"] is True
    assert r_ht["filaments"][0]["bed_temp_c"] >= 85

    r_tpu = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "part_intent": "flexible_tpu"})
    )
    assert "TPU" in r_tpu["filaments"][0]["filament_type"].upper()

    r_wt = assert_cli_ok(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "part_intent": "watertight_container"})
    )
    with zipfile.ZipFile(r_wt["gcode_3mf_path"], "r") as zf:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert int(proj["wall_loops"]) >= 4
    assert int(proj["bottom_shell_layers"]) >= 6


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_multi_color_batch_intent_maps_multiple_filaments_and_colors(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    mc = write_multicolor_3mf(tmp_path / "two_col.3mf", extruders=(1, 2))
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": str(mc),
                "part_intent": "multi_color_batch",
                "filament_colors": ["#111111", "#EEEEEE"],
                "quantity": 2,
            },
        )
    )
    assert len(res["filaments"]) == 2
    assert res["filaments"][0]["color_hex"].upper() == "#111111"
    assert res["filaments"][1]["color_hex"].upper() == "#EEEEEE"


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_overhang_support_angle_conversion_90_minus_theta_vert_and_user_overrides(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    ledge = write_overhang_ledge_stl(tmp_path / "ledge.stl")
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": str(ledge),
                "overrides": {"sparse_infill_density": "30%", "enable_support": True},
            },
        )
    )
    assert res["support_used"] is True
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert proj["sparse_infill_density"] == "30%"
    ang = int(float(proj["support_threshold_angle"]))
    assert 15 <= ang <= 45


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_external_bambu_studio_cli_runner_verifies_result_json_zero(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "bs_bin"
    create_bambu_studio_cli_shim(shim_dir)
    stl = write_binary_stl_box(tmp_path / "cli_ok.stl", sx=20.0, sy=20.0, sz=10.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert res["slicer_backend_used"] == "bambu_studio_cli"
    assert res["checks_passed"] is True


# ---------------------------------------------------------------------------
# F11 — 10-Point .gcode.3mf Forensic Validator & Cryptographic Receipt (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_gcode_3mf_zip_contains_all_8_mandatory_bambu_entries_and_matching_md5(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "eight_entries.stl", sx=22.0, sy=22.0, sz=12.0)
    res = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        for req in (
            "Metadata/slice_info.config",
            "Metadata/model_settings.config",
            "Metadata/project_settings.config",
            "Metadata/plate_1.gcode",
            "Metadata/plate_1.gcode.md5",
            "Metadata/plate_1.json",
            "Metadata/plate_1.png",
            "3D/3dmodel.model",
        ):
            assert req in names
        gcode_b = zf.read("Metadata/plate_1.gcode")
        md5_txt = zf.read("Metadata/plate_1.gcode.md5").decode("ascii").strip().upper()
    calc_md5 = hashlib.md5(gcode_b).hexdigest().upper()
    assert calc_md5 == md5_txt
    assert res["gcode_md5"] == calc_md5


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_repairs_bambu_02_08_double_quote_xml_in_model_settings_config(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "bs_dq"
    create_bambu_studio_cli_shim(shim_dir, double_quotes_xml=True)
    stl = write_binary_stl_box(tmp_path / "dq.stl", sx=20.0, sy=20.0, sz=10.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert "xml_double_quote_sanitized" in res["workarounds_applied"]
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        xml_txt = zf.read("Metadata/model_settings.config").decode("utf-8")
    root = ET.fromstring(xml_txt)
    assert root.tag == "config"


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_computes_empty_weight_fallback_from_used_m_times_cross_section_times_density(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "bs_ew"
    create_bambu_studio_cli_shim(
        shim_dir,
        empty_weight=True,
        used_m_override=10.0,
        prediction_s_override=1800,
    )
    stl = write_binary_stl_box(tmp_path / "ew.stl", sx=30.0, sy=30.0, sz=20.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert "weight_computed_from_used_m" in res["workarounds_applied"]
    assert res["estimated_weight_g"] == pytest.approx(10.0 * 2.405281875 * 1.26, rel=0.02)


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_backfills_512x512_plate_1_png_when_headless_cli_omits_thumbnail(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "bs_nopng"
    create_bambu_studio_cli_shim(shim_dir, include_plate_png=False)
    stl = write_binary_stl_box(tmp_path / "nopng.stl", sx=22.0, sy=22.0, sz=14.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert "plate_png_injected" in res["workarounds_applied"]
    with zipfile.ZipFile(res["gcode_3mf_path"], "r") as zf:
        png_bytes = zf.read("Metadata/plate_1.png")
    info = inspect_png(png_bytes)
    assert (info["width"], info["height"]) == (512, 512)
    assert info["is_non_blank"] is True


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_persists_complete_22_field_forensic_slice_receipt_matching_disk_sha256(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "rec22.stl", sx=24.0, sy=24.0, sz=12.0)
    res = assert_cli_ok(cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl)}))
    sha = res["slice_sha256"]
    receipt_file = plugin_data_dir / "receipts" / f"{sha}.json"
    assert receipt_file.is_file()
    rdoc = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert EXPECTED_22_RECEIPT_KEYS.issubset(set(rdoc.keys()))
    assert len(rdoc["check_results"]) == 10
    assert rdoc["checks_passed"] is True
    disk_sha = hashlib.sha256(Path(rdoc["gcode_3mf_path"]).read_bytes()).hexdigest()
    assert disk_sha == sha


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_mass_and_flow_rate_plausibility_within_2_to_60_g_per_h(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "flow_box.stl", sx=30.0, sy=30.0, sz=15.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "part_intent": "standard"},
            env_overrides={"PATH": "/usr/bin:/bin"},
        )
    )
    flow_g_per_h = res["estimated_weight_g"] / (res["estimated_time_s"] / 3600.0)
    assert 2.0 <= flow_g_per_h <= 60.0
