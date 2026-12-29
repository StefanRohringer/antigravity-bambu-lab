"""Universal 3D format normalizer (`.step`/`.stp`/`.3mf`/`.stl`/`.obj`/`.glb`/`.gltf`/`.ply`/`.blend`/`.scad`/`.FCStd`)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from ..env_bootstrap import resolve_plugin_paths
from ..models import DEFAULT_PRINTER_MODEL, NormalizedModelArtifact
from ..slicer_pipeline.fleet_registry import resolve_printer_model_spec
from .blender_driver import run_blender_headless_build
from .errors import CadPipelineError
from .mesh_io import (
    LoadedMeshPart,
    assert_xml_no_doctype_or_entity,
    encode_viewer_mesh_b64,
    looks_like_xml_bytes,
    read_3mf_parts,
    validate_and_slugify_part_name,
    validate_stl_file_bytes,
    write_3mf_archive,
    write_binary_stl,
)
from .parametric_driver import generate_parametric_cad
from .printability_qa import run_10_point_printability_gate
from .visual_qa import render_diagnostic_contact_sheet

SUPPORTED_INGEST_EXTENSIONS: dict[str, str] = {
    ".stl": "stl",
    ".3mf": "3mf",
    ".step": "step",
    ".stp": "stp",
    ".obj": "obj",
    ".glb": "glb",
    ".gltf": "gltf",
    ".ply": "ply",
    ".blend": "blend",
    ".scad": "scad",
    ".fcstd": "fcstd",
}


def _guard_xml_prefixed_file(path: Path) -> None:
    """Reject disguised or XML-based 3D files containing unsafe `<!DOCTYPE` or `<!ENTITY` declarations."""
    try:
        with path.open("rb") as fh:
            head = fh.read(512)
        if looks_like_xml_bytes(head):
            assert_xml_no_doctype_or_entity(path.read_bytes(), source_name=path.name)
    except CadPipelineError:
        raise
    except OSError as exc:
        raise CadPipelineError("MODEL_FILE_NOT_FOUND", f"Unable to read model file {path}: {exc}") from exc


def _tessellate_step_file(step_path: Path, scratch_dir: Path) -> list[LoadedMeshPart]:
    """Tessellate an ISO-10303 `.step`/`.stp` B-Rep solid using build123d / OpenCASCADE."""
    _guard_xml_prefixed_file(step_path)
    try:
        import build123d as bd
    except ImportError as exc:
        raise CadPipelineError("MISSING_OCCT_RUNTIME", f"build123d / OpenCASCADE is unavailable to import STEP: {exc}") from exc

    try:
        shape = bd.import_step(str(step_path))
    except Exception as exc:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"Failed to parse STEP B-Rep {step_path.name}: {exc}") from exc

    solids = list(shape.solids()) if hasattr(shape, "solids") else []
    targets = solids if solids else [shape]
    parts: list[LoadedMeshPart] = []

    for idx, solid in enumerate(targets, start=1):
        tmp_stl = scratch_dir / f".step_solid_{idx}.stl"
        try:
            bd.export_stl(solid, str(tmp_stl), tolerance=0.02, angular_tolerance=0.1)
            validate_stl_file_bytes(tmp_stl)
            tm = trimesh.load(str(tmp_stl), file_type="stl", force="mesh")
        except Exception as exc:
            raise CadPipelineError("CORRUPT_MODEL_FILE", f"Failed to tessellate STEP solid #{idx} in {step_path.name}: {exc}") from exc
        finally:
            tmp_stl.unlink(missing_ok=True)
        if isinstance(tm, trimesh.Trimesh) and len(tm.faces) >= 4:
            parts.append(LoadedMeshPart(name=f"{step_path.stem}_{idx}" if len(targets) > 1 else step_path.stem, mesh=tm, object_id=idx, extruder=1))

    if not parts:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"STEP file {step_path.name} contains zero valid 3D solids.")
    return parts


def _load_trimesh_parts(path: Path, fmt: str) -> tuple[list[LoadedMeshPart], bool]:
    """Load `.stl`, `.obj`, `.ply`, `.glb`, or `.gltf` into `LoadedMeshPart` list + glTF meter scale flag."""
    _guard_xml_prefixed_file(path)
    if fmt == "stl":
        validate_stl_file_bytes(path)

    try:
        loaded = trimesh.load(str(path), file_type=fmt)
    except Exception as exc:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"Failed to parse {fmt.upper()} file {path.name}: {exc}") from exc

    parts: list[LoadedMeshPart] = []
    if isinstance(loaded, trimesh.Scene):
        geom_items = list(loaded.dump(concatenate=False))
        for idx, g in enumerate(geom_items, start=1):
            if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0:
                parts.append(LoadedMeshPart(name=f"{path.stem}_{idx}" if len(geom_items) > 1 else path.stem, mesh=g, object_id=idx, extruder=1))
    elif isinstance(loaded, trimesh.Trimesh):
        if len(loaded.faces) > 0:
            parts.append(LoadedMeshPart(name=path.stem, mesh=loaded, object_id=1, extruder=1))

    if not parts:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"{fmt.upper()} file {path.name} contains zero triangle faces.")

    gltf_scaled = False
    if fmt in {"glb", "gltf"}:
        comb = trimesh.util.concatenate([p.mesh for p in parts])
        ext = np.asarray(comb.bounds[1] - comb.bounds[0], dtype=np.float64)
        # glTF 2.0 specification defines 1 unit = 1 meter; convert meter-scale scenes (< 2.0 units) to mm!
        if 0.0 < float(np.max(ext)) < 2.0:
            for p in parts:
                p.mesh.apply_scale(1000.0)
            gltf_scaled = True

    return parts, gltf_scaled


def ingest_and_verify_model(
    input_path: str | Path,
    printer_model: str = DEFAULT_PRINTER_MODEL,
    quantity: int = 1,
    auto_orient: bool = True,
    auto_repair: bool = True,
    output_dir: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
) -> NormalizedModelArtifact:
    """Normalize any supported 3D file to canonical `mm`, run 10-point QA + 2D packing, and render 6-panel PNG."""
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1 or quantity > 256:
        raise CadPipelineError("INVALID_QUANTITY", f"`quantity` must be an integer >= 1 (got {quantity!r}).")

    try:
        printer_spec = resolve_printer_model_spec(printer_model)
    except ValueError as exc:
        raise CadPipelineError("UNKNOWN_PRINTER_MODEL", str(exc)) from exc

    if not isinstance(input_path, (str, Path)) or not str(input_path).strip():
        raise CadPipelineError("MODEL_FILE_NOT_FOUND", "`input_path` must be a non-empty file path.")

    src_path = Path(str(input_path).strip()).expanduser().resolve(strict=False)
    if not src_path.is_file():
        raise CadPipelineError("MODEL_FILE_NOT_FOUND", f"Input 3D model file not found: {src_path}")

    ext_lower = src_path.suffix.lower()
    if ext_lower == ".3mf" and src_path.name.lower().endswith(".gcode.3mf"):
        ext_lower = ".3mf"
    if ext_lower in {".xml", ".amf", ".dae"}:
        _guard_xml_prefixed_file(src_path)
    if ext_lower not in SUPPORTED_INGEST_EXTENSIONS:
        supported_list = ", ".join(sorted(SUPPORTED_INGEST_EXTENSIONS.keys()))
        raise CadPipelineError(
            "UNSUPPORTED_MODEL_FORMAT",
            f"Unsupported 3D file extension {src_path.suffix!r} on {src_path.name}. Supported formats: {supported_list}.",
        )

    source_format = SUPPORTED_INGEST_EXTENSIONS[ext_lower]
    base_stem = src_path.name[:-10] if src_path.name.lower().endswith(".gcode.3mf") else src_path.stem
    part_slug = validate_and_slugify_part_name(base_stem or "model")

    paths = resolve_plugin_paths(data_dir, initialize=True)
    if output_dir is not None and str(output_dir).strip():
        out_dir = Path(str(output_dir).strip()).expanduser().resolve(strict=False)
    else:
        out_dir = (paths.work_dir / f"ingest_{part_slug}").resolve(strict=False)
    if out_dir == paths.plugin_root or paths.plugin_root in out_dir.parents:
        raise CadPipelineError("IMMUTABLE_PLUGIN_ROOT", "output_dir must not reside inside immutable PLUGIN_ROOT.")
    out_dir.mkdir(parents=True, exist_ok=True)

    three_mf_meta: dict[str, Any] = {}
    gltf_scaled = False
    preserved_step_path: str | None = None

    with tempfile.TemporaryDirectory(dir=str(out_dir), prefix=".ingest_tmp_") as tmp_s:
        tmp_dir = Path(tmp_s)
        if source_format == "3mf":
            raw_parts, three_mf_meta = read_3mf_parts(src_path)
        elif source_format in {"step", "stp"}:
            raw_parts = _tessellate_step_file(src_path, tmp_dir)
            preserved_step_path = str(src_path)
        elif source_format == "scad":
            scad_res = generate_parametric_cad(
                engine="openscad",
                code=src_path.read_text(encoding="utf-8", errors="replace"),
                part_name=part_slug,
                output_dir=tmp_dir,
                data_dir=data_dir,
            )
            raw_parts, _ = _load_trimesh_parts(Path(scad_res["stl_path"]), "stl")
        elif source_format == "blend":
            bl_res = run_blender_headless_build(
                python_code="# Export existing .blend scene meshes\npass\n",
                part_name=part_slug,
                blend_file=src_path,
                output_dir=tmp_dir,
                data_dir=data_dir,
            )
            raw_parts, _ = _load_trimesh_parts(Path(bl_res["stl_path"]), "stl")
        elif source_format == "fcstd":
            fc_code = (
                "import FreeCAD as App\n"
                f"doc = App.openDocument({str(src_path)!r})\n"
                "App.setActiveDocument(doc.Name)\n"
            )
            fc_res = generate_parametric_cad(
                engine="freecad",
                code=fc_code,
                part_name=part_slug,
                output_dir=tmp_dir,
                data_dir=data_dir,
            )
            raw_parts, _ = _load_trimesh_parts(Path(fc_res["stl_path"]), "stl")
            preserved_step_path = fc_res.get("step_path")
        else:
            raw_parts, gltf_scaled = _load_trimesh_parts(src_path, source_format)

    packed_parts, report, was_oriented, was_repaired = run_10_point_printability_gate(
        raw_parts,
        source_format=source_format,
        three_mf_meta=three_mf_meta,
        printer_spec=printer_spec,
        quantity=quantity,
        auto_orient=auto_orient,
        auto_repair=auto_repair,
        gltf_scaled_from_meters=gltf_scaled,
    )

    canonical_stl = out_dir / f"{part_slug}_canonical.stl"
    canonical_3mf = out_dir / f"{part_slug}_canonical.3mf"
    contact_png = out_dir / f"{part_slug}_qa_contact_sheet.png"

    combined_packed = trimesh.util.concatenate([p.mesh for p in packed_parts])
    write_binary_stl(combined_packed, canonical_stl)
    write_3mf_archive(packed_parts, canonical_3mf)

    render_diagnostic_contact_sheet(
        combined_packed,
        contact_png,
        part_name=part_slug,
        printer_spec=printer_spec,
        quantity=quantity,
        watertight=report.watertight,
    )
    viewer_b64 = encode_viewer_mesh_b64(packed_parts)

    return NormalizedModelArtifact(
        canonical_stl_path=str(canonical_stl),
        canonical_3mf_path=str(canonical_3mf),
        step_path=preserved_step_path,
        source_format=source_format,
        part_name=part_slug,
        quantity=quantity,
        printer_model=printer_spec.canonical_name,
        auto_oriented=was_oriented,
        auto_repaired=was_repaired,
        printability=report,
        contact_sheet_png_path=str(contact_png),
        viewer_mesh_b64=viewer_b64,
    )
