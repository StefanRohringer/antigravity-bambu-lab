"""M3 Bambu Fleet Registry, 3-Layer Profile Flattener, 8-Intent Auto-Slicer, and 10-Point `.gcode.3mf` Forensics."""

from __future__ import annotations

import importlib
from typing import Any

from .errors import SlicerPipelineError

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ENCLOSURE_REQUIRED_FILAMENT_TYPES": (".fleet_registry", "ENCLOSURE_REQUIRED_FILAMENT_TYPES"),
    "FLEET_MODEL_SPECS": (".fleet_registry", "FLEET_MODEL_SPECS"),
    "FLEET_THERMAL_SPECS": (".fleet_registry", "FLEET_THERMAL_SPECS"),
    "ModelThermalSpec": (".fleet_registry", "ModelThermalSpec"),
    "PRIMARY_FLEET_ORDER": (".fleet_registry", "PRIMARY_FLEET_ORDER"),
    "get_max_bed_temp_c": (".fleet_registry", "get_max_bed_temp_c"),
    "get_model_thermal_limits": (".fleet_registry", "get_model_thermal_limits"),
    "is_printer_enclosed": (".fleet_registry", "is_printer_enclosed"),
    "list_fleet_specs": (".fleet_registry", "list_fleet_specs"),
    "requires_enclosed_chamber": (".fleet_registry", "requires_enclosed_chamber"),
    "resolve_printer_model_spec": (".fleet_registry", "resolve_printer_model_spec"),
    "IntentSlicingPlan": (".intent_heuristics", "IntentSlicingPlan"),
    "build_intent_slicing_plan": (".intent_heuristics", "build_intent_slicing_plan"),
    "BblProfileIndex": (".profile_flattener", "BblProfileIndex"),
    "adapt_flattened_profiles_for_nozzle": (".profile_flattener", "adapt_flattened_profiles_for_nozzle"),
    "apply_stringified_overrides": (".profile_flattener", "apply_stringified_overrides"),
    "discover_local_bambu_studio_profile_dirs": (".profile_flattener", "discover_local_bambu_studio_profile_dirs"),
    "get_bundled_bbl_profiles_dir": (".profile_flattener", "get_bundled_bbl_profiles_dir"),
    "validate_bed_type_for_printer": (".profile_flattener", "validate_bed_type_for_printer"),
    "FILAMENT_CROSS_SECTION_CM3_PER_M": (".cli_slicer", "FILAMENT_CROSS_SECTION_CM3_PER_M"),
    "run_builtin_planar_slicer": (".cli_slicer", "run_builtin_planar_slicer"),
    "run_external_slicer_cli": (".cli_slicer", "run_external_slicer_cli"),
    "audit_and_seal_gcode_3mf": (".forensic_3mf", "audit_and_seal_gcode_3mf"),
    "auto_slice_and_audit": (".forensic_3mf", "auto_slice_and_audit"),
}

__all__ = ["SlicerPipelineError", *sorted(_LAZY_EXPORTS.keys())]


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
