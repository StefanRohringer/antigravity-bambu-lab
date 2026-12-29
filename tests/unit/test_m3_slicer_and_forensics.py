"""Unit tests for Milestone M3 (3-layer recursive BBL profile flattener, 8-intent slicer, and 10-point 3MF forensics)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
import trimesh

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "bambu-lab" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bambu_runtime.cad_pipeline import LoadedMeshPart, write_3mf_archive, write_binary_stl
from bambu_runtime.models import FORENSIC_3MF_CHECK_IDS
from bambu_runtime.slicer_pipeline import (
    BblProfileIndex,
    SlicerPipelineError,
    auto_slice_and_audit,
    get_bundled_bbl_profiles_dir,
    list_fleet_specs,
)


def _make_executable(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_recursive_3_layer_profile_flattener_and_fleet_registry() -> None:
    specs = list_fleet_specs()
    assert len(specs) == 9
    assert specs[0].model_id == "N7"
    assert specs[0].canonical_name == "Bambu Lab P2S"

    idx = BblProfileIndex(get_bundled_bbl_profiles_dir())
    flat_m = idx.flatten("machine", "Bambu Lab P2S 0.4 nozzle")
    assert "inherits" not in flat_m and "include" not in flat_m
    assert flat_m["printable_area"] == ["0x0", "256x0", "256x256", "0x256"]
    assert flat_m["printable_height"] == "256"
    assert "Bambu Lab P2S (N7)" in flat_m["machine_start_gcode"]
    assert "change_filament_gcode" in flat_m

    flat_p = idx.flatten("process", "0.20mm Standard @BBL P2S")
    assert "inherits" not in flat_p
    assert flat_p["compatible_printers"] == []  # Bug #9699 guard
    assert flat_p["layer_height"] == "0.2"

    flat_f = idx.flatten("filament", "Bambu PLA Basic @BBL P2S")
    assert "inherits" not in flat_f and "include" not in flat_f
    assert float(flat_f["filament_density"][0]) == pytest.approx(1.26)
    assert flat_f["filament_id"] == "GFA00"
    assert len(flat_f["filament_extruder_variant"]) == 3


def test_builtin_planar_slicer_8_archetypes_and_fleet_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    # Ensure external slicer binaries are absent so builtin_planar_slicer runs
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    box_stl = write_binary_stl(trimesh.creation.box(extents=[25.0, 25.0, 16.0]), tmp_path / "block.stl")

    res_draft = auto_slice_and_audit(box_stl, part_intent="draft", data_dir=data_dir)
    res_std = auto_slice_and_audit(box_stl, part_intent="standard", data_dir=data_dir)
    res_struct = auto_slice_and_audit(box_stl, part_intent="structural", data_dir=data_dir)
    res_fine = auto_slice_and_audit(box_stl, part_intent="fine_detail", data_dir=data_dir)

    assert res_std.slicer_backend_used == "builtin_planar_slicer"
    assert res_std.checks_passed is True
    assert [c["check_id"] for c in res_std.check_results] == list(FORENSIC_3MF_CHECK_IDS)
    assert Path(res_std.receipt_path).is_file()
    assert Path(res_std.preview_png_path).is_file()

    def _layer_count(gcode_3mf_file: str) -> int:
        with zipfile.ZipFile(gcode_3mf_file, "r") as zf:
            g_txt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
        m = re.search(r";\s*total layer number:\s*(\d+)", g_txt)
        return int(m.group(1)) if m else 0

    assert _layer_count(res_fine.gcode_3mf_path) > _layer_count(res_std.gcode_3mf_path) > _layer_count(res_draft.gcode_3mf_path)
    assert res_struct.estimated_weight_g > res_std.estimated_weight_g > res_draft.estimated_weight_g

    # TPU warning, High-Temp ASA 8mm brim, Watertight 4 walls + 6 bottom shells, Multi-color 2 slots
    res_tpu = auto_slice_and_audit(box_stl, part_intent="flexible_tpu", data_dir=data_dir)
    assert any("TPU" in w for w in res_tpu.warnings)

    res_asa = auto_slice_and_audit(box_stl, part_intent="high_temp_engineering", data_dir=data_dir)
    assert res_asa.brim_used is True
    assert res_asa.filaments[0].bed_temp_c >= 85

    res_wt = auto_slice_and_audit(box_stl, part_intent="watertight_container", data_dir=data_dir)
    with zipfile.ZipFile(res_wt.gcode_3mf_path, "r") as zf:
        ps = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    assert int(ps["wall_loops"]) >= 4
    assert int(ps["bottom_shell_layers"]) >= 6

    p1 = trimesh.creation.box(extents=[20.0, 20.0, 4.0])
    p2 = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    p2.apply_translation([0.0, 0.0, 3.0])
    mc_3mf = write_3mf_archive(
        [
            LoadedMeshPart(name="base", mesh=p1, object_id=1, extruder=1),
            LoadedMeshPart(name="logo", mesh=p2, object_id=2, extruder=2),
        ],
        tmp_path / "nameplate.3mf",
    )
    res_mc = auto_slice_and_audit(
        mc_3mf,
        part_intent="multi_color_batch",
        filament_colors=["#111111", "#EEEEEE"],
        data_dir=data_dir,
    )
    assert len(res_mc.filaments) == 2
    assert res_mc.filaments[0].color_hex == "#111111"
    assert res_mc.filaments[1].color_hex == "#EEEEEE"

    # Fleet slicing across A1 Mini, P1S, X1C, H2D
    for model_name, expected_id in [
        ("Bambu Lab A1 Mini", "N1"),
        ("Bambu Lab P1S", "C12"),
        ("Bambu Lab X1C", "BL-P001"),
        ("Bambu Lab H2D", "O1D"),
    ]:
        r_fl = auto_slice_and_audit(box_stl, printer_model=model_name, data_dir=data_dir)
        assert r_fl.printer_model_id == expected_id


def test_bambu_studio_02_08_cli_workarounds_and_forensic_rejections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    cube_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 20.0, 15.0]), tmp_path / "cube.stl")

    # First produce a baseline valid .gcode.3mf to mutate inside our CLI shim
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    baseline = auto_slice_and_audit(cube_stl, data_dir=data_dir)
    base_bytes = Path(baseline.gcode_3mf_path).read_bytes()

    bin_dir = tmp_path / "cli_bin"
    bin_dir.mkdir()
    mode_file = tmp_path / "shim_mode.txt"
    captured_args_file = tmp_path / "captured_cli.json"

    _make_executable(
        bin_dir / "bambu-studio",
        f"""
import hashlib, io, json, sys, zipfile
from pathlib import Path

mode = Path({str(mode_file)!r}).read_text().strip()
argv = sys.argv[1:]
settings_arg = argv[argv.index("--load-settings") + 1].split(";")
fils_arg = argv[argv.index("--load-filaments") + 1].split(";")
out_3mf = Path(argv[argv.index("--export-3mf") + 1])

Path({str(captured_args_file)!r}).write_text(json.dumps({{
    "machine": json.loads(Path(settings_arg[0]).read_text()),
    "process": json.loads(Path(settings_arg[1]).read_text()),
    "filaments": [json.loads(Path(p).read_text()) for p in fils_arg],
}}))

with zipfile.ZipFile(io.BytesIO({base_bytes!r}), "r") as zin:
    entries = {{n: zin.read(n) for n in zin.namelist()}}

if mode == "quirks_02_08":
    # Inject Bambu Studio 02.08 double-quoted XML, empty weight="", and missing plate_1.png
    ms = entries["Metadata/model_settings.config"].decode("utf-8")
    ms = ms.replace('value="Plate 1"', 'value=""Bambu Lab P2S 0.4 nozzle""')
    entries["Metadata/model_settings.config"] = ms.encode("utf-8")
    entries["Metadata/slice_info.config"] = (
        '<?xml version="1.0" encoding="UTF-8"?><config><plate>'
        '<metadata key="index" value="1"/>'
        '<metadata key="printer_model_id" value="N7"/>'
        '<metadata key="nozzle_diameters" value="0.4"/>'
        '<metadata key="prediction" value="1800"/>'
        '<metadata key="weight" value=""/>'
        '<metadata key="outside" value="false"/>'
        '<filament id="1" tray_info_idx="GFA00" type="PLA" color="#00AE42" used_m="10.0" used_g="0"/>'
        '</plate></config>'
    ).encode("utf-8")
    entries.pop("Metadata/plate_1.png", None)
    Path("result.json").write_text(json.dumps({{"return_code": 0, "error_string": ""}}))
elif mode == "result_json_fail":
    Path("result.json").write_text(json.dumps({{"return_code": -1, "error_string": "plate is empty"}}))
elif mode == "bad_md5":
    entries["Metadata/plate_1.gcode.md5"] = b"00000000000000000000000000000000\\n"
elif mode == "outside_true":
    si = entries["Metadata/slice_info.config"].decode("utf-8").replace('key="outside" value="false"', 'key="outside" value="true"')
    entries["Metadata/slice_info.config"] = si.encode("utf-8")
elif mode == "wrong_model":
    si = entries["Metadata/slice_info.config"].decode("utf-8").replace('value="N7"', 'value="C11"')
    entries["Metadata/slice_info.config"] = si.encode("utf-8")
elif mode == "unsafe_temp":
    gc = entries["Metadata/plate_1.gcode"].decode("utf-8").replace("M109 S220", "M109 S345")
    gc_b = gc.encode("utf-8")
    entries["Metadata/plate_1.gcode"] = gc_b
    entries["Metadata/plate_1.gcode.md5"] = (hashlib.md5(gc_b).hexdigest().upper() + "\\n").encode("ascii")
elif mode == "bad_flow":
    si = entries["Metadata/slice_info.config"].decode("utf-8")
    import re as _re
    si = _re.sub(r'key="weight" value="[^"]*"', 'key="weight" value="350.0"', si)
    si = _re.sub(r'key="prediction" value="[^"]*"', 'key="prediction" value="60"', si)
    entries["Metadata/slice_info.config"] = si.encode("utf-8")

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
    for k, v in entries.items():
        zout.writestr(k, v)
out_3mf.parent.mkdir(parents=True, exist_ok=True)
out_3mf.write_bytes(buf.getvalue())
""",
    )

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin:/bin")

    # 1. Verify all 3 Bambu Studio 02.08 workarounds + boolean/numeric stringification
    mode_file.write_text("quirks_02_08")
    res_q = auto_slice_and_audit(
        cube_stl,
        overrides={"enable_prime_tower": True, "wall_loops": 5},
        data_dir=data_dir,
    )
    assert res_q.slicer_backend_used == "bambu_studio_cli"
    assert set(res_q.workarounds_applied) == {
        "xml_double_quote_sanitized",
        "weight_computed_from_used_m",
        "plate_png_injected",
    }
    # 10.0 m * 2.405281875 cm^3/m * 1.26 g/cm^3 = 30.30655 g
    assert res_q.estimated_weight_g == pytest.approx(30.307, abs=0.05)
    assert hashlib.sha256(Path(res_q.gcode_3mf_path).read_bytes()).hexdigest().lower() == res_q.slice_sha256

    cap = json.loads(captured_args_file.read_text())
    assert cap["process"]["enable_prime_tower"] == "1"
    assert cap["process"]["wall_loops"] == "5"
    with zipfile.ZipFile(res_q.gcode_3mf_path, "r") as zf:
        ET.fromstring(zf.read("Metadata/model_settings.config"))
        assert "Metadata/plate_1.png" in zf.namelist()

    # 2. Verify hard rejections
    for fail_mode in ("result_json_fail", "bad_md5", "outside_true", "wrong_model", "unsafe_temp", "bad_flow"):
        mode_file.write_text(fail_mode)
        with pytest.raises(SlicerPipelineError):
            auto_slice_and_audit(cube_stl, output_dir=tmp_path / f"fail_{fail_mode}", data_dir=data_dir)

    with pytest.raises(SlicerPipelineError) as exc_bed:
        auto_slice_and_audit(cube_stl, overrides={"curr_bed_type": "Cool Plate"}, data_dir=data_dir)
    assert exc_bed.value.error_code == "UNSUPPORTED_BED_TYPE"


def test_runtime_local_bambu_studio_profile_discovery_supplements_without_overwriting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bambu_runtime.slicer_pipeline import discover_local_bambu_studio_profile_dirs

    fake_home = tmp_path / "fake_home"
    local_bbl = fake_home / ".config" / "BambuStudio" / "system" / "BBL"
    (local_bbl / "filament").mkdir(parents=True)
    # 1) New local Bambu Studio preset not in bundled clean-room defaults
    (local_bbl / "filament" / "Bambu PC FR @BBL P2S.json").write_text(
        json.dumps(
            {
                "type": "filament",
                "name": "Bambu PC FR @BBL P2S",
                "instantiation": "true",
                "filament_type": ["PC"],
                "filament_density": ["1.20"],
                "nozzle_temperature": ["270"],
            }
        ),
        encoding="utf-8",
    )
    # 2) Colliding preset name must NOT overwrite our bundled clean-room preset (`overwrite=False`)
    (local_bbl / "filament" / "Bambu PLA Basic @BBL P2S.json").write_text(
        json.dumps(
            {
                "type": "filament",
                "name": "Bambu PLA Basic @BBL P2S",
                "instantiation": "true",
                "filament_density": ["9.99"],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("BAMBU_PROFILES_ROOT", raising=False)

    discovered = discover_local_bambu_studio_profile_dirs()
    assert local_bbl.resolve() in discovered

    idx = BblProfileIndex(get_bundled_bbl_profiles_dir())
    flat_pc = idx.flatten("filament", "Bambu PC FR @BBL P2S")
    assert flat_pc["filament_type"] == ["PC"]
    assert flat_pc["nozzle_temperature"] == ["270"]

    flat_pla = idx.flatten("filament", "Bambu PLA Basic @BBL P2S")
    assert float(flat_pla["filament_density"][0]) == pytest.approx(1.26)

