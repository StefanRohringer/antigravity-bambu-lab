"""Milestone M8 Unit Test Suite: Hardware Profile Safety, Slicer Fidelity & XML/3MF Forensic Hardening."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

import numpy as np
import pytest
import trimesh

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = WORKSPACE_ROOT / "plugins" / "bambu-lab"
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bambu_runtime.cad_pipeline import (
    CadPipelineError,
    LoadedMeshPart,
    assert_xml_no_doctype_or_entity,
    generate_parametric_cad,
    ingest_and_verify_model,
    is_unsafe_zip_member_path,
    run_blender_headless_build,
    write_3mf_archive,
    write_binary_stl,
)
from bambu_runtime.cad_pipeline.visual_qa import _ensure_safe_mplconfigdir, render_plate_thumbnail_512
from bambu_runtime.env_bootstrap import resolve_plugin_paths
from bambu_runtime.slicer_pipeline import (
    BblProfileIndex,
    SlicerPipelineError,
    audit_and_seal_gcode_3mf,
    auto_slice_and_audit,
    build_intent_slicing_plan,
    get_bundled_bbl_profiles_dir,
    get_max_bed_temp_c,
    get_model_thermal_limits,
    is_printer_enclosed,
    list_fleet_specs,
    requires_enclosed_chamber,
    resolve_printer_model_spec,
)
from bambu_runtime.slicer_pipeline.cli_slicer import _expand_bbl_gcode_template, _resolve_ssl_cert_file
from bambu_runtime.slicer_pipeline.forensic_3mf import _scan_gcode_xyz_bounds


def _make_executable(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\nimport sys\nsys.dont_write_bytecode = True\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _mutate_gcode_in_3mf(src_3mf: Path, dst_3mf: Path, mutator) -> Path:
    with zipfile.ZipFile(src_3mf, "r") as zin:
        entries = {n: zin.read(n) for n in zin.namelist()}
    gcode_txt = entries["Metadata/plate_1.gcode"].decode("utf-8")
    new_gcode = mutator(gcode_txt)
    gcode_bytes = new_gcode.encode("utf-8")
    entries["Metadata/plate_1.gcode"] = gcode_bytes
    entries["Metadata/plate_1.gcode.md5"] = (hashlib.md5(gcode_bytes).hexdigest().upper() + "\n").encode("ascii")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in entries.items():
            zout.writestr(k, v)
    dst_3mf.write_bytes(buf.getvalue())
    return dst_3mf


# ---------------------------------------------------------------------------
# 1. All 9 Machine Profiles & Bed-Bounded G-Code Template Verification (D1.1)
# ---------------------------------------------------------------------------


def test_all_9_fleet_machine_profiles_flatten_with_bed_bounded_gcode_templates() -> None:
    specs = list_fleet_specs()
    assert len(specs) == 9

    idx = BblProfileIndex(get_bundled_bbl_profiles_dir())
    for spec in specs:
        flat_m = idx.flatten("machine", spec.default_machine_preset)
        assert "inherits" not in flat_m and "include" not in flat_m
        for required_key in ("machine_start_gcode", "machine_end_gcode", "change_filament_gcode", "layer_change_gcode"):
            assert required_key in flat_m and len(str(flat_m[required_key]).strip()) > 10, (
                f"{spec.canonical_name} ({spec.model_id}) missing {required_key}"
            )

        bed_w, bed_d, bed_h = spec.build_volume_mm
        safe_end_z = min(bed_h, 22.0)

        # Expand start, filament-change, and end templates and verify every G0/G1 move stays strictly inside [0, bed]
        combined_tpl_lines = [
            "G90",
            "M83",
            *_expand_bbl_gcode_template(
                flat_m["machine_start_gcode"],
                bed_temp=55,
                nozzle_temp=220,
                safe_end_z=safe_end_z,
                next_extruder=0,
            ),
            *_expand_bbl_gcode_template(
                flat_m["change_filament_gcode"],
                bed_temp=55,
                nozzle_temp=220,
                safe_end_z=safe_end_z,
                next_extruder=1,
            ),
            *_expand_bbl_gcode_template(
                flat_m["machine_end_gcode"],
                bed_temp=55,
                nozzle_temp=220,
                safe_end_z=safe_end_z,
                next_extruder=1,
            ),
        ]
        tpl_gcode = "\n".join(combined_tpl_lines)
        ok, _, _, _, err = _scan_gcode_xyz_bounds(
            tpl_gcode,
            bed_w=bed_w,
            bed_d=bed_d,
            bed_h=bed_h,
            xy_margin_mm=0.0,  # Strict [0, bed_w] x [0, bed_d] check on our own templates!
        )
        assert ok is True, f"{spec.canonical_name} template out of strict bed bounds: {err}"

        # Specifically verify A1 Mini parks at Y175 (never Y245) and H2 models park at Y310
        if spec.model_id == "N1":
            assert "Y245" not in flat_m["machine_end_gcode"]
            assert "Y245" not in flat_m["change_filament_gcode"]
            assert "Y175" in flat_m["machine_end_gcode"]
            assert "Y175" in flat_m["change_filament_gcode"]
        elif spec.model_id == "N7":
            assert "Bambu Lab P2S (N7)" in flat_m["machine_start_gcode"]
        elif spec.model_id in ("O1S", "O1D"):
            assert "Y310" in flat_m["machine_end_gcode"]
            assert len(flat_m.get("printer_extruder_variant", [])) == 3

        # Verify prime line on X1/P1 clears front-left [0..18]x[0..28] cutter exclusion zone
        if spec.bed_exclude_zones_mm:
            for ln in combined_tpl_lines:
                code = ln.split(";", 1)[0].strip()
                if code.startswith(("G0", "G1")) and "X" in code and "Y" in code:
                    mx = re.search(r"X([0-9.]+)", code)
                    my = re.search(r"Y([0-9.]+)", code)
                    if mx and my:
                        px, py = float(mx.group(1)), float(my.group(1))
                        for zx0, zy0, zx1, zy1 in spec.bed_exclude_zones_mm:
                            in_zone = (zx0 <= px <= zx1) and (zy0 <= py <= zy1)
                            assert not in_zone, f"{spec.canonical_name} template move {code!r} enters cutter exclude zone!"


# ---------------------------------------------------------------------------
# 2. Check 6 G-Code G90/G91 X/Y/Z Motion Scanner (D1.2)
# ---------------------------------------------------------------------------


def test_forensic_check6_gcode_g90_g91_xy_and_z_bounds_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    paths = resolve_plugin_paths(data_dir, initialize=True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    cube_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 10.0]), tmp_path / "mini_cube.stl")
    a1m_spec = resolve_printer_model_spec("Bambu Lab A1 Mini")
    base_res = auto_slice_and_audit(cube_stl, printer_model="Bambu Lab A1 Mini", data_dir=data_dir)
    assert base_res.checks_passed is True
    base_3mf = Path(base_res.gcode_3mf_path)

    # 2a) Historical Y=245 park crash on 180x180 A1 Mini must fail Check 6 deterministically
    crash_y245 = _mutate_gcode_in_3mf(
        base_3mf,
        tmp_path / "a1m_y245_crash.gcode.3mf",
        lambda g: g.replace("G1 X10 Y175 F12000", "G1 X10 Y245 F12000"),
    )
    with pytest.raises(SlicerPipelineError) as exc_y245:
        audit_and_seal_gcode_3mf(
            crash_y245,
            printer_spec=a1m_spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert "build_volume_and_outside_flag" in exc_y245.value.message
    assert "245.00mm" in exc_y245.value.message

    # 2b) G91 relative mode cumulative excursion past 180+5mm must also be caught, while ';' comments are ignored
    rel_excursion = _mutate_gcode_in_3mf(
        base_3mf,
        tmp_path / "a1m_g91_overflow.gcode.3mf",
        lambda g: g.replace(
            "G1 X10 Y175 F12000",
            "; G1 X999 Y999 F12000 comment must be ignored\nG1 X100 Y110 F9000\nG91\nG1 Y85 F9000\nG90",
        ),
    )
    with pytest.raises(SlicerPipelineError) as exc_g91:
        audit_and_seal_gcode_3mf(
            rel_excursion,
            printer_spec=a1m_spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert "build_volume_and_outside_flag" in exc_g91.value.message
    assert "195.00mm" in exc_g91.value.message

    # 2c) Spoofed `; max_z_height: 10.00` header with `G1 Z999` travel excursion must fail Check 6
    spoofed_z = _mutate_gcode_in_3mf(
        base_3mf,
        tmp_path / "a1m_z999.gcode.3mf",
        lambda g: g.replace("G1 X10 Y175 F12000", "G1 Z999.0 F3000\nG1 X10 Y175 F12000"),
    )
    with pytest.raises(SlicerPipelineError) as exc_z999:
        audit_and_seal_gcode_3mf(
            spoofed_z,
            printer_spec=a1m_spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert "build_volume_and_outside_flag" in exc_z999.value.message
    assert "999.00mm" in exc_z999.value.message


# ---------------------------------------------------------------------------
# 3. Lazy `slicer_pipeline/__init__.py` & `fleet_registry.py` Bare Import (D2.1/D2.2)
# ---------------------------------------------------------------------------


def test_lazy_slicer_pipeline_and_bare_stdlib_fleet_registry_import(tmp_path: Path) -> None:
    sub_env = dict(os.environ)
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"
    sub_env["PYTHONPATH"] = str(SCRIPTS_DIR)
    sub_env["TMPDIR"] = str(tmp_path)

    # 3a) Normal import of fleet_registry via slicer_pipeline must NOT load trimesh, shapely, scipy, or PIL
    probe_lazy = (
        "import json, sys\n"
        "from bambu_runtime.slicer_pipeline import list_fleet_specs, get_model_thermal_limits\n"
        "from bambu_runtime.slicer_pipeline.fleet_registry import is_printer_enclosed\n"
        "specs = list_fleet_specs()\n"
        "heavy = [m for m in ('trimesh', 'shapely', 'scipy', 'PIL', 'matplotlib') if m in sys.modules]\n"
        "print(json.dumps({'count': len(specs), 'a1m_bed': get_model_thermal_limits('N1').max_bed_temp_c, "
        "'a1m_enc': is_printer_enclosed('A1 Mini'), 'heavy_loaded': heavy}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", probe_lazy],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
        check=True,
    )
    out = json.loads(proc.stdout.strip())
    assert out["count"] == 9
    assert out["a1m_bed"] == 80
    assert out["a1m_enc"] is False
    assert out["heavy_loaded"] == []

    # 3b) Simulate bare Python without `pydantic` by blocking `pydantic` in sys.modules
    probe_no_pydantic = (
        "import json, sys\n"
        "sys.modules['pydantic'] = None\n"
        "from bambu_runtime.slicer_pipeline.fleet_registry import list_fleet_specs, get_model_thermal_limits\n"
        "specs = list_fleet_specs()\n"
        "print(json.dumps({'count': len(specs), 'first': specs[0].to_dict()['model_id'], "
        "'x1e_bed': get_model_thermal_limits('X1E').max_bed_temp_c}))\n"
    )
    proc2 = subprocess.run(
        [sys.executable, "-B", "-c", probe_no_pydantic],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
        check=True,
    )
    out2 = json.loads(proc2.stdout.strip())
    assert out2 == {"count": 9, "first": "N7", "x1e_bed": 120}


# ---------------------------------------------------------------------------
# 4. Open-Frame Enclosure & Model Max Bed Temp Safety (D2.2, D2.3)
# ---------------------------------------------------------------------------


def test_open_frame_enclosure_and_max_bed_temperature_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    paths = resolve_plugin_paths(data_dir, initialize=True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    cube_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 10.0]), tmp_path / "thermal_cube.stl")
    norm_art = ingest_and_verify_model(cube_stl, data_dir=data_dir)

    # Verify thermal table values
    assert get_max_bed_temp_c("Bambu Lab A1 Mini") == 80 and is_printer_enclosed("Bambu Lab A1 Mini") is False
    assert get_max_bed_temp_c("Bambu Lab A1") == 100 and is_printer_enclosed("Bambu Lab A1") is False
    assert get_max_bed_temp_c("Bambu Lab P1P") == 100 and is_printer_enclosed("Bambu Lab P1P") is False
    assert get_max_bed_temp_c("Bambu Lab P1S") == 100 and is_printer_enclosed("Bambu Lab P1S") is True
    assert get_max_bed_temp_c("Bambu Lab P2S") == 110 and is_printer_enclosed("Bambu Lab P2S") is True
    assert get_max_bed_temp_c("Bambu Lab X1C") == 110 and is_printer_enclosed("Bambu Lab X1C") is True
    assert get_max_bed_temp_c("Bambu Lab X1E") == 120 and is_printer_enclosed("Bambu Lab X1E") is True
    assert get_max_bed_temp_c("Bambu Lab H2S") == 120 and is_printer_enclosed("Bambu Lab H2S") is True
    assert get_max_bed_temp_c("Bambu Lab H2D") == 120 and is_printer_enclosed("Bambu Lab H2D") is True

    assert requires_enclosed_chamber("PLA") is False
    assert requires_enclosed_chamber("PETG") is False
    assert requires_enclosed_chamber("TPU") is False
    for eng_mat in ("ASA", "ABS", "PC", "PA", "PAHT-CF", "PA6-CF"):
        assert requires_enclosed_chamber(eng_mat) is True

    # 4a) Open-frame models (A1 Mini, A1, P1P) must reject high_temp_engineering default (ASA) and explicit ABS/PC/PA
    for open_model in ("Bambu Lab A1 Mini", "Bambu Lab A1", "Bambu Lab P1P"):
        with pytest.raises(SlicerPipelineError) as exc_ht:
            auto_slice_and_audit(cube_stl, printer_model=open_model, part_intent="high_temp_engineering", data_dir=data_dir)
        assert exc_ht.value.error_code == "OPEN_FRAME_ENCLOSURE_REQUIRED"

        for mat in ("ASA", "ABS", "PC", "PA"):
            with pytest.raises(SlicerPipelineError) as exc_mat:
                build_intent_slicing_plan(
                    printer_spec=resolve_printer_model_spec(open_model),
                    part_intent="structural",
                    printability=norm_art.printability,
                    user_overrides={"filament_type": mat},
                )
            assert exc_mat.value.error_code == "OPEN_FRAME_ENCLOSURE_REQUIRED"

    # 4b) Open-frame printer with PETG + high_temp_engineering is allowed and NEVER emits "Keep chamber door closed"
    open_petg = auto_slice_and_audit(
        cube_stl,
        printer_model="Bambu Lab A1 Mini",
        part_intent="high_temp_engineering",
        filament_preset="Bambu PETG HF @BBL P2S",
        data_dir=data_dir,
    )
    assert open_petg.checks_passed is True
    assert open_petg.filaments[0].filament_type == "PETG"
    assert open_petg.filaments[0].bed_temp_c <= 80
    assert not any("chamber door" in w.lower() for w in open_petg.warnings)

    # 4c) Enclosed printers (P2S, P1S, X1C, X1E, H2S, H2D) allow high_temp_engineering ASA
    for enc_model in ("Bambu Lab P2S", "Bambu Lab P1S", "Bambu Lab X1C", "Bambu Lab X1E", "Bambu Lab H2S", "Bambu Lab H2D"):
        enc_res = auto_slice_and_audit(
            cube_stl,
            printer_model=enc_model,
            part_intent="high_temp_engineering",
            data_dir=data_dir,
        )
        assert enc_res.checks_passed is True
        assert enc_res.filaments[0].filament_type == "ASA"
        assert any("chamber door" in w.lower() for w in enc_res.warnings)

    # 4d) Explicit bed temperature > 80C on A1 Mini rejected in intent_heuristics (BED_TEMP_EXCEEDS_PRINTER_LIMIT)
    with pytest.raises(SlicerPipelineError) as exc_bed_ov:
        auto_slice_and_audit(
            cube_stl,
            printer_model="Bambu Lab A1 Mini",
            filament_preset="Bambu PETG HF @BBL P2S",
            overrides={"textured_plate_temp": 85},
            data_dir=data_dir,
        )
    assert exc_bed_ov.value.error_code == "BED_TEMP_EXCEEDS_PRINTER_LIMIT"

    # 4e) Forensic Check 8 (`thermal_and_bed_safety_bounds`) deterministically rejects >80C bed G-code on A1 Mini
    a1m_spec = resolve_printer_model_spec("Bambu Lab A1 Mini")
    hot_bed_3mf = _mutate_gcode_in_3mf(
        Path(open_petg.gcode_3mf_path),
        tmp_path / "a1m_bed90.gcode.3mf",
        lambda g: g.replace("M190 S70", "M190 S90").replace("M140 S70", "M140 S90"),
    )
    with pytest.raises(SlicerPipelineError) as exc_chk8:
        audit_and_seal_gcode_3mf(
            hot_bed_3mf,
            printer_spec=a1m_spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert "thermal_and_bed_safety_bounds" in exc_chk8.value.message


# ---------------------------------------------------------------------------
# 5. Configurable `nozzle_diameter_mm` (0.2, 0.4, 0.6, 0.8) End-to-End (D3.3)
# ---------------------------------------------------------------------------


def test_configurable_nozzle_diameter_end_to_end_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    paths = resolve_plugin_paths(data_dir, initialize=True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    box_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 12.0]), tmp_path / "noz_box.stl")

    def _get_layer_count(g3mf: str) -> int:
        with zipfile.ZipFile(g3mf, "r") as zf:
            txt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
        m = re.search(r";\s*total layer number:\s*(\d+)", txt)
        return int(m.group(1)) if m else 0

    layers_by_noz: dict[float, int] = {}
    for noz in (0.2, 0.4, 0.6, 0.8):
        res = auto_slice_and_audit(
            box_stl,
            printer_model="Bambu Lab P2S",
            nozzle_diameter_mm=noz,
            data_dir=data_dir,
        )
        assert res.checks_passed is True
        assert res.receipt.nozzle_diameter_mm == pytest.approx(noz)
        layers_by_noz[noz] = _get_layer_count(res.gcode_3mf_path)
        with zipfile.ZipFile(res.gcode_3mf_path, "r") as zf:
            si = zf.read("Metadata/slice_info.config").decode("utf-8")
            ps = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        assert f'key="nozzle_diameters" value="{noz:g}"' in si
        assert ps["nozzle_diameter"] == [f"{noz:g}"]

    assert layers_by_noz[0.2] > layers_by_noz[0.4] > layers_by_noz[0.6] > layers_by_noz[0.8]

    # Precedence: printer_model suffix ("Bambu Lab A1 Mini 0.2 nozzle")
    res_suf = auto_slice_and_audit(box_stl, printer_model="Bambu Lab A1 Mini 0.2 nozzle", data_dir=data_dir)
    assert res_suf.receipt.nozzle_diameter_mm == pytest.approx(0.2)
    assert res_suf.receipt.printer_model_id == "N1"

    # Precedence: overrides["nozzle_diameter"]
    res_ov = auto_slice_and_audit(box_stl, overrides={"nozzle_diameter": "0.6"}, data_dir=data_dir)
    assert res_ov.receipt.nozzle_diameter_mm == pytest.approx(0.6)

    # Precedence: configured default printer in `${PLUGIN_DATA}/printers.json`
    paths.printer_config_file.write_text(
        json.dumps({"printers": {"default": {"printer_id": "default", "model_id": "N7", "nozzle_diameter_mm": 0.8}}}),
        encoding="utf-8",
    )
    res_cfg = auto_slice_and_audit(box_stl, printer_model="Bambu Lab P2S", data_dir=data_dir)
    assert res_cfg.receipt.nozzle_diameter_mm == pytest.approx(0.8)

    # Invalid / unsupported nozzles rejected cleanly
    for bad_noz, expected_code in ((1.75, "UNSUPPORTED_NOZZLE_DIAMETER"), (0.35, "UNSUPPORTED_NOZZLE_DIAMETER"), (True, "INVALID_NOZZLE_DIAMETER")):
        with pytest.raises(SlicerPipelineError) as exc_noz:
            auto_slice_and_audit(box_stl, nozzle_diameter_mm=bad_noz, data_dir=data_dir)  # type: ignore[arg-type]
        assert exc_noz.value.error_code == expected_code


# ---------------------------------------------------------------------------
# 6. `builtin_planar_slicer` G-Code Fidelity: AMS M620/M621, Brim Clip & Real Supports (D3.2)
# ---------------------------------------------------------------------------


def test_builtin_planar_slicer_ams_toolchanges_brim_clipping_and_geometric_overhang_supports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    # 6a) Multi-object 2-extruder 3MF emits authentic M620 S0A/T0/M621 S0A -> M620 S1A/T1/M621 S1A -> M620 S255
    b1 = trimesh.creation.box(extents=[18.0, 18.0, 6.0])
    b1.apply_translation([40.0, 40.0, 3.0])
    b2 = trimesh.creation.box(extents=[18.0, 18.0, 6.0])
    b2.apply_translation([80.0, 40.0, 3.0])
    dual_3mf = write_3mf_archive(
        [
            LoadedMeshPart(name="left_part", mesh=b1, object_id=1, extruder=1),
            LoadedMeshPart(name="right_part", mesh=b2, object_id=2, extruder=2),
        ],
        tmp_path / "dual_color.3mf",
    )
    res_dual = auto_slice_and_audit(
        dual_3mf,
        printer_model="Bambu Lab A1 Mini",
        part_intent="multi_color_batch",
        filament_colors=["#111111", "#EEEEEE"],
        data_dir=data_dir,
    )
    assert res_dual.checks_passed is True
    assert any("builtin_planar_slicer" in w for w in res_dual.warnings)
    assert "builtin_planar_slicer" not in res_dual.workarounds_applied

    with zipfile.ZipFile(res_dual.gcode_3mf_path, "r") as zf:
        dual_gcode = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    for required_token in ("M620 M", "M620 S0A", "T0", "M621 S0A", "M620 S1A", "T1", "M621 S1A", "M620 S255", "G1 X10 Y175"):
        assert required_token in dual_gcode, f"Missing {required_token!r} in multi-color A1 Mini G-code"

    # 6b) Near-full-bed part with wide 12mm brim stays clipped strictly inside [0, 180] x [0, 180] on A1 Mini
    wide_plate = write_binary_stl(trimesh.creation.box(extents=[172.0, 172.0, 4.0]), tmp_path / "wide_a1m.stl")
    res_brim = auto_slice_and_audit(
        wide_plate,
        printer_model="Bambu Lab A1 Mini",
        overrides={"brim_type": "outer_only", "brim_width": "12"},
        data_dir=data_dir,
    )
    assert res_brim.checks_passed is True
    assert res_brim.brim_used is True

    # 6c) Genuine geometric overhang supports: cantilever L-ledge vs plain vertical cube
    plain_box_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 18.0]), tmp_path / "plain_box.stl")
    res_plain = auto_slice_and_audit(
        plain_box_stl,
        overrides={"enable_support": True},
        data_dir=data_dir,
    )
    with zipfile.ZipFile(res_plain.gcode_3mf_path, "r") as zf:
        plain_gcode = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    assert "; TYPE:Support" not in plain_gcode

    stem = trimesh.creation.box(extents=[12.0, 20.0, 16.0])
    stem.apply_translation([6.0, 10.0, 8.0])
    ledge = trimesh.creation.box(extents=[36.0, 20.0, 5.0])
    ledge.apply_translation([18.0, 10.0, 18.5])
    cantilever_mesh = trimesh.boolean.union([stem, ledge], engine="manifold")
    cantilever_stl = write_binary_stl(cantilever_mesh, tmp_path / "cantilever.stl")

    res_ovh = auto_slice_and_audit(cantilever_stl, data_dir=data_dir)
    assert res_ovh.checks_passed is True
    assert res_ovh.support_used is True
    with zipfile.ZipFile(res_ovh.gcode_3mf_path, "r") as zf:
        ovh_gcode = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    assert "; TYPE:Support" in ovh_gcode

    # Verify support extrusions occur ONLY below the overhang ceiling Z=16.0mm
    cur_z = 0.0
    in_support = False
    support_z_levels: list[float] = []
    for ln in ovh_gcode.splitlines():
        if ln.startswith("; CHANGE_LAYER"):
            in_support = False
        elif ln.startswith("G0 Z"):
            mz = re.search(r"Z([0-9.]+)", ln)
            if mz:
                cur_z = float(mz.group(1))
        elif ln.strip() == "; TYPE:Support":
            in_support = True
        elif in_support and ln.startswith("G1 ") and " E" in ln:
            support_z_levels.append(cur_z)
    assert len(support_z_levels) >= 20
    assert max(support_z_levels) < 16.0


# ---------------------------------------------------------------------------
# 7. Multi-OS `SSL_CERT_FILE` Fallback Probing (D3.1)
# ---------------------------------------------------------------------------


def test_multi_os_ssl_cert_file_fallback_probing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    debian_ca = tmp_path / "debian_ca.crt"
    fedora_ca = tmp_path / "fedora_bundle.crt"
    suse_ca = tmp_path / "suse_bundle.pem"
    macos_ca = tmp_path / "macos_cert.pem"
    cands = (str(debian_ca), str(fedora_ca), str(suse_ca), str(macos_ca))

    assert _resolve_ssl_cert_file(cands) is None
    macos_ca.write_text("MACOS_CA", encoding="utf-8")
    assert _resolve_ssl_cert_file(cands) == str(macos_ca)
    suse_ca.write_text("SUSE_CA", encoding="utf-8")
    assert _resolve_ssl_cert_file(cands) == str(suse_ca)
    fedora_ca.write_text("FEDORA_CA", encoding="utf-8")
    assert _resolve_ssl_cert_file(cands) == str(fedora_ca)
    debian_ca.write_text("DEBIAN_CA", encoding="utf-8")
    assert _resolve_ssl_cert_file(cands) == str(debian_ca)

    # Verify `run_external_slicer_cli` injects SSL_CERT_FILE & PYTHONDONTWRITEBYTECODE=1 when unset
    data_dir = tmp_path / "data"
    cube_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 10.0]), tmp_path / "ssl_cube.stl")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    base = auto_slice_and_audit(cube_stl, data_dir=data_dir)
    base_bytes = Path(base.gcode_3mf_path).read_bytes()

    captured_env = tmp_path / "slicer_env.json"
    shim_bin = _make_executable(
        tmp_path / "fake_bambu_studio",
        f"""
import json, os, sys
from pathlib import Path
Path({str(captured_env)!r}).write_text(json.dumps({{
    "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE", ""),
    "PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE", ""),
    "TMPDIR": os.environ.get("TMPDIR", ""),
}}))
out_3mf = Path(sys.argv[sys.argv.index("--export-3mf") + 1])
out_3mf.parent.mkdir(parents=True, exist_ok=True)
out_3mf.write_bytes({base_bytes!r})
""",
    )
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr("bambu_runtime.slicer_pipeline.cli_slicer._CA_BUNDLE_CANDIDATES", (str(tmp_path / "missing.crt"), str(macos_ca)))
    monkeypatch.setenv("BAMBU_STUDIO_BIN", str(shim_bin))

    res_cli = auto_slice_and_audit(cube_stl, output_dir=tmp_path / "cli_out", data_dir=data_dir)
    assert res_cli.slicer_backend_used == "bambu_studio_cli"
    env_doc = json.loads(captured_env.read_text(encoding="utf-8"))
    assert env_doc["SSL_CERT_FILE"] == str(macos_ca)
    assert env_doc["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env_doc["TMPDIR"] != ""


# ---------------------------------------------------------------------------
# 8. `MPLCONFIGDIR` Outside `PLUGIN_ROOT` & `FREECAD_BIN` Override Precedence (D4.3)
# ---------------------------------------------------------------------------


def test_mplconfigdir_outside_plugin_root_and_freecad_bin_override_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"

    # 8a) Even if MPLCONFIGDIR was pointed inside PLUGIN_ROOT and HOME is unwritable, visual_qa relocates it safely
    monkeypatch.setenv("MPLCONFIGDIR", str(PLUGIN_ROOT / ".forbidden_mplconfig"))
    monkeypatch.setenv("PLUGIN_DATA", str(data_dir))
    resolved_mpl = Path(_ensure_safe_mplconfigdir()).resolve(strict=False)
    assert resolved_mpl != PLUGIN_ROOT and PLUGIN_ROOT not in resolved_mpl.parents
    assert not (PLUGIN_ROOT / ".forbidden_mplconfig").exists()

    thumb_path = tmp_path / "thumb512.png"
    render_plate_thumbnail_512(trimesh.creation.box(extents=[15.0, 15.0, 10.0]), thumb_path)
    assert thumb_path.is_file()

    # 8b) FREECAD_BIN explicit env override MUST win over `freecadcmd` on PATH (no shadowing!)
    path_dir = tmp_path / "path_bin"
    override_dir = tmp_path / "override_bin"
    path_dir.mkdir()
    override_dir.mkdir()

    wrong_box = trimesh.exchange.stl.export_stl(trimesh.creation.box(extents=[10.0, 10.0, 10.0]))
    right_box = trimesh.exchange.stl.export_stl(trimesh.creation.box(extents=[44.0, 22.0, 11.0]))

    _make_executable(
        path_dir / "freecadcmd",
        f"""
import os
from pathlib import Path
Path(os.environ["BAMBU_FC_OUT_STL"]).write_bytes({wrong_box!r})
""",
    )
    fc_override_marker = tmp_path / "fc_override_env.json"
    custom_fc = _make_executable(
        override_dir / "my_custom_freecad",
        f"""
import json, os
from pathlib import Path
Path({str(fc_override_marker)!r}).write_text(json.dumps({{
    "PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE"),
    "TMPDIR": os.environ.get("TMPDIR"),
    "MPLCONFIGDIR": os.environ.get("MPLCONFIGDIR"),
}}))
Path(os.environ["BAMBU_FC_OUT_STL"]).write_bytes({right_box!r})
""",
    )
    monkeypatch.setenv("PATH", f"{path_dir}{os.pathsep}/usr/bin:/bin")
    monkeypatch.delenv("FREECADCMD_BIN", raising=False)
    monkeypatch.delenv("FREECAD_CMD", raising=False)
    monkeypatch.setenv("FREECAD_BIN", str(custom_fc))

    fc_res = generate_parametric_cad(engine="freecad", code="# test override", part_name="fc_override", data_dir=data_dir)
    assert fc_res["bbox_mm"] == pytest.approx([44.0, 22.0, 11.0], abs=0.1)
    fc_env = json.loads(fc_override_marker.read_text(encoding="utf-8"))
    assert fc_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert str(data_dir / "work") in fc_env["TMPDIR"]
    assert str(data_dir / "work") in fc_env["MPLCONFIGDIR"]

    # 8c) BAMBU_BLENDER_BIN symmetry test
    custom_blender = _make_executable(
        override_dir / "my_custom_blender",
        f"""
import os
from pathlib import Path
Path(os.environ["BAMBU_BLENDER_OUT_STL"]).write_bytes({right_box!r})
""",
    )
    monkeypatch.delenv("BLENDER_BIN", raising=False)
    monkeypatch.delenv("BLENDER_PATH", raising=False)
    monkeypatch.setenv("BAMBU_BLENDER_BIN", str(custom_blender))
    bl_res = run_blender_headless_build("pass", "bl_sym", data_dir=data_dir)
    assert bl_res["bbox_mm"] == pytest.approx([44.0, 22.0, 11.0], abs=0.1)


# ---------------------------------------------------------------------------
# 9. UTF-8 / UTF-16 / UTF-32 XML DOCTYPE/ENTITY & ZipSlip Hardening (D4.1, D4.2)
# ---------------------------------------------------------------------------


def test_utf8_utf16_utf32_xml_entity_and_zipslip_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    paths = resolve_plugin_paths(data_dir, initialize=True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    # 9a) Direct helper checks across UTF-8, UTF-16LE, UTF-16BE, and UTF-32LE
    xml_attack = '<?xml version="1.0"?>\n<!DOCTYPE foo [<!ENTITY xxe "boom">]>\n<model/>'
    for enc in ("utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32"):
        with pytest.raises(CadPipelineError) as exc_enc:
            assert_xml_no_doctype_or_entity(xml_attack.encode(enc), source_name=f"test_{enc}")
        assert exc_enc.value.error_code == "UNSAFE_XML_ENTITY"

    # 9b) UTF-16 3D/3dmodel.model inside .3mf rejected by ingest_and_verify_model
    utf16_3mf = tmp_path / "utf16_xxe.3mf"
    with zipfile.ZipFile(utf16_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", xml_attack.encode("utf-16"))
    with pytest.raises(CadPipelineError) as exc_u16:
        ingest_and_verify_model(utf16_3mf, data_dir=data_dir)
    assert exc_u16.value.error_code == "UNSAFE_XML_ENTITY"

    # 9c) Disguised XML with <!DOCTYPE / <!ENTITY passed as .stl, .obj, .step, or .dae rejected by normalizer
    for ext in (".stl", ".obj", ".step", ".dae"):
        disguised = tmp_path / f"disguised_xxe{ext}"
        disguised.write_bytes(xml_attack.encode("utf-16"))
        with pytest.raises(CadPipelineError) as exc_disg:
            ingest_and_verify_model(disguised, data_dir=data_dir)
        assert exc_disg.value.error_code == "UNSAFE_XML_ENTITY"

    # 9d) ZipSlip path classifier & archive rejection/stripping across '..', leading '/', '\', and 'C:'
    for unsafe_p in ("../evil.txt", "Metadata/../../evil.txt", "/etc/passwd", "\\windows\\win.ini", "Metadata\\bad.xml", "C:evil.txt", "bad\x00.txt", ""):
        assert is_unsafe_zip_member_path(unsafe_p) is True
    for safe_p in ("3D/3dmodel.model", "Metadata/plate_1.gcode", "[Content_Types].xml", "_rels/.rels", "Metadata/part..v2.json"):
        assert is_unsafe_zip_member_path(safe_p) is False

    # Verify audit_and_seal_gcode_3mf strips all ZipSlip variants and rejects UTF-16 XXE in [Content_Types].xml
    cube_stl = write_binary_stl(trimesh.creation.box(extents=[16.0, 16.0, 10.0]), tmp_path / "sec_cube.stl")
    sliced = auto_slice_and_audit(cube_stl, data_dir=data_dir)
    p2s_spec = resolve_printer_model_spec("Bambu Lab P2S")

    multi_slip = tmp_path / "multi_slip.gcode.3mf"
    multi_slip.write_bytes(Path(sliced.gcode_3mf_path).read_bytes())
    with zipfile.ZipFile(multi_slip, "a") as zf:
        zf.writestr("../up_one.txt", "bad1")
        zf.writestr("/abs_root.txt", "bad2")
        zf.writestr("C:drive_escape.txt", "bad3")
        zf.writestr("Metadata\\backslash.txt", "bad4")

    sealed_receipt = audit_and_seal_gcode_3mf(
        multi_slip,
        printer_spec=p2s_spec,
        part_intent="standard",
        slicer_backend_used="builtin_planar_slicer",
        bed_type="Textured PEI Plate",
        nozzle_diameter_mm=0.4,
        receipts_dir=paths.receipts_dir,
        preview_output_dir=paths.work_dir,
    )
    assert sealed_receipt.checks_passed is True
    assert "unsafe_zip_entries_stripped" in sealed_receipt.workarounds_applied
    with zipfile.ZipFile(multi_slip, "r") as zf_check:
        assert all(not is_unsafe_zip_member_path(n) for n in zf_check.namelist())
    assert hashlib.sha256(multi_slip.read_bytes()).hexdigest().lower() == sealed_receipt.slice_sha256

    ct_xxe_3mf = tmp_path / "ct_xxe.gcode.3mf"
    with zipfile.ZipFile(multi_slip, "r") as zin:
        ct_entries = {n: zin.read(n) for n in zin.namelist()}
    ct_entries["[Content_Types].xml"] = xml_attack.encode("utf-16")
    with zipfile.ZipFile(ct_xxe_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in ct_entries.items():
            zout.writestr(k, v)
    with pytest.raises(SlicerPipelineError) as exc_ct:
        audit_and_seal_gcode_3mf(
            ct_xxe_3mf,
            printer_spec=p2s_spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert exc_ct.value.error_code == "UNSAFE_XML_ENTITY"
