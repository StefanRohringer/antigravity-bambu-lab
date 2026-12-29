"""Unit tests for M1 Pydantic v2 shared data models and interface contracts (bambu_runtime.models)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import TypeAdapter, ValidationError

import bambu_runtime.models as models_mod
from bambu_runtime import (
    EXTERNAL_SPOOL_TRAY_ID,
    FORENSIC_3MF_CHECK_IDS,
    MODEL_NAME_TO_ID,
    PART_INTENT_ARCHETYPES,
    PRINTABILITY_CHECK_IDS,
    AmsTrayState,
    CoercedInt,
    DiscoveredPrinter,
    FilamentSlotRequirement,
    ForensicSliceReceipt,
    HmsFault,
    NormalizedModelArtifact,
    PluginPaths,
    PrintabilityCheckItem,
    PrintabilityReport,
    PrintDispatchOptions,
    PrinterConfig,
    PrinterLiveState,
    PrinterModelSpec,
    PrintJobResult,
    PrintOutcomeRecord,
    SliceAuditResult,
    format_duration_s,
    infer_printer_model_id,
    mask_serial,
    parse_duration_seconds,
    parse_weight_grams,
)


def test_models_module_imports_only_stdlib_and_pydantic() -> None:
    src_path = Path(models_mod.__file__).resolve()
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    allowed_roots = set(sys.stdlib_module_names) | {"pydantic"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root in allowed_roots, f"Forbidden non-stdlib import {alias.name!r} in models.py"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root in allowed_roots, f"Forbidden non-stdlib import {node.module!r} in models.py"


def test_canonical_constants_and_fleet_model_inference() -> None:
    assert len(PRINTABILITY_CHECK_IDS) == 10
    assert PRINTABILITY_CHECK_IDS == (
        "non_empty_clean",
        "manifold_watertight",
        "positive_volume",
        "unit_scale_sanity",
        "build_envelope_fit",
        "bed_adhesion_stability",
        "overhang_and_bridges",
        "min_wall_thickness",
        "assembly_clearance",
        "multicolor_3mf_extruders",
    )
    assert len(FORENSIC_3MF_CHECK_IDS) == 10
    assert len(PART_INTENT_ARCHETYPES) == 8
    assert "Bambu Lab P2S".lower() in MODEL_NAME_TO_ID

    assert infer_printer_model_id("Bambu Lab P2S") == "N7"
    assert infer_printer_model_id("Bambu Lab P2S 0.4 nozzle") == "N7"
    assert infer_printer_model_id("Bambu Lab X1C") == "BL-P001"
    assert infer_printer_model_id("Bambu Lab X1E 0.4 nozzle") == "C13"
    assert infer_printer_model_id("Bambu Lab X1") == "BL-P002"
    assert infer_printer_model_id("Bambu Lab P1S") == "C12"
    assert infer_printer_model_id("Bambu Lab P1P") == "C11"
    assert infer_printer_model_id("Bambu Lab A1") == "N2S"
    assert infer_printer_model_id("Bambu Lab A1 Mini 0.4 nozzle") == "N1"
    assert infer_printer_model_id("Bambu Lab H2S") == "O1S"
    assert infer_printer_model_id("Bambu Lab H2D Pro") == "O1D"
    assert infer_printer_model_id("Unknown Custom Printer", fallback="N7") == "N7"


def test_utility_helpers_serial_duration_and_weight_parsers() -> None:
    assert mask_serial(None) == "[UNCONFIGURED]"
    assert mask_serial("   ") == "[UNCONFIGURED]"
    assert mask_serial("123456") == "***"
    assert mask_serial("01P00A3B1200456") == "01P***456"
    assert mask_serial("01P***456") == "01P***456"

    assert format_duration_s(45) == "45s"
    assert format_duration_s(2700) == "45m"
    assert format_duration_s(750) == "12m 30s"
    assert format_duration_s(6600) == "1h 50m"

    assert parse_weight_grams(None) is None
    assert parse_weight_grams(41) == 41.0
    assert parse_weight_grams("41g") == 41.0
    assert parse_weight_grams("41,5 g") == 41.5
    assert parse_weight_grams("12.25 grams") == 12.25

    assert parse_duration_seconds(None) is None
    assert parse_duration_seconds("1h50") == 6600
    assert parse_duration_seconds("0h35") == 2100
    assert parse_duration_seconds("1h 50m 30s") == 6630
    assert parse_duration_seconds("45m") == 2700
    assert parse_duration_seconds("90s") == 90
    assert parse_duration_seconds("01:50") == 6600
    assert parse_duration_seconds("01:50:15") == 6615
    assert parse_duration_seconds(110) == 6600
    assert parse_duration_seconds("110") == 6600


def test_plugin_paths_and_printer_model_spec_roundtrip(tmp_path: Path) -> None:
    root = tmp_path / "plugin_root"
    data = tmp_path / "plugin_data"
    paths = PluginPaths.from_roots(root, data)
    assert set(PluginPaths.model_fields.keys()) == {
        "plugin_root",
        "data_dir",
        "venv_dir",
        "secrets_dir",
        "receipts_dir",
        "work_dir",
        "export_dir",
        "history_file",
        "printer_config_file",
    }
    assert paths.export_dir == data / "druckdateien"
    assert paths.history_file == data / "print_history.jsonl"
    assert paths.printer_config_file == data / "printers.json"
    assert paths.bin_dir == data / "bin"

    dumped = paths.to_dict()
    assert dumped["export_dir"] == str(data / "druckdateien")
    reloaded = PluginPaths.model_validate_json(paths.to_json())
    assert reloaded == paths

    p2s = PrinterModelSpec(
        model_id="N7",
        canonical_name="Bambu Lab P2S",
        default_machine_preset="Bambu Lab P2S 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL P2S",
        default_filament_preset="Bambu PLA Basic @BBL P2S",
        unsupported_bed_types=["Cool Plate", "3D Effect Plate"],
    )
    assert len(PrinterModelSpec.model_fields) == 14
    assert p2s.build_volume_mm == (256.0, 256.0, 256.0)
    assert p2s.project_file_url_scheme == "ftp"
    assert p2s.camera_protocol == "rtsps_322"
    assert p2s.uses_ams_mapping2 is True
    assert p2s.uses_integer_cali_flags is True
    assert PrinterModelSpec.model_validate_json(p2s.to_json()) == p2s


def test_printability_and_normalized_artifact_with_numpy_and_path_coercion(tmp_path: Path) -> None:
    # Simulate a custom numpy-like scalar class AND real numpy scalars/arrays
    FakeNpScalar = type(
        "FakeNpScalar",
        (),
        {"__module__": "numpy.core", "ndim": 0, "item": lambda self: 42.5},
    )

    chk = PrintabilityCheckItem(
        check_id="manifold_watertight",
        name="2-Manifold Watertightness",
        passed=np.bool_(True),  # type: ignore[arg-type]
        value=np.array([1.0, 2.0, 3.0]),
        threshold=25.0,  # type: ignore[arg-type]
        remediation_applied=None,
        message="Watertight mesh confirmed",
    )
    assert chk.passed is True
    assert chk.threshold == "25.0"
    assert chk.to_dict()["value"] == [1.0, 2.0, 3.0]

    report = PrintabilityReport(
        passed=np.bool_(True),  # type: ignore[arg-type]
        watertight=np.bool_(True),  # type: ignore[arg-type]
        is_winding_consistent=np.bool_(True),  # type: ignore[arg-type]
        volume_mm3=np.float64(12500.0),  # type: ignore[arg-type]
        bbox_mm=(np.float64(30.0), np.float64(20.0), np.float64(15.0)),  # type: ignore[arg-type]
        bed_contact_area_mm2=FakeNpScalar(),  # type: ignore[arg-type]
        floating_islands_count="1.0",  # type: ignore[arg-type]
        checks=[chk],
    )
    assert len(PrintabilityReport.model_fields) == 16
    assert report.bed_contact_area_mm2 == 42.5
    assert report.floating_islands_count == 1

    art = NormalizedModelArtifact(
        canonical_stl_path=tmp_path / "part.stl",  # type: ignore[arg-type]
        canonical_3mf_path=tmp_path / "part.3mf",  # type: ignore[arg-type]
        step_path=tmp_path / "part.step",  # type: ignore[arg-type]
        source_format="step",
        part_name="clip",
        quantity="2",  # type: ignore[arg-type]
        printability=report,
        contact_sheet_png_path=tmp_path / "sheet.png",  # type: ignore[arg-type]
        viewer_mesh_b64="e30=",
    )
    assert len(NormalizedModelArtifact.model_fields) == 12
    assert isinstance(art.canonical_stl_path, str)
    assert art.quantity == 2
    assert NormalizedModelArtifact.model_validate_json(art.to_json()).part_name == "clip"


def test_forensic_slice_receipt_and_slice_audit_result_dual_mirroring(tmp_path: Path) -> None:
    fil = FilamentSlotRequirement(
        project_slot_1based="1",  # type: ignore[arg-type]
        filament_id="GFA00",
        filament_type="PLA",
        color_hex="#00AE42",
        used_g=41.2,
        used_m=13.8,
        nozzle_temp_c="220.0",  # type: ignore[arg-type]
        bed_temp_c="55.0",  # type: ignore[arg-type]
    )
    assert fil.nozzle_temp_c == 220 and fil.bed_temp_c == 55

    raw_sha_upper = "AB" * 32
    raw_md5_lower = "cd" * 16
    receipt = ForensicSliceReceipt(
        slice_sha256=f"  {raw_sha_upper}  ",
        gcode_3mf_path=tmp_path / "clip.gcode.3mf",  # type: ignore[arg-type]
        gcode_md5=f" {raw_md5_lower} ",
        estimated_time_s="5423.4",  # type: ignore[arg-type]
        estimated_weight_g=41.25,
        max_z_height_mm=24.0,
        bbox_mm=(40.0, 30.0, 24.0),
        filaments=[fil],
        preview_png_path=tmp_path / "plate_1.png",  # type: ignore[arg-type]
        workarounds_applied=["xml_double_quote_sanitized"],
        checks_passed=True,
        check_results=[{"check_id": cid, "passed": True} for cid in FORENSIC_3MF_CHECK_IDS],
    )
    assert len(ForensicSliceReceipt.model_fields) == 22
    assert receipt.slice_sha256 == raw_sha_upper.lower()
    assert receipt.gcode_md5 == raw_md5_lower.upper()
    assert receipt.estimated_time_s == 5423
    assert receipt.formatted_duration == "1h 30m"

    audit = SliceAuditResult(receipt=receipt, receipt_path=tmp_path / "receipt.json")  # type: ignore[arg-type]
    dumped = audit.to_dict()
    assert dumped["passed"] is True
    assert dumped["checks_passed"] is True
    assert dumped["slice_sha256"] == receipt.slice_sha256
    assert dumped["receipt"]["slice_sha256"] == receipt.slice_sha256
    assert dumped["estimated_weight_g"] == 41.25
    assert dumped["estimated_time_s"] == 5423
    assert len(dumped["filaments"]) == 1
    assert "Bambu Lab P2S" in dumped["summary"]


def test_telemetry_printer_config_secret_stripping_and_port_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tray = AmsTrayState(ams_id=1, slot_id=2, tray_type="PLA", color_hex="#FF0000")
    assert tray.global_tray_id == 6
    assert tray.remain_pct == -1

    ext_spool = AmsTrayState(ams_id=254, slot_id=0, tray_type="PETG")
    assert ext_spool.global_tray_id == EXTERNAL_SPOOL_TRAY_ID

    fault = HmsFault(hms_code="0700_2000_0002_0001", severity="serious", module="ams")
    assert "0700_2000_0002_0001" in fault.wiki_url

    state = PrinterLiveState(ams_trays=[tray], external_spool=ext_spool, hms_faults=[fault])
    assert len(PrinterLiveState.model_fields) == 25
    assert state.gcode_state == "OFFLINE"

    # PrinterConfig strips forbidden raw secrets even with extra="allow"
    cfg = PrinterConfig(
        printer_model="Bambu Lab P1S",
        transport_mode="lan_direct",
        printer_ip="127.0.0.1:18883",
        serial="01S00C4A9998887",
        access_code="87654321",  # type: ignore[call-arg]
        bridge_token="tok_secret",  # type: ignore[call-arg]
        password="pw_secret",  # type: ignore[call-arg]
        custom_note="lab-bench",  # type: ignore[call-arg]
    )
    assert cfg.model_id == "C12"
    assert cfg.serial_masked == "01S***887"
    assert cfg.effective_host() == "127.0.0.1"
    assert cfg.effective_mqtt_port() == 18883
    assert cfg.effective_ftps_port() == 990

    monkeypatch.setenv("BAMBU_FTPS_PORT", "19990")
    monkeypatch.setenv("BAMBU_CAMERA_PORT", "16000")
    assert cfg.effective_ftps_port() == 19990
    assert cfg.effective_camera_port(6000) == 16000

    raw_dump = cfg.to_dict()
    for secret_key in ("access_code", "bridge_token", "password"):
        assert secret_key not in raw_dump
    assert raw_dump["custom_note"] == "lab-bench"

    redacted = cfg.to_redacted_dict()
    assert "serial" not in redacted
    assert redacted["serial_masked"] == "01S***887"

    disc = DiscoveredPrinter(ip="192.168.1.50", serial_masked="01P***123", name="Studio P2S", model_id="N7")
    assert disc.connect_mode == "lan"


def test_dispatch_job_and_print_outcome_record_gedruckt_calibration(tmp_path: Path) -> None:
    opts = PrintDispatchOptions(slice_sha256="  " + ("CD" * 32) + "  ", ams_slot_mapping=["0", "2"])  # type: ignore[list-item]
    assert opts.slice_sha256 == "cd" * 32
    assert opts.ams_slot_mapping == [0, 2]

    job = PrintJobResult(
        job_id="job_001",
        dispatched=True,
        remote_path_or_export_path=tmp_path / "P007_v1.gcode.3mf",  # type: ignore[arg-type]
    )
    assert job.to_dict()["remote_path_or_export_path"].endswith("P007_v1.gcode.3mf")

    ok_rec = PrintOutcomeRecord(
        job_id="P007",
        status="ok",
        estimated_weight_g=40.0,
        actual_weight_g="41g",  # type: ignore[arg-type]
        estimated_time_s=6000,
        actual_duration_str="1h50",
    )
    assert ok_rec.succeeded is True
    assert ok_rec.actual_weight_g == 41.0
    assert ok_rec.actual_time_s == 6600
    assert ok_rec.weight_calibration_factor == pytest.approx(1.025)
    assert ok_rec.time_calibration_factor == pytest.approx(1.1)

    fehl_rec = PrintOutcomeRecord(
        job_id="P007",
        status="fehl",
        actual_weight_g="18,5 g",  # type: ignore[arg-type]
        actual_duration_str="0h35",
        failure_mode="bed_adhesion",
        remediation_advice="Enable outer brim and clean Textured PEI plate",  # type: ignore[arg-type]
    )
    assert fehl_rec.succeeded is False
    assert fehl_rec.actual_weight_g == 18.5
    assert fehl_rec.actual_time_s == 2100
    assert fehl_rec.remediation_advice == ["Enable outer brim and clean Textured PEI plate"]
    assert "Enable outer brim" in fehl_rec.remediation_summary


def test_coerced_int_rejects_python_and_numpy_booleans(tmp_path: Path) -> None:
    coerced_adapter = TypeAdapter(CoercedInt)
    dummy_3mf = str(tmp_path / "a.gcode.3mf")
    for bool_val in (True, False, np.bool_(True), np.bool_(False)):
        with pytest.raises(ValidationError):
            coerced_adapter.validate_python(bool_val)
        with pytest.raises(ValidationError):
            FilamentSlotRequirement(nozzle_temp_c=bool_val)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            ForensicSliceReceipt(
                slice_sha256="a" * 64,
                gcode_3mf_path=dummy_3mf,
                gcode_md5="B" * 32,
                estimated_time_s=bool_val,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            AmsTrayState(remain_pct=bool_val)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            PrinterLiveState(stage_code=bool_val)  # type: ignore[arg-type]


def test_non_finite_floats_and_overflow_strings_raise_validation_error_and_preserve_roundtrip() -> None:
    non_finite_inputs = (
        "inf",
        "-inf",
        "nan",
        "1e500",
        "-1e500",
        float("inf"),
        float("-inf"),
        float("nan"),
        np.float64("inf"),
        np.float64("nan"),
    )
    for bad_val in non_finite_inputs:
        with pytest.raises(ValidationError):
            FilamentSlotRequirement(nozzle_temp_c=bad_val)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            PrintOutcomeRecord(job_id="J1", status="ok", actual_weight_g=bad_val, estimated_weight_g=10.0)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            PrintOutcomeRecord(job_id="J1", status="ok", estimated_weight_g=bad_val)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            PrintOutcomeRecord(job_id="J1", status="ok", weight_calibration_factor=bad_val)  # type: ignore[arg-type]

    # actual_duration_str="inf" / "1e500" / "nan" must NEVER crash with uncaught OverflowError and must round-trip JSON
    for dur_str in ("inf", "-inf", "nan", "1e500"):
        rec = PrintOutcomeRecord(job_id="J1", status="ok", actual_duration_str=dur_str)
        assert rec.actual_time_s is None
        reloaded = PrintOutcomeRecord.model_validate_json(rec.to_json())
        assert reloaded == rec

    # Standalone helpers raise clean ValueError (never OverflowError) on non-finite values and booleans
    for bad_num in (float("inf"), float("-inf"), float("nan"), np.float64("inf"), True, np.bool_(False)):
        with pytest.raises(ValueError):
            format_duration_s(bad_num)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            parse_duration_seconds(bad_num)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            parse_weight_grams(bad_num)

    for overflow_str in ("inf", "-inf", "nan", "1e500", "1e308"):
        with pytest.raises(ValueError):
            parse_duration_seconds(overflow_str)
    for overflow_weight in ("inf", "-inf", "nan", "1e500g"):
        with pytest.raises(ValueError):
            parse_weight_grams(overflow_weight)


def test_numpy_dict_keys_and_sets_serialize_cleanly_to_json() -> None:
    chk = PrintabilityCheckItem(
        check_id="multicolor_3mf_extruders",
        name="Extruders",
        passed=True,
        value={
            np.int64(1): np.float64(42.0),
            np.str_("slots"): {np.int64(2), np.int64(3)},
            "frozen": frozenset({np.float32(1.5)}),
        },
    )
    assert type(next(k for k in chk.value if k == 1)) is int
    assert chk.value[1] == 42.0
    dumped = chk.to_dict()
    assert dumped["value"]["1"] == 42.0
    assert sorted(dumped["value"]["slots"]) == [2, 3]
    assert dumped["value"]["frozen"] == [1.5]

    json_text = chk.to_json()
    reloaded = PrintabilityCheckItem.model_validate_json(json_text)
    assert reloaded.to_dict()["value"]["1"] == 42.0


def test_printer_config_ipv6_bracketed_host_port_and_extra_secret_redaction() -> None:
    cfg_v6_port = PrinterConfig(printer_ip="[::1]:18883")
    assert cfg_v6_port.effective_host() == "::1"
    assert cfg_v6_port.effective_mqtt_port() == 18883

    cfg_v6_plain = PrinterConfig(printer_ip="[::1]")
    assert cfg_v6_plain.effective_host() == "::1"
    assert cfg_v6_plain.effective_mqtt_port() == 8883

    cfg_secrets = PrinterConfig(
        printer_id="p2s_direct",
        bambu_lan_access_code="DirectLanSecret",  # type: ignore[call-arg]
        passwd="DirectPasswdSecret",  # type: ignore[call-arg]
        apikey="DirectApiKeySecret",  # type: ignore[call-arg]
        authorization="Bearer DirectAuthSecret",  # type: ignore[call-arg]
        nested_meta={"x-api-key": "NestedModelKeySecret", "safe_label": "bench-a"},  # type: ignore[call-arg]
    )
    redacted = cfg_secrets.to_redacted_dict()
    text_dump = str(redacted)
    for forbidden in (
        "DirectLanSecret",
        "DirectPasswdSecret",
        "DirectApiKeySecret",
        "DirectAuthSecret",
        "NestedModelKeySecret",
    ):
        assert forbidden not in text_dump
    assert redacted["nested_meta"] == {"x-api-key": "[REDACTED]", "safe_label": "bench-a"}


def test_r2_bigint_overflow_plugin_paths_typeerror_and_unicode_port_digits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. BigInt integer / decimal string / colon duration overflow raises ValidationError (never OverflowError)
    with pytest.raises(ValidationError):
        PrintOutcomeRecord(job_id="J1", status="ok", actual_time_s="9" * 400, estimated_time_s=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PrintOutcomeRecord.model_validate_json(
            '{"job_id":"J1","status":"ok","actual_time_s":"' + ("9" * 400) + '","estimated_time_s":1}'
        )
    with pytest.raises(ValidationError):
        PrintOutcomeRecord(job_id="J1", status="ok", actual_time_s=10**400, estimated_time_s=1)

    rec_huge_colon = PrintOutcomeRecord(
        job_id="J1",
        status="ok",
        actual_duration_str=("9" * 400) + ":00",
        estimated_time_s=1,
    )
    assert rec_huge_colon.actual_time_s is None

    receipt_big = ForensicSliceReceipt(
        slice_sha256="a" * 64,
        gcode_3mf_path=str(tmp_path / "a.gcode.3mf"),
        gcode_md5="B" * 32,
        estimated_time_s=10**400,
    )
    assert "h " in receipt_big.formatted_duration

    # 2. Non-PathLike PluginPaths.data_dir raises clean ValidationError (never TypeError)
    dummy_root = str(tmp_path / "r")
    for bad_dd in (123, True, False, 3.14, [1], {"a": 1}):
        with pytest.raises(ValidationError):
            PluginPaths.model_validate({"plugin_root": dummy_root, "data_dir": bad_dd})

    # 3. Unicode superscript digits (e.g. '²') never crash port resolution with ValueError
    cfg_sup = PrinterConfig(printer_ip="127.0.0.1:\u00b2")
    assert cfg_sup.effective_host() == "127.0.0.1:\u00b2"
    assert cfg_sup.effective_mqtt_port() == 8883
    monkeypatch.setenv("BAMBU_FTPS_PORT", "\u00b2")
    monkeypatch.setenv("BAMBU_MQTT_PORT", "\u00b2")
    monkeypatch.setenv("BAMBU_CAMERA_PORT", "\u00b2")
    assert cfg_sup.effective_ftps_port() == 990
    assert cfg_sup.effective_mqtt_port() == 8883
    assert cfg_sup.effective_camera_port() == 322


