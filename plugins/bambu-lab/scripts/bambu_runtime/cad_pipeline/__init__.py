"""M2 Multi-Backend CAD/Blender Pipeline, Universal 3D Normalizer, and 10-Point Geometric + Visual QA."""

from __future__ import annotations

import importlib
from typing import Any

from .errors import CadPipelineError

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "run_blender_headless_build": (".blender_driver", "run_blender_headless_build"),
    "LoadedMeshPart": (".mesh_io", "LoadedMeshPart"),
    "assert_xml_no_doctype_or_entity": (".mesh_io", "assert_xml_no_doctype_or_entity"),
    "encode_viewer_mesh_b64": (".mesh_io", "encode_viewer_mesh_b64"),
    "is_unsafe_zip_member_path": (".mesh_io", "is_unsafe_zip_member_path"),
    "looks_like_xml_bytes": (".mesh_io", "looks_like_xml_bytes"),
    "read_3mf_parts": (".mesh_io", "read_3mf_parts"),
    "sanitize_bambu_xml_text": (".mesh_io", "sanitize_bambu_xml_text"),
    "validate_and_slugify_part_name": (".mesh_io", "validate_and_slugify_part_name"),
    "validate_stl_file_bytes": (".mesh_io", "validate_stl_file_bytes"),
    "write_3mf_archive": (".mesh_io", "write_3mf_archive"),
    "write_binary_stl": (".mesh_io", "write_binary_stl"),
    "SUPPORTED_INGEST_EXTENSIONS": (".normalizer", "SUPPORTED_INGEST_EXTENSIONS"),
    "ingest_and_verify_model": (".normalizer", "ingest_and_verify_model"),
    "SUPPORTED_CAD_ENGINES": (".parametric_driver", "SUPPORTED_CAD_ENGINES"),
    "generate_parametric_cad": (".parametric_driver", "generate_parametric_cad"),
    "pack_parts_on_plate": (".printability_qa", "pack_parts_on_plate"),
    "run_10_point_printability_gate": (".printability_qa", "run_10_point_printability_gate"),
    "render_diagnostic_contact_sheet": (".visual_qa", "render_diagnostic_contact_sheet"),
    "render_plate_thumbnail_512": (".visual_qa", "render_plate_thumbnail_512"),
}

__all__ = ["CadPipelineError", *sorted(_LAZY_EXPORTS.keys())]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(target[0], __name__)
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(__all__))
