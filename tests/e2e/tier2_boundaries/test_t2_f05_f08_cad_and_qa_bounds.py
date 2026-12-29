"""Tier 2 Boundary, Malformed-Input & DFM Rejection E2E Tests for CAD, Blender & QA F5–F8 (22 tests)."""

from __future__ import annotations

import base64
import math
from pathlib import Path
import struct

import pytest

from tests.e2e.helpers import (
    Triangle3D,
    assert_cli_error,
    assert_cli_ok,
    create_blender_cli_shim,
    inspect_png,
    make_axis_aligned_box_triangles,
    write_binary_stl_box,
    write_binary_stl_triangles,
    write_multicolor_3mf,
    write_non_manifold_open_box_stl,
    write_overlapping_assembly_3mf,
)


def _make_subdivided_icosphere_triangles(radius: float = 18.0, subdivisions: int = 4) -> list[Triangle3D]:
    """Generate a closed 2-manifold sphere with 20 * 4^subdivisions triangles (subdivisions=4 -> 5120 faces)."""
    phi = (1.0 + math.sqrt(5.0)) / 2.0

    def _norm(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
        m = math.sqrt(vx * vx + vy * vy + vz * vz)
        return (radius * vx / m, radius * vy / m, radius * vz / m + radius)

    v = [
        _norm(-1, phi, 0),
        _norm(1, phi, 0),
        _norm(-1, -phi, 0),
        _norm(1, -phi, 0),
        _norm(0, -1, phi),
        _norm(0, 1, phi),
        _norm(0, -1, -phi),
        _norm(0, 1, -phi),
        _norm(phi, 0, -1),
        _norm(phi, 0, 1),
        _norm(-phi, 0, -1),
        _norm(-phi, 0, 1),
    ]
    faces = [
        (v[0], v[11], v[5]),
        (v[0], v[5], v[1]),
        (v[0], v[1], v[7]),
        (v[0], v[7], v[10]),
        (v[0], v[10], v[11]),
        (v[1], v[5], v[9]),
        (v[5], v[11], v[4]),
        (v[11], v[10], v[2]),
        (v[10], v[7], v[6]),
        (v[7], v[1], v[8]),
        (v[3], v[9], v[4]),
        (v[3], v[4], v[2]),
        (v[3], v[2], v[6]),
        (v[3], v[6], v[8]),
        (v[3], v[8], v[9]),
        (v[4], v[9], v[5]),
        (v[2], v[4], v[11]),
        (v[6], v[2], v[10]),
        (v[8], v[6], v[7]),
        (v[9], v[8], v[1]),
    ]

    def _mid(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
        mx = 0.5 * (a[0] + b[0])
        my = 0.5 * (a[1] + b[1])
        mz = 0.5 * (a[2] + b[2]) - radius
        return _norm(mx, my, mz)

    for _ in range(subdivisions):
        nxt: list[Triangle3D] = []
        for a, b, c in faces:
            ab, bc, ca = _mid(a, b), _mid(b, c), _mid(c, a)
            nxt.extend([(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)])
        faces = nxt
    return faces


# ---------------------------------------------------------------------------
# F5 — Built-In Headless Parametric CAD Engine Boundaries (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f05_bound_unsupported_cad_engine_name_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner(
        "bambu_generate_parametric_cad",
        {"engine": "solidworks_2099", "code": "x = 1", "part_name": "x"},
    )
    assert_cli_error(res, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f05_bound_python_syntax_and_runtime_exception_in_build123d_code_clean_exit2(
    cli_runner, plugin_root_guard
) -> None:
    r_syn = cli_runner(
        "bambu_generate_parametric_cad",
        {"engine": "build123d", "code": "def broken(:\n  pass", "part_name": "bad_syn"},
    )
    assert_cli_error(r_syn, expected_exit=2)

    r_fil = cli_runner(
        "bambu_generate_parametric_cad",
        {
            "engine": "build123d",
            "code": "b = Box(10, 10, 10)\nresult = fillet(b.edges(), radius=999.0)\n",
            "part_name": "bad_fillet",
        },
    )
    assert_cli_error(r_fil, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f05_bound_script_producing_zero_geometry_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner(
        "bambu_generate_parametric_cad",
        {"engine": "build123d", "code": "x = 1 + 1\n", "part_name": "empty_part"},
    )
    assert_cli_error(res, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f05_bound_missing_openscad_or_freecadcmd_binary_returns_actionable_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner(
        "bambu_generate_parametric_cad",
        {"engine": "freecad", "code": "import Part\n", "part_name": "no_fc"},
        env_overrides={"PATH": "/usr/bin:/bin", "FREECADCMD_BIN": "", "FREECAD_BIN": ""},
    )
    err = assert_cli_error(res, expected_exit=2)
    assert "freecad" in err["message"].lower() or "build123d" in err["message"].lower()


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f05_bound_part_name_path_traversal_sanitized_or_rejected(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    out_dir = tmp_path / "safe_out"
    out_dir.mkdir()
    res = cli_runner(
        "bambu_generate_parametric_cad",
        {
            "engine": "build123d",
            "part_name": "../../escape_attempt",
            "code": "result = Box(10.0, 10.0, 10.0)\n",
            "output_dir": str(out_dir),
        },
    )
    assert res.returncode in (0, 2)
    assert not (tmp_path / "escape_attempt.stl").exists()
    assert not (tmp_path.parent / "escape_attempt.stl").exists()


# ---------------------------------------------------------------------------
# F6 — Headless Blender Driver & Universal 3D Normalizer Boundaries (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_blender_binary_missing_returns_clean_guidance_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner(
        "bambu_blender_headless_build",
        {"python_code": "import bpy\n", "part_name": "missing_bl"},
        env_overrides={"BLENDER_PATH": "/nonexistent/blender", "PATH": "/usr/bin:/bin"},
    )
    assert_cli_error(res, expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_blender_nonzero_script_exit_propagated_cleanly(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    shim = create_blender_cli_shim(tmp_path / "bad_bl", exit_code=1, write_valid_stl=False)
    res = cli_runner(
        "bambu_blender_headless_build",
        {"python_code": "raise RuntimeError('boom')\n", "part_name": "crash_bl"},
        env_overrides={"BLENDER_PATH": str(shim)},
    )
    err = assert_cli_error(res, expected_exit=2)
    assert "failed" in err["message"].lower() or "blender" in err["message"].lower()


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_ingest_nonexistent_input_file_rejected_exit2(
    cli_runner, plugin_root_guard
) -> None:
    res = cli_runner("bambu_ingest_and_verify_model", {"input_path": "/tmp/does_not_exist_99999.stl"})
    assert_cli_error(res, expected_exit=2, expected_code_substr="NOT_FOUND")


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_ingest_unsupported_file_extension_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("hello", encoding="utf-8")
    err = assert_cli_error(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(txt_file)}),
        expected_exit=2,
    )
    assert ".stl" in err["message"].lower()


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_ingest_corrupted_truncated_binary_stl_and_bad_3mf_zip_rejected(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    trunc_stl = tmp_path / "trunc.stl"
    trunc_stl.write_bytes(b"Header".ljust(80, b"\x00") + struct.pack("<I", 5000))
    assert_cli_error(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(trunc_stl)}), expected_exit=2)

    bad_3mf = tmp_path / "corrupt.3mf"
    bad_3mf.write_bytes(b"not a zip archive")
    assert_cli_error(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(bad_3mf)}), expected_exit=2)


@pytest.mark.tier2
@pytest.mark.feature("F6")
def test_f06_bound_invalid_quantity_zero_or_negative_rejected_exit2(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "ok.stl", sx=20.0, sy=20.0, sz=10.0)
    for bad_q in (0, -3):
        assert_cli_error(
            cli_runner("bambu_ingest_and_verify_model", {"input_path": str(stl), "quantity": bad_q}),
            expected_exit=2,
        )


# ---------------------------------------------------------------------------
# F7 — 10-Point Geometric & Bambu Bed-Fit Printability Gate Boundaries (6)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_meter_scaled_0_05mm_stl_flags_unit_scale_suspect(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    tiny_stl = write_binary_stl_box(tmp_path / "meter_bug.stl", sx=0.05, sy=0.05, sz=0.05)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(tiny_stl)}))
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert res["printability"]["unit_scale_suspect"] is True or checks["unit_scale_sanity"]["passed"] is False


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_oversized_400mm_part_fails_p2s_256mm_build_envelope_fit(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    huge = write_binary_stl_box(tmp_path / "bar_400.stl", sx=400.0, sy=80.0, sz=50.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(huge), "printer_model": "Bambu Lab P2S"},
        )
    )
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["build_envelope_fit"]["passed"] is False
    assert res["printability"]["passed"] is False


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_200mm_part_fits_p2s_but_fails_a1_mini_180mm_envelope(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    plate200 = write_binary_stl_box(tmp_path / "plate200.stl", sx=200.0, sy=100.0, sz=30.0)
    r_p2s = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(plate200), "printer_model": "Bambu Lab P2S"},
        )
    )
    r_a1m = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(plate200), "printer_model": "Bambu Lab A1 Mini"},
        )
    )
    c_p2s = {c["check_id"]: c for c in r_p2s["printability"]["checks"]}
    c_a1m = {c["check_id"]: c for c in r_a1m["printability"]["checks"]}
    assert c_p2s["build_envelope_fit"]["passed"] is True
    assert c_a1m["build_envelope_fit"]["passed"] is False


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_severe_open_sheet_with_auto_repair_false_fails_manifold_watertight(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    open_box = write_non_manifold_open_box_stl(tmp_path / "open_half.stl", missing_triangles=4)
    res = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(open_box), "auto_repair": False},
        )
    )
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert res["printability"]["watertight"] is False
    assert checks["manifold_watertight"]["passed"] is False
    assert res["printability"]["passed"] is False


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_intersecting_two_body_assembly_fails_assembly_clearance(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    clash = write_overlapping_assembly_3mf(tmp_path / "clash.3mf", overlap_mm=10.0)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(clash)}))
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert checks["assembly_clearance"]["passed"] is False


@pytest.mark.tier2
@pytest.mark.feature("F7")
def test_f07_bound_wafer_thin_0_12mm_wall_fails_min_wall_thickness(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    wafer = write_binary_stl_box(tmp_path / "wafer.stl", sx=20.0, sy=0.12, sz=20.0)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(wafer), "auto_orient": False})
    )
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    assert res["printability"]["min_wall_thickness_mm"] < 0.30
    assert checks["min_wall_thickness"]["passed"] is False


# ---------------------------------------------------------------------------
# F8 — Zero-OpenGL 6-Panel Contact Sheet Renderer Boundaries (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f08_bound_renders_without_display_or_wayland_or_gpu_env(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    stl = write_binary_stl_box(tmp_path / "headless.stl", sx=24.0, sy=24.0, sz=14.0)
    res = assert_cli_ok(
        cli_runner(
            "bambu_ingest_and_verify_model",
            {"input_path": str(stl)},
            env_overrides={
                "DISPLAY": "",
                "WAYLAND_DISPLAY": "",
                "XAUTHORITY": "",
                "MPLBACKEND": "Agg",
            },
        )
    )
    info = inspect_png(res["contact_sheet_png_path"])
    assert (info["width"], info["height"]) == (1600, 1066)


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f08_bound_high_poly_5000_face_sphere_decimates_or_renders_cleanly(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    sphere_tris = _make_subdivided_icosphere_triangles(radius=18.0, subdivisions=4)
    assert len(sphere_tris) >= 5000
    sphere_stl = write_binary_stl_triangles(tmp_path / "sphere5k.stl", sphere_tris)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(sphere_stl)}))
    info = inspect_png(res["contact_sheet_png_path"])
    assert (info["width"], info["height"]) == (1600, 1066)
    assert info["is_non_blank"] is True
    raw_b64 = base64.b64decode(res["viewer_mesh_b64"])
    assert 84 < len(raw_b64) < 4 * 1024 * 1024


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f08_bound_extreme_aspect_ratio_needle_1x1x150mm_renders_without_div_by_zero(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    needle = write_binary_stl_box(tmp_path / "needle.stl", sx=1.5, sy=1.5, sz=150.0)
    res = assert_cli_ok(
        cli_runner("bambu_ingest_and_verify_model", {"input_path": str(needle), "auto_orient": False})
    )
    info = inspect_png(res["contact_sheet_png_path"])
    assert (info["width"], info["height"]) == (1600, 1066)


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f08_bound_multicolor_3mf_invalid_extruder_index_99_flagged(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    bad_ext = write_multicolor_3mf(tmp_path / "ext99.3mf", extruders=(1, 99))
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(bad_ext)}))
    checks = {c["check_id"]: c for c in res["printability"]["checks"]}
    ext_chk = checks["multicolor_3mf_extruders"]
    assert ext_chk["passed"] is False or bool(ext_chk.get("remediation_applied"))
    info = inspect_png(res["contact_sheet_png_path"])
    assert (info["width"], info["height"]) == (1600, 1066)


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f08_bound_degenerate_zero_area_sliver_triangles_cleaned_before_render(
    cli_runner, tmp_path: Path, plugin_root_guard
) -> None:
    import json

    tris = make_axis_aligned_box_triangles(20.0, 20.0, 20.0)
    for k in range(10):
        p = (float(k), 0.0, 0.0)
        tris.append((p, p, (float(k) + 1.0, 0.0, 0.0)))
    sliver_stl = write_binary_stl_triangles(tmp_path / "slivers.stl", tris)
    res = assert_cli_ok(cli_runner("bambu_ingest_and_verify_model", {"input_path": str(sliver_stl)}))
    info = inspect_png(res["contact_sheet_png_path"])
    assert (info["width"], info["height"]) == (1600, 1066)
    mesh_doc = json.loads(base64.b64decode(res["viewer_mesh_b64"]).decode("utf-8"))
    assert mesh_doc["triangle_count"] >= 12
    for obj in mesh_doc["objects"]:
        for vtx in obj["vertices"]:
            assert all(math.isfinite(float(coord)) for coord in vtx)
