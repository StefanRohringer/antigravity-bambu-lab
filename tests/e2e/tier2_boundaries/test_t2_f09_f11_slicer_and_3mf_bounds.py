"""Tier 2 Boundary, Malformed-Input & Forensic Rejection E2E Tests for Slicer & 3MF F9–F11 (17 tests)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import zipfile

import pytest

from tests.e2e.helpers import (
    WORKSPACE_ROOT,
    assert_cli_error,
    assert_cli_ok,
    create_bambu_studio_cli_shim,
    resolve_host_python,
    write_binary_stl_box,
    write_multicolor_3mf,
)


def _write_custom_faulty_slicer_shim(
    bin_dir: Path,
    *,
    printer_model_id: str = "N7",
    nozzle_temp_c: int = 220,
    bed_temp_c: int = 55,
    omit_plate_gcode: bool = False,
) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "bambu-studio"
    py = resolve_host_python()
    shim.write_text(
        f"#!{py}\n"
        "import json, os, sys, zipfile\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(WORKSPACE_ROOT)!r})\n"
        "from tests.e2e.helpers import build_synthetic_gcode_3mf\n"
        "argv = sys.argv[1:]\n"
        "if '--version' in argv: print('BambuStudio-02.08.00.50'); sys.exit(0)\n"
        "out_dir = Path(argv[argv.index('--outputdir') + 1]) if '--outputdir' in argv else Path.cwd()\n"
        "exp = argv[argv.index('--export-3mf') + 1] if '--export-3mf' in argv else 'out.gcode.3mf'\n"
        "target = Path(exp) if os.path.isabs(exp) else (out_dir / exp)\n"
        "out_dir.mkdir(parents=True, exist_ok=True)\n"
        "(out_dir / 'result.json').write_text(json.dumps({'return_code': 0, 'error_string': ''}), encoding='utf-8')\n"
        f"build_synthetic_gcode_3mf(target, printer_model_id={printer_model_id!r}, "
        f"nozzle_temp_c={nozzle_temp_c!r}, bed_temp_c={bed_temp_c!r})\n"
        f"if {omit_plate_gcode!r}:\n"
        "    tmp_z = target.with_suffix('.tmp.zip')\n"
        "    with zipfile.ZipFile(target, 'r') as zin, zipfile.ZipFile(tmp_z, 'w') as zout:\n"
        "        for item in zin.infolist():\n"
        "            if item.filename != 'Metadata/plate_1.gcode':\n"
        "                zout.writestr(item, zin.read(item.filename))\n"
        "    tmp_z.replace(target)\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shim


# ---------------------------------------------------------------------------
# F9 — Bambu Fleet Registry & 3-Layer Recursive JSON Profile Flattener Bounds (5)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f09_bound_slice_with_unknown_printer_model_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "c.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "printer_model": "Prusa MK4S"}),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f09_bound_p2s_rejects_unsupported_cool_plate_and_3d_effect_plate(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "p2s_bed.stl", sx=20.0, sy=20.0, sz=10.0)
    for bad_plate in ("Cool Plate", "3D Effect Plate"):
        assert_cli_error(
            cli_runner(
                "bambu_auto_slice_and_audit",
                {
                    "model_path": str(stl),
                    "printer_model": "Bambu Lab P2S",
                    "overrides": {"curr_bed_type": bad_plate},
                },
            ),
            expected_exit=2,
        )


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f09_bound_unknown_filament_preset_name_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "bad_fil.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "filament_preset": "NonExistent Unobtanium @BBL P2S"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f09_bound_boolean_and_numeric_overrides_stringified_for_bambu_cli_compat(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    log_path = tmp_path / "ov_log.json"
    shim_dir = tmp_path / "ov_bin"
    create_bambu_studio_cli_shim(shim_dir, log_file=log_path)
    stl = write_binary_stl_box(tmp_path / "ov.stl", sx=20.0, sy=20.0, sz=10.0)

    assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": str(stl),
                "overrides": {"enable_prime_tower": True, "wall_loops": 5},
            },
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    captured = json.loads(log_path.read_text(encoding="utf-8"))
    proc_cfg = captured["settings"][1]
    assert proc_cfg["enable_prime_tower"] == "1"
    assert proc_cfg["wall_loops"] == "5"


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f09_bound_multicolor_filament_colour_count_matches_loaded_filament_slots(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    log_path = tmp_path / "mc_log.json"
    shim_dir = tmp_path / "mc_bin"
    create_bambu_studio_cli_shim(shim_dir, log_file=log_path)
    mc = write_multicolor_3mf(tmp_path / "mc2.3mf", extruders=(1, 2))

    assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {
                "model_path": str(mc),
                "part_intent": "multi_color_batch",
                "filament_colors": ["#FF0000", "#00FF00"],
            },
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    captured = json.loads(log_path.read_text(encoding="utf-8"))
    assert len(captured["filaments"]) == 2
    argv_joined = " ".join(captured["argv"])
    assert "#FF0000" in argv_joined or "#FF0000" in json.dumps(captured["filaments"])
    assert "#00FF00" in argv_joined or "#00FF00" in json.dumps(captured["filaments"])


# ---------------------------------------------------------------------------
# F10 — 8-Archetype Part-Intent Auto-Slicer & Headless Runner Bounds (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_invalid_part_intent_archetype_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "bad_int.stl", sx=20.0, sy=20.0, sz=10.0)
    err = assert_cli_error(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": str(stl), "part_intent": "hyperdrive_warp"}),
        expected_exit=2,
    )
    assert "standard" in err["message"] and "structural" in err["message"]


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_bambu_studio_cli_exit0_with_nonzero_result_json_return_code_rejected(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "fail_res_bin"
    create_bambu_studio_cli_shim(shim_dir, fail_result_json=True, exit_code=0)
    stl = write_binary_stl_box(tmp_path / "fail_res.stl", sx=20.0, sy=20.0, sz=10.0)
    err = assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )
    assert "result.json" in err["message"] or "return_code" in err["message"] or "slice_failed" in err["message"]


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_nonexistent_model_path_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    assert_cli_error(
        cli_runner("bambu_auto_slice_and_audit", {"model_path": "/tmp/missing_mesh_404.stl"}),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_part_exceeding_a1_mini_bed_rejected_by_slicer_audit(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bar = write_binary_stl_box(tmp_path / "bar220.stl", sx=220.0, sy=40.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(bar), "printer_model": "Bambu Lab A1 Mini"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_flexible_tpu_with_ams_surfaces_ams_warning_or_external_spool_guidance(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bumper = write_binary_stl_box(tmp_path / "tpu_bumper.stl", sx=20.0, sy=20.0, sz=10.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(bumper), "part_intent": "flexible_tpu"},
        )
    )
    warnings_joined = " ".join(res.get("warnings", [])).lower()
    assert "tpu" in warnings_joined and ("ams" in warnings_joined or "external" in warnings_joined)


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_bound_quantity_overflowing_single_256x256_plate_rejected_cleanly(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    big = write_binary_stl_box(tmp_path / "b100.stl", sx=100.0, sy=100.0, sz=20.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(big), "printer_model": "Bambu Lab P2S", "quantity": 25},
        ),
        expected_exit=2,
    )


# ---------------------------------------------------------------------------
# F11 — 10-Point .gcode.3mf Forensic Validator & Receipt Boundaries (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_plate_1_gcode_md5_mismatch_rejected_exit2(
    cli_runner, plugin_data_dir: Path, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "bad_md5_bin"
    create_bambu_studio_cli_shim(shim_dir, corrupt_gcode_md5=True)
    stl = write_binary_stl_box(tmp_path / "md5.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )
    assert list((plugin_data_dir / "receipts").glob("*.json")) == []


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_outside_true_in_slice_info_config_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "out_bin"
    create_bambu_studio_cli_shim(shim_dir, outside_override="true")
    stl = write_binary_stl_box(tmp_path / "out.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_wrong_printer_model_id_in_slice_info_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim_dir = tmp_path / "wrong_id_bin"
    _write_custom_faulty_slicer_shim(shim_dir, printer_model_id="C11")
    stl = write_binary_stl_box(tmp_path / "wid.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl), "printer_model": "Bambu Lab P2S"},
            env_overrides={"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_unsafe_345c_nozzle_or_135c_bed_temperature_in_gcode_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "hot.stl", sx=20.0, sy=20.0, sz=10.0)

    s1 = tmp_path / "noz345"
    _write_custom_faulty_slicer_shim(s1, nozzle_temp_c=345, bed_temp_c=55)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{s1}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )

    s2 = tmp_path / "bed135"
    _write_custom_faulty_slicer_shim(s2, nozzle_temp_c=220, bed_temp_c=135)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{s2}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_implausible_mass_flow_rate_outside_2_to_60_g_per_h_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "flow_bad.stl", sx=20.0, sy=20.0, sz=10.0)

    s_fast = tmp_path / "flow_fast"
    create_bambu_studio_cli_shim(s_fast, weight_g_override=250.0, prediction_s_override=60)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{s_fast}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )

    s_slow = tmp_path / "flow_slow"
    create_bambu_studio_cli_shim(s_slow, weight_g_override=0.01, prediction_s_override=36000)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{s_slow}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_bound_missing_mandatory_zip_entry_plate_1_gcode_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    s_miss = tmp_path / "no_gcode"
    _write_custom_faulty_slicer_shim(s_miss, omit_plate_gcode=True)
    stl = write_binary_stl_box(tmp_path / "miss.stl", sx=20.0, sy=20.0, sz=10.0)
    assert_cli_error(
        cli_runner(
            "bambu_auto_slice_and_audit",
            {"model_path": str(stl)},
            env_overrides={"PATH": f"{s_miss}:{os.environ.get('PATH', '')}"},
        ),
        expected_exit=2,
    )
    _ = zipfile
