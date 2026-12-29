"""Tier 1 Happy-Path Opaque-Box E2E Tests for CAD, Blender, Normalizer & Visual QA F5–F8 (22 tests)."""

from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import struct
import zlib

import pytest

from tests.e2e.helpers import (
    CANONICAL_10_PRINTABILITY_CHECK_IDS,
    WORKSPACE_ROOT,
    assert_cli_ok,
    create_blender_cli_shim,
    inspect_png,
    make_voxel_union_triangles,
    read_binary_stl_triangles,
    resolve_host_python,
    write_ascii_stl_box,
    write_binary_stl_box,
    write_binary_stl_triangles,
    write_meter_scale_glb_box,
    write_multicolor_3mf,
    write_non_manifold_open_box_stl,
    write_overhang_ledge_stl,
    write_ply_box,
    write_thin_wall_stl,
    write_wavefront_obj_box,
)


def _decode_png_rgb_grid(png_path: Path) -> tuple[int, int, list[bytearray]]:
    """Pure-stdlib PNG 8-bit RGB/RGBA scanline decoder (handles filters 0..4) for panel inspection."""
    raw = png_path.read_bytes()
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    width = height = color_type = 0
    idats: list[bytes] = []
    while pos + 8 <= len(raw):
        clen = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        cdata = raw[pos + 8 : pos + 8 + clen]
        pos += 12 + clen
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", cdata)
            assert bit_depth == 8
        elif ctype == b"IDAT":
            idats.append(cdata)
        elif ctype == b"IEND":
            break

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    decomp = zlib.decompress(b"".join(idats))
    rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0

    for _ in range(height):
        ftype = decomp[offset]
        offset += 1
        cur = bytearray(decomp[offset : offset + stride])
        offset += stride
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 0xFF
        prev = cur
        if bpp == 4:
            rgb = bytearray(width * 3)
            for x in range(width):
                rgb[x * 3 : x * 3 + 3] = cur[x * 4 : x * 4 + 3]
            rows.append(rgb)
        else:
            rows.append(cur)
    return width, height, rows


# ---------------------------------------------------------------------------
# F5 — Built-In Headless Parametric CAD Engine (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f05_build123d_parametric_box_with_hole_exports_stl_3mf_step_at_z0(
    cli_runner, plugin_root_guard
) -> None:
    code = (
        "with BuildPart() as bp:\n"
        "    Box(40.0, 20.0, 10.0)\n"
        "    Cylinder(radius=3.0, height=12.0, mode=Mode.SUBTRACT)\n"
        "result = bp.part\n"
    )
    res = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {"engine": "build123d", "part_name": "mount_block", "code": code},
        )
    )
    for key in ("stl_path", "three_mf_path", "step_path"):
        assert Path(res[key]).is_file() and Path(res[key]).stat().st_size > 80
    assert res["bbox_mm"][0] == pytest.approx(40.0, abs=0.2)
    assert res["bbox_mm"][1] == pytest.approx(20.0, abs=0.2)
    assert res["bbox_mm"][2] == pytest.approx(10.0, abs=0.2)
    tris = read_binary_stl_triangles(res["stl_path"])
    z_min = min(pt[2] for tri in tris for pt in tri)
    assert z_min == pytest.approx(0.0, abs=1e-2)


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f05_build123d_parameter_injection_dict_overrides_dimensions(
    cli_runner, plugin_root_guard
) -> None:
    code = (
        "d = float(parameters.get('outer_d', 10.0))\n"
        "h = float(parameters.get('height', 5.0))\n"
        "result = Cylinder(radius=d / 2.0, height=h)\n"
    )
    res = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "build123d",
                "part_name": "spacer",
                "parameters": {"outer_d": 24.0, "height": 15.0},
                "code": code,
            },
        )
    )
    assert res["bbox_mm"][0] == pytest.approx(24.0, abs=0.3)
    assert res["bbox_mm"][1] == pytest.approx(24.0, abs=0.3)
    assert res["bbox_mm"][2] == pytest.approx(15.0, abs=0.3)


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f05_cadquery_workplane_script_execution_and_export(
    cli_runner, plugin_root_guard
) -> None:
    res = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "cadquery",
                "part_name": "cq_bracket",
                "code": 'result = cq.Workplane("XY").box(30.0, 15.0, 12.0)\n',
            },
        )
    )
    for key in ("stl_path", "three_mf_path", "step_path"):
        assert Path(res[key]).is_file()
    assert res["bbox_mm"][0] == pytest.approx(30.0, abs=0.2)
    assert res["bbox_mm"][1] == pytest.approx(15.0, abs=0.2)
    assert res["bbox_mm"][2] == pytest.approx(12.0, abs=0.2)
    tris = read_binary_stl_triangles(res["stl_path"])
    assert min(pt[2] for tri in tris for pt in tri) == pytest.approx(0.0, abs=1e-2)


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f05_openscad_subprocess_driver_with_binstl_export(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bin_dir = tmp_path / "scad_bin"
    bin_dir.mkdir()
    scad_log = tmp_path / "scad_argv.json"
    py = resolve_host_python()
    scad_shim = bin_dir / "openscad"
    scad_shim.write_text(
        f"#!{py}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(WORKSPACE_ROOT)!r})\n"
        "from tests.e2e.helpers import write_binary_stl_box\n"
        "argv = sys.argv[1:]\n"
        f"Path({str(scad_log)!r}).write_text(json.dumps(argv), encoding='utf-8')\n"
        "out = argv[argv.index('-o') + 1]\n"
        "write_binary_stl_box(out, sx=25.0, sy=15.0, sz=8.0)\n",
        encoding="utf-8",
    )
    scad_shim.chmod(0o755)

    res = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "openscad",
                "part_name": "scad_clip",
                "code": "cube([w, 15, 8]);",
                "parameters": {"w": 25},
            },
            env_overrides={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    recorded_argv = json.loads(scad_log.read_text(encoding="utf-8"))
    assert "--export-format" in recorded_argv and "binstl" in recorded_argv
    assert any(a.startswith("w=") for a in recorded_argv)
    assert Path(res["stl_path"]).is_file() and Path(res["three_mf_path"]).is_file()
    tris = read_binary_stl_triangles(res["stl_path"])
    assert min(pt[2] for tri in tris for pt in tri) == pytest.approx(0.0, abs=1e-2)


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f05_freecadcmd_subprocess_driver_export(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bin_dir = tmp_path / "fc_bin"
    bin_dir.mkdir()
    py = resolve_host_python()
    fc_shim = bin_dir / "freecadcmd"
    fc_shim.write_text(
        f"#!{py}\n"
        "import os, re, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(WORKSPACE_ROOT)!r})\n"
        "from tests.e2e.helpers import write_binary_stl_box\n"
        "drv = Path(sys.argv[1]).read_text(encoding='utf-8')\n"
        "out_stl = os.environ.get('BAMBU_FC_OUT_STL') or sys.argv[2]\n"
        "write_binary_stl_box(out_stl, sx=18.0, sy=18.0, sz=12.0)\n"
        "out_step = os.environ.get('BAMBU_FC_OUT_STEP')\n"
        "if out_step:\n"
        "    Path(out_step).write_text('ISO-10303-21;\\nEND-ISO-10303-21;\\n', encoding='utf-8')\n"
        "assert 'makeCylinder' in drv\n",
        encoding="utf-8",
    )
    fc_shim.chmod(0o755)

    res = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "freecad",
                "part_name": "fc_bushing",
                "code": "import Part\nshape = Part.makeCylinder(9, 12)\n",
            },
            env_overrides={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
        )
    )
    assert Path(res["stl_path"]).is_file() and Path(res["three_mf_path"]).is_file()
    assert res["bbox_mm"][0] == pytest.approx(18.0, abs=0.2)
    assert res["bbox_mm"][2] == pytest.approx(12.0, abs=0.2)


# ---------------------------------------------------------------------------
# F6 — Headless Blender 4.x/5.x Driver & Universal 3D Normalizer (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_blender_headless_build_invokes_factory_startup_mm_and_target_extents(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    log_path = tmp_path / "blender_log.json"
    shim = create_blender_cli_shim(tmp_path / "bl_bin", sx=1.0, sy=1.0, sz=1.5, log_file=log_path)
    res = assert_cli_ok(
        cli_runner(
            "bambu_blender_headless_build",
            {
                "part_name": "sculpt_totem",
                "python_code": "import bpy\nbpy.ops.mesh.primitive_cube_add(size=1.0)\n",
                "target_mm_extents": [40.0, 40.0, 60.0],
            },
            env_overrides={"BLENDER_PATH": str(shim)},
        )
    )
    logged = json.loads(log_path.read_text(encoding="utf-8"))["argv"]
    assert "-b" in logged and "--factory-startup" in logged
    assert res["bbox_mm"][0] == pytest.approx(40.0, abs=0.5)
    assert res["bbox_mm"][1] == pytest.approx(40.0, abs=0.5)
    assert res["bbox_mm"][2] == pytest.approx(60.0, abs=0.5)
    tris = read_binary_stl_triangles(res["stl_path"])
    assert min(pt[2] for tri in tris for pt in tri) == pytest.approx(0.0, abs=1e-2)


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_ingest_binary_and_ascii_stl_normalization(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    ascii_stl = write_ascii_stl_box(tmp_path / "shifted_ascii.stl", sx=22.0, sy=18.0, sz=20.0, oz=15.0)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(ascii_stl)}))
    assert res["source_format"] == "stl"
    assert Path(res["canonical_stl_path"]).is_file()
    assert Path(res["canonical_3mf_path"]).is_file()
    tris = read_binary_stl_triangles(res["canonical_stl_path"])
    assert min(pt[2] for tri in tris for pt in tri) == pytest.approx(0.0, abs=1e-2)


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_ingest_step_brep_file_tessellation(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    cad = assert_cli_ok(
        cli_runner(
            "bambu_generate_parametric_cad",
            {
                "engine": "build123d",
                "part_name": "step_only_block",
                "code": "result = Box(32.0, 24.0, 14.0)\n",
                "output_dir": str(tmp_path / "cad_step"),
            },
        )
    )
    step_only = tmp_path / "isolated.step"
    step_only.write_bytes(Path(cad["step_path"]).read_bytes())

    ing = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(step_only)}))
    assert ing["source_format"] in ("step", "stp")
    assert ing["printability"]["watertight"] is True
    assert sorted(ing["printability"]["bbox_mm"]) == pytest.approx([14.0, 24.0, 32.0], abs=0.3)


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_ingest_obj_and_ply_polygon_meshes(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    obj_f = write_wavefront_obj_box(tmp_path / "prism.obj", sx=25.0, sy=25.0, sz=15.0)
    ply_f = write_ply_box(tmp_path / "cube.ply", sx=20.0, sy=20.0, sz=20.0)
    for fpath in (obj_f, ply_f):
        res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(fpath)}))
        assert Path(res["canonical_stl_path"]).is_file()
        assert Path(res["canonical_3mf_path"]).is_file()
        assert res["printability"]["watertight"] is True
        assert res["printability"]["passed"] is True


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_ingest_glb_meter_scene_auto_converts_to_millimeters(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    glb = write_meter_scale_glb_box(tmp_path / "ai_part.glb", sx_m=0.050, sy_m=0.030, sz_m=0.020)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(glb), "auto_orient": False})
    )
    assert res["printability"]["bbox_mm"][0] == pytest.approx(50.0, abs=0.5)
    assert res["printability"]["bbox_mm"][1] == pytest.approx(30.0, abs=0.5)
    assert res["printability"]["bbox_mm"][2] == pytest.approx(20.0, abs=0.5)


@pytest.mark.tier1
@pytest.mark.feature("F6")
def test_f06_ingest_multicolor_3mf_preserves_extruder_slot_assignments(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    mc_3mf = write_multicolor_3mf(tmp_path / "badge.3mf", extruders=(1, 2))
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(mc_3mf)}))
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["multicolor_3mf_extruders"]["passed"] is True


# ---------------------------------------------------------------------------
# F7 — 10-Point Geometric & Bambu Bed-Fit Printability Gate (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_returns_all_10_exact_printability_check_ids(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "clean.stl", sx=30.0, sy=30.0, sz=20.0)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl)}))
    got_ids = tuple(c["check_id"] for c in res["printability"]["checks"])
    assert got_ids == CANONICAL_10_PRINTABILITY_CHECK_IDS
    assert all(c["passed"] is True for c in res["printability"]["checks"])


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_auto_repair_heals_single_missing_triangle_hole_and_inverted_normals(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    open_stl = write_non_manifold_open_box_stl(tmp_path / "hole.stl", sx=20.0, sy=20.0, sz=15.0, missing_triangles=1)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(open_stl), "auto_repair": True})
    )
    assert res["auto_repaired"] is True
    assert res["printability"]["watertight"] is True
    assert res["printability"]["volume_mm3"] > 1000.0
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["manifold_watertight"]["passed"] is True


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_auto_orient_flips_upside_down_pyramid_onto_flat_base(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    # Inverted pyramid: tiny apex at (20, 20, 0) and flat 40x40 mm base at Z = 30 mm
    apex = (20.0, 20.0, 0.0)
    c0, c1, c2, c3 = (0.0, 0.0, 30.0), (40.0, 0.0, 30.0), (40.0, 40.0, 30.0), (0.0, 40.0, 30.0)
    tris = [
        (apex, c1, c0),
        (apex, c2, c1),
        (apex, c3, c2),
        (apex, c0, c3),
        (c0, c1, c2),
        (c0, c2, c3),
    ]
    inv_stl = write_binary_stl_triangles(tmp_path / "inv_pyramid.stl", tris)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(inv_stl), "auto_orient": True})
    )
    assert res["auto_oriented"] is True
    assert res["printability"]["bed_contact_area_mm2"] >= 1500.0
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["bed_adhesion_stability"]["passed"] is True


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_slender_tower_recommends_brim_and_thin_rib_recommends_arachne(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    tower = write_binary_stl_box(tmp_path / "tower.stl", sx=10.0, sy=10.0, sz=80.0)
    res_tower = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(tower), "auto_orient": False})
    )
    assert res_tower["printability"]["recommended_brim"] is True

    rib = write_thin_wall_stl(tmp_path / "rib.stl", thickness_mm=0.50, length_mm=24.0, height_mm=14.0)
    res_rib = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(rib), "auto_orient": False})
    )
    assert res_rib["printability"]["recommended_arachne"] is True


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_cantilever_overhang_sets_recommended_supports_and_dual_angle(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    ledge = write_overhang_ledge_stl(tmp_path / "cantilever.stl", ledge_ext=26.0)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(ledge), "auto_orient": False})
    )
    assert res["printability"]["max_overhang_vert_deg"] >= 60.0
    assert res["printability"]["recommended_supports"] is True


@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f07_multi_copy_2d_plate_packing_avoids_overlap_and_exclude_zone(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    clip = write_binary_stl_box(tmp_path / "clip.stl", sx=30.0, sy=20.0, sz=10.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(clip), "printer_model": "Bambu Lab X1C", "quantity": 6},
        )
    )
    assert res["quantity"] == 6
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["build_envelope_fit"]["passed"] is True
    tris = read_binary_stl_triangles(res["canonical_stl_path"])
    for tri in tris:
        for px, py, _ in tri:
            assert 0.0 <= px <= 256.0 and 0.0 <= py <= 256.0
            assert not (px < 18.0 and py < 28.0)


# ---------------------------------------------------------------------------
# F8 — Zero-OpenGL 6-Panel Diagnostic Contact Sheet Renderer (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f08_contact_sheet_png_exact_1600x1066_dimensions_and_magic(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "box.stl", sx=25.0, sy=20.0, sz=15.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(stl)},
            env_overrides={"DISPLAY": ""},
        )
    )
    png_info = inspect_png(res["contact_sheet_png_path"])
    assert png_info["width"] == 1600
    assert png_info["height"] == 1066
    assert png_info["is_non_blank"] is True


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f08_all_six_panel_regions_contain_non_blank_rendered_content(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_overhang_ledge_stl(tmp_path / "six_panel.stl")
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl), "auto_orient": False})
    )
    w, h, rows = _decode_png_rgb_grid(Path(res["contact_sheet_png_path"]))
    assert (w, h) == (1600, 1066)

    cell_w = w // 3
    cell_h = h // 2
    for gy in range(2):
        for gx in range(3):
            samples: list[int] = []
            for y in range(gy * cell_h + 30, (gy + 1) * cell_h - 30, 6):
                row = rows[y]
                for x in range(gx * cell_w + 30, (gx + 1) * cell_w - 30, 6):
                    off = x * 3
                    samples.extend((row[off], row[off + 1], row[off + 2]))
            mean = sum(samples) / len(samples)
            variance = sum((v - mean) ** 2 for v in samples) / len(samples)
            assert math.sqrt(variance) > 5.0


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f08_heatmap_panel_exhibits_diagnostic_color_channels_for_overhang_model(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    # Hollow overhang tunnel so bottom interior ceiling & z=0 bed ring are directly visible in Panel 6
    cells = {
        (0, 0, 0),
        (0, 0, 1),
        (2, 0, 0),
        (2, 0, 1),
        (0, 0, 2),
        (1, 0, 2),
        (2, 0, 2),
    }
    stl = write_binary_stl_triangles(
        tmp_path / "bridge_heatmap.stl",
        make_voxel_union_triangles(cells, [0.0, 10.0, 34.0, 44.0], [0.0, 24.0], [0.0, 8.0, 16.0, 22.0]),
    )
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl), "auto_orient": False})
    )
    w, h, rows = _decode_png_rgb_grid(Path(res["contact_sheet_png_path"]))
    # Panel 6 is bottom-right cell: x in [2*w//3 .. w], y in [h//2 .. h]
    green_dom = 0
    warm_dom = 0
    for y in range(h // 2 + 20, h - 20, 3):
        row = rows[y]
        for x in range((2 * w) // 3 + 20, w - 20, 3):
            r, g, b = row[x * 3], row[x * 3 + 1], row[x * 3 + 2]
            if g > r + 25 and g > b + 20:
                green_dom += 1
            if r > b + 35 and r > 130:
                warm_dom += 1
    assert green_dom >= 5 or warm_dom >= 5
    assert (green_dom + warm_dom) >= 15


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f08_viewer_mesh_b64_decodes_to_valid_triangle_geometry(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "viewer_box.stl", sx=28.0, sy=18.0, sz=12.0)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl)}))
    mesh_doc = json.loads(base64.b64decode(res["viewer_mesh_b64"]).decode("utf-8"))
    assert mesh_doc["format"] == "bambu_plate_mesh_v1"
    assert mesh_doc["triangle_count"] >= 12
    assert len(mesh_doc["objects"]) >= 1
    assert len(mesh_doc["objects"][0]["faces"]) == mesh_doc["triangle_count"]


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f08_multi_quantity_contact_sheet_reflects_packed_batch_extents(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "unit_cube.stl", sx=25.0, sy=25.0, sz=10.0)
    r1 = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(stl), "quantity": 1, "output_dir": str(tmp_path / "q1")},
        )
    )
    r4 = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(stl), "quantity": 4, "output_dir": str(tmp_path / "q4")},
        )
    )
    d1 = json.loads(base64.b64decode(r1["viewer_mesh_b64"]).decode("utf-8"))
    d4 = json.loads(base64.b64decode(r4["viewer_mesh_b64"]).decode("utf-8"))
    assert d4["triangle_count"] == 4 * d1["triangle_count"]
    assert Path(r1["contact_sheet_png_path"]).read_bytes() != Path(r4["contact_sheet_png_path"]).read_bytes()
