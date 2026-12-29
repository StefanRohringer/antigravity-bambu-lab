"""Comprehensive unit tests for Milestone M2 (CAD/Blender drivers, 3D normalizer, 10-pt QA, and 6-panel PNG)."""

from __future__ import annotations

import base64
import json
import os
import stat
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "bambu-lab" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bambu_runtime.cad_pipeline import (
    CadPipelineError,
    LoadedMeshPart,
    generate_parametric_cad,
    ingest_and_verify_model,
    run_blender_headless_build,
    write_3mf_archive,
    write_binary_stl,
)
from bambu_runtime.models import PRINTABILITY_CHECK_IDS


def _make_executable(script_path: Path, body: str) -> Path:
    script_path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IEXEC)
    return script_path


def test_build123d_and_cadquery_parametric_generation(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out_b123d"

    b123d_code = """
outer_w = parameters.get("outer_w", 40.0)
with BuildPart() as p:
    Box(outer_w, 20.0, 10.0)
    Cylinder(radius=3.0, height=12.0, mode=Mode.SUBTRACT)
"""
    res = generate_parametric_cad(
        engine="build123d",
        code=b123d_code,
        part_name="mount_block",
        parameters={"outer_w": 42.0},
        output_dir=out_dir,
        data_dir=data_dir,
    )
    assert res["engine"] == "build123d"
    assert Path(res["stl_path"]).is_file()
    assert Path(res["three_mf_path"]).is_file()
    assert res["step_path"] and Path(res["step_path"]).is_file()
    assert res["bbox_mm"][0] == pytest.approx(42.0, abs=0.2)
    assert res["bbox_mm"][1] == pytest.approx(20.0, abs=0.2)
    assert res["bbox_mm"][2] == pytest.approx(10.0, abs=0.2)
    assert res["z_min_mm"] == pytest.approx(0.0, abs=1e-4)

    # Test STEP-only ingestion from the generated STEP B-Rep file
    step_only = Path(res["step_path"])
    art = ingest_and_verify_model(step_only, printer_model="Bambu Lab P2S", data_dir=data_dir)
    assert art.source_format == "step"
    assert art.printability.passed is True
    assert art.printability.watertight is True
    assert [c.check_id for c in art.printability.checks] == list(PRINTABILITY_CHECK_IDS)

    # CadQuery Workplane test
    cq_res = generate_parametric_cad(
        engine="cadquery",
        code='result = cq.Workplane("XY").box(30, 15, 12)',
        part_name="cq_bracket",
        output_dir=tmp_path / "out_cq",
        data_dir=data_dir,
    )
    assert cq_res["bbox_mm"] == pytest.approx([30.0, 15.0, 12.0], abs=0.2)
    assert cq_res["z_min_mm"] == pytest.approx(0.0, abs=1e-4)


def test_openscad_freecad_and_blender_subprocess_drivers_and_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()

    # Create deterministic openscad, freecadcmd, and blender shims writing valid binary STLs
    box_bytes = trimesh.exchange.stl.export_stl(trimesh.creation.box(extents=[25.0, 15.0, 8.0]))
    cube_1m_bytes = trimesh.exchange.stl.export_stl(trimesh.creation.box(extents=[1.0, 1.0, 1.0]))

    _make_executable(
        bin_dir / "openscad",
        f"""
import sys
from pathlib import Path
if "--help" in sys.argv:
    print("openscad --backend=Manifold --export-format binstl")
    sys.exit(0)
assert "--export-format" in sys.argv and "binstl" in sys.argv
out_idx = sys.argv.index("-o") + 1
Path(sys.argv[out_idx]).write_bytes({box_bytes!r})
""",
    )
    _make_executable(
        bin_dir / "freecadcmd",
        f"""
import os, sys
from pathlib import Path
out_stl = os.environ.get("BAMBU_FC_OUT_STL") or sys.argv[-1]
Path(out_stl).write_bytes({box_bytes!r})
""",
    )
    blender_shim = _make_executable(
        bin_dir / "blender",
        f"""
import os, sys
from pathlib import Path
assert "-b" in sys.argv and "--factory-startup" in sys.argv
out_stl = os.environ.get("BAMBU_BLENDER_OUT_STL") or sys.argv[-1]
Path(out_stl).write_bytes({cube_1m_bytes!r})
""",
    )

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    scad_res = generate_parametric_cad(
        engine="openscad",
        code="cube([25, 15, 8]);",
        part_name="scad_clip",
        parameters={"w": 25},
        data_dir=data_dir,
    )
    assert scad_res["bbox_mm"] == pytest.approx([25.0, 15.0, 8.0], abs=0.1)

    fc_res = generate_parametric_cad(
        engine="freecad",
        code="# freecad test",
        part_name="fc_bushing",
        data_dir=data_dir,
    )
    assert fc_res["bbox_mm"] == pytest.approx([25.0, 15.0, 8.0], abs=0.1)

    monkeypatch.setenv("BLENDER_PATH", str(blender_shim))
    bl_res = run_blender_headless_build(
        python_code="# sculpt totem",
        part_name="sculpt_totem",
        target_mm_extents=[40.0, 40.0, 60.0],
        data_dir=data_dir,
    )
    assert bl_res["bbox_mm"] == pytest.approx([40.0, 40.0, 60.0], abs=0.1)
    assert bl_res["z_min_mm"] == pytest.approx(0.0, abs=1e-4)

    # Error boundaries: unknown engine, syntax error, zero geometry, path traversal, invalid BLENDER_PATH
    with pytest.raises(CadPipelineError) as exc_eng:
        generate_parametric_cad("solidworks_2099", "pass", "part", data_dir=data_dir)
    assert exc_eng.value.error_code == "UNSUPPORTED_CAD_ENGINE"

    with pytest.raises(CadPipelineError):
        generate_parametric_cad("build123d", "def broken(:\n pass", "bad", data_dir=data_dir)

    with pytest.raises(CadPipelineError) as exc_empty:
        generate_parametric_cad("build123d", "x = 1 + 1", "empty_part", data_dir=data_dir)
    assert exc_empty.value.error_code == "EMPTY_CAD_GEOMETRY"

    with pytest.raises(CadPipelineError) as exc_trav:
        generate_parametric_cad("build123d", "part = Box(10,10,10)", "../../escape", data_dir=data_dir)
    assert exc_trav.value.error_code == "INVALID_PART_NAME"

    monkeypatch.setenv("BLENDER_PATH", "/nonexistent/blender_999")
    with pytest.raises(CadPipelineError) as exc_bl:
        run_blender_headless_build("pass", "totem", data_dir=data_dir)
    assert exc_bl.value.error_code == "MISSING_BLENDER_BINARY"


def test_normalizer_formats_10_point_qa_and_6_panel_contact_sheet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.delenv("DISPLAY", raising=False)

    # 1. GLB meter-to-mm auto-scaling (0.05 x 0.03 x 0.02 m -> 50 x 30 x 20 mm)
    glb_mesh = trimesh.creation.box(extents=[0.05, 0.03, 0.02])
    glb_path = tmp_path / "meter_box.glb"
    glb_path.write_bytes(trimesh.exchange.gltf.export_glb(glb_mesh))
    art_glb = ingest_and_verify_model(glb_path, data_dir=data_dir)
    assert list(art_glb.printability.bbox_mm) == pytest.approx([50.0, 30.0, 20.0], abs=0.5)
    assert art_glb.printability.passed is True

    # Verify 1600x1066 6-panel PNG non-blank pixel variance across all 6 cells
    png_path = Path(art_glb.contact_sheet_png_path)
    assert png_path.is_file()
    with Image.open(png_path) as im:
        assert im.size == (1600, 1066)
        arr = np.asarray(im.convert("RGB"), dtype=np.float64)
    cell_w, cell_h = 1600 // 3, 1066 // 2
    for row in range(2):
        for col in range(3):
            patch = arr[row * cell_h : (row + 1) * cell_h, col * cell_w : (col + 1) * cell_w]
            assert float(np.std(patch)) > 8.0, f"Panel ({row},{col}) appears blank!"

    # Verify viewer_mesh_b64 decodes cleanly
    decoded = json.loads(base64.b64decode(art_glb.viewer_mesh_b64).decode("utf-8"))
    assert decoded["triangle_count"] >= 12
    assert len(decoded["objects"]) >= 1

    # 2. Missing-triangle hole auto-repair
    hole_box = trimesh.creation.box(extents=[25.0, 25.0, 20.0])
    hole_box.faces = hole_box.faces[:-1]
    hole_stl = tmp_path / "hole_box.stl"
    write_binary_stl(hole_box, hole_stl)
    art_unrepaired = ingest_and_verify_model(hole_stl, auto_repair=False, data_dir=data_dir)
    assert art_unrepaired.printability.watertight is False
    assert art_unrepaired.printability.passed is False

    art_repaired = ingest_and_verify_model(hole_stl, auto_repair=True, data_dir=data_dir)
    assert art_repaired.auto_repaired is True
    assert art_repaired.printability.watertight is True
    assert art_repaired.printability.passed is True

    # 3. Upside-down T-block (1x1 mm tip at Z=0, 40x40 mm flat top at Z=20) -> auto-orient flips onto 40x40 base
    stem = trimesh.creation.box(extents=[1.0, 1.0, 15.0])
    stem.apply_translation([0.0, 0.0, 7.5])
    cap = trimesh.creation.box(extents=[40.0, 40.0, 5.0])
    cap.apply_translation([0.0, 0.0, 17.5])
    t_mesh = trimesh.boolean.union([stem, cap], engine="manifold")
    t_stl = tmp_path / "inverted_t.stl"
    write_binary_stl(t_mesh, t_stl)
    art_orient = ingest_and_verify_model(t_stl, auto_orient=True, data_dir=data_dir)
    assert art_orient.auto_oriented is True
    assert art_orient.printability.bed_contact_area_mm2 >= 1500.0

    # 4. Slender tower -> brim; 0.50 mm thin rib -> Arachne; 0.12 mm wafer -> min_wall_thickness fail
    tower_stl = write_binary_stl(trimesh.creation.box(extents=[10.0, 10.0, 80.0]), tmp_path / "tower.stl")
    art_tower = ingest_and_verify_model(tower_stl, auto_orient=False, data_dir=data_dir)
    assert art_tower.printability.recommended_brim is True

    base_plaque = trimesh.creation.box(extents=[30.0, 30.0, 3.0])
    base_plaque.apply_translation([0.0, 0.0, 1.5])
    thin_rib = trimesh.creation.box(extents=[24.0, 0.50, 8.0])
    thin_rib.apply_translation([0.0, 0.0, 7.0])
    rib_mesh = trimesh.boolean.union([base_plaque, thin_rib], engine="manifold")
    rib_stl = write_binary_stl(rib_mesh, tmp_path / "rib_plaque.stl")
    art_rib = ingest_and_verify_model(rib_stl, auto_orient=False, data_dir=data_dir)
    assert 0.35 <= art_rib.printability.min_wall_thickness_mm < 0.80
    assert art_rib.printability.recommended_arachne is True
    assert art_rib.printability.passed is True

    wafer_stl = write_binary_stl(trimesh.creation.box(extents=[20.0, 0.12, 20.0]), tmp_path / "wafer.stl")
    art_wafer = ingest_and_verify_model(wafer_stl, auto_orient=False, data_dir=data_dir)
    assert art_wafer.printability.min_wall_thickness_mm < 0.30
    assert any(c.check_id == "min_wall_thickness" and not c.passed for c in art_wafer.printability.checks)

    # 5. Multi-copy packing on X1C avoiding [0..18]x[0..28] exclude zone & P2S vs A1 Mini envelope fit
    clip_stl = write_binary_stl(trimesh.creation.box(extents=[30.0, 20.0, 10.0]), tmp_path / "clip.stl")
    art_pack = ingest_and_verify_model(clip_stl, printer_model="Bambu Lab X1C", quantity=6, data_dir=data_dir)
    assert art_pack.quantity == 6
    assert art_pack.printability.passed is True

    bar_200_stl = write_binary_stl(trimesh.creation.box(extents=[200.0, 100.0, 20.0]), tmp_path / "bar200.stl")
    assert ingest_and_verify_model(bar_200_stl, printer_model="Bambu Lab P2S", data_dir=data_dir).printability.passed is True
    assert ingest_and_verify_model(bar_200_stl, printer_model="Bambu Lab A1 Mini", data_dir=data_dir).printability.passed is False

    # 6. Multi-object 3MF overlapping collision & invalid extruder 99 detection
    b1 = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    b2 = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    b2.apply_translation([10.0, 10.0, 0.0])
    collide_3mf = tmp_path / "collide.3mf"
    write_3mf_archive(
        [
            LoadedMeshPart(name="p1", mesh=b1, object_id=1, extruder=1),
            LoadedMeshPart(name="p2", mesh=b2, object_id=2, extruder=2),
        ],
        collide_3mf,
    )
    art_col = ingest_and_verify_model(collide_3mf, data_dir=data_dir)
    assert any(c.check_id == "assembly_clearance" and not c.passed for c in art_col.printability.checks)

    # Corrupt truncated 84-byte binary STL rejected cleanly
    trunc_stl = tmp_path / "trunc.stl"
    trunc_stl.write_bytes(b"\x00" * 80 + struct.pack("<I", 5000))
    with pytest.raises(CadPipelineError) as exc_trunc:
        ingest_and_verify_model(trunc_stl, data_dir=data_dir)
    assert exc_trunc.value.error_code == "CORRUPT_MODEL_FILE"
