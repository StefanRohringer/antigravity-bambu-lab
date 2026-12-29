"""8-archetype part-intent heuristic mapper (`draft`, `standard`, `structural`, `fine_detail`, `flexible_tpu`, `high_temp_engineering`, `watertight_container`, `multi_color_batch`)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from ..models import PART_INTENT_ARCHETYPES, PrintabilityReport, PrinterModelSpec
from .errors import SlicerPipelineError
from .fleet_registry import get_model_thermal_limits, requires_enclosed_chamber


@dataclass
class IntentSlicingPlan:
    """Resolved presets, process/filament overrides, color list, and warnings for a slicing job."""

    part_intent: str
    machine_preset: str
    process_preset: str
    filament_presets: list[str]
    filament_colors: list[str]
    bed_type: str
    nozzle_diameter_mm: float = 0.4
    process_overrides: dict[str, Any] = field(default_factory=dict)
    filament_overrides: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


_BED_TEMP_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {
        "textured_plate_temp",
        "textured_plate_temp_initial_layer",
        "hot_plate_temp",
        "hot_plate_temp_initial_layer",
        "cool_plate_temp",
        "cool_plate_temp_initial_layer",
        "eng_plate_temp",
        "eng_plate_temp_initial_layer",
        "bed_temperature_initial_layer_single",
    }
)

_NOZZLE_TEMP_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {
        "nozzle_temperature",
        "nozzle_temperature_initial_layer",
    }
)


def _extract_numeric_temps(raw_val: Any, key_name: str) -> list[float]:
    items = list(raw_val) if isinstance(raw_val, (list, tuple)) else [raw_val]
    vals: list[float] = []
    for item in items:
        if isinstance(item, bool) or item is None:
            raise SlicerPipelineError("INVALID_TEMPERATURE_OVERRIDE", f"Invalid temperature value {raw_val!r} for {key_name!r}.")
        try:
            v = float(str(item).strip().rstrip("Cc°").strip()) if isinstance(item, str) else float(item)
        except (TypeError, ValueError) as exc:
            raise SlicerPipelineError("INVALID_TEMPERATURE_OVERRIDE", f"Non-numeric temperature {raw_val!r} for {key_name!r}.") from exc
        if not math.isfinite(v):
            raise SlicerPipelineError("INVALID_TEMPERATURE_OVERRIDE", f"Non-finite temperature {raw_val!r} for {key_name!r}.")
        vals.append(v)
    return vals


def _infer_material_from_preset_name(preset_name: str | None) -> str | None:
    if not preset_name or not preset_name.strip():
        return None
    up = preset_name.strip().upper()
    for token in (
        "PAHT-CF",
        "PA6-CF",
        "PA6-GF",
        "PA12-CF",
        "PA-CF",
        "PA-GF",
        "PPA-CF",
        "PPS-CF",
        "PET-CF",
        "ASA-CF",
        "ASA-AERO",
        "ABS-GF",
        "PC-CF",
        "ASA",
        "ABS",
        "PETG",
        "TPU",
        "PLA",
    ):
        if re.search(rf"(?<![A-Z0-9]){re.escape(token)}(?![A-Z0-9])", up):
            return token
    for short_tok in ("PC", "PA"):
        if re.search(rf"(?<![A-Z0-9]){short_tok}(?![A-Z0-9])", up):
            return short_tok
    return None


def _validate_plan_nozzle(raw_nozzle: Any, printer_spec: PrinterModelSpec) -> float:
    if isinstance(raw_nozzle, bool) or raw_nozzle is None:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"Invalid nozzle_diameter_mm {raw_nozzle!r}.")
    try:
        noz = float(raw_nozzle)
    except (TypeError, ValueError) as exc:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"Invalid nozzle_diameter_mm {raw_nozzle!r}.") from exc
    if not math.isfinite(noz) or noz <= 0.0:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"nozzle_diameter_mm must be positive and finite (got {raw_nozzle!r}).")
    for sup in printer_spec.supported_nozzles_mm:
        if abs(noz - float(sup)) < 1e-2:
            return float(sup)
    raise SlicerPipelineError(
        "UNSUPPORTED_NOZZLE_DIAMETER",
        f"Nozzle diameter {noz:g}mm is not supported on {printer_spec.canonical_name} ({printer_spec.model_id}). "
        f"Supported nozzles: {printer_spec.supported_nozzles_mm}.",
    )


def _scale_layer_height_str(base_lh_04: float, eff_nozzle: float) -> str:
    ratio = eff_nozzle / 0.4
    raw_scaled = base_lh_04 * ratio
    rounded_02 = round(raw_scaled / 0.02) * 0.02
    min_lh = max(0.06, round(0.25 * eff_nozzle, 2))
    max_lh = round(0.70 * eff_nozzle, 2)
    clamped = max(min_lh, min(max_lh, round(rounded_02, 2)))
    return f"{clamped:.2f}".rstrip("0").rstrip(".")


def build_intent_slicing_plan(
    *,
    printer_spec: PrinterModelSpec,
    part_intent: str,
    printability: PrintabilityReport,
    filament_preset: str | None = None,
    filament_colors: list[str] | None = None,
    detected_extruder_count: int = 1,
    user_overrides: dict[str, Any] | None = None,
    nozzle_diameter_mm: float = 0.4,
) -> IntentSlicingPlan:
    """Map `(part_intent, printability, printer_spec, user_overrides)` to flattened slicer presets & parameters."""
    if not isinstance(part_intent, str) or part_intent.strip().lower() not in PART_INTENT_ARCHETYPES:
        valid_str = ", ".join(PART_INTENT_ARCHETYPES)
        raise SlicerPipelineError(
            "INVALID_PART_INTENT",
            f"Unsupported part_intent {part_intent!r}. Valid part_intent archetypes: {valid_str}.",
        )
    intent = part_intent.strip().lower()
    overrides_in = dict(user_overrides or {})
    eff_nozzle = _validate_plan_nozzle(nozzle_diameter_mm, printer_spec)
    thermal = get_model_thermal_limits(printer_spec)

    # Determine effective requested filament material before building presets
    explicit_ft_raw = overrides_in.get("filament_type")
    if isinstance(explicit_ft_raw, (list, tuple)) and explicit_ft_raw:
        explicit_ft = str(explicit_ft_raw[0]).strip().upper()
    elif isinstance(explicit_ft_raw, str) and explicit_ft_raw.strip():
        explicit_ft = explicit_ft_raw.strip().upper()
    else:
        explicit_ft = None

    preset_ft = _infer_material_from_preset_name(filament_preset)
    default_ft = "ASA" if (intent == "high_temp_engineering" and filament_preset is None) else ("TPU" if intent == "flexible_tpu" else "PLA")
    effective_material = explicit_ft or preset_ft or default_ft

    if not thermal.is_enclosed and requires_enclosed_chamber(effective_material):
        raise SlicerPipelineError(
            "OPEN_FRAME_ENCLOSURE_REQUIRED",
            f"{printer_spec.canonical_name} ({printer_spec.model_id}) is an open-frame printer without an enclosed chamber "
            f"and cannot safely print {effective_material} (high warping/delamination & thermal risk). "
            "Select an enclosed Bambu Lab printer (P2S, P1S, X1C, X1E, H2S, H2D) or print with PETG/PLA/TPU.",
        )

    # Validate explicit user thermal overrides against printer hardware limits
    for uk, uv in overrides_in.items():
        if uv is None:
            continue
        if uk in _BED_TEMP_OVERRIDE_KEYS:
            for req_bed_c in _extract_numeric_temps(uv, uk):
                if req_bed_c < 0.0 or req_bed_c > float(thermal.max_bed_temp_c):
                    raise SlicerPipelineError(
                        "BED_TEMP_EXCEEDS_PRINTER_LIMIT",
                        f"Requested bed temperature {req_bed_c:g}C in {uk!r} exceeds "
                        f"{printer_spec.canonical_name} ({printer_spec.model_id}) limit of {thermal.max_bed_temp_c}C.",
                    )
        elif uk in _NOZZLE_TEMP_OVERRIDE_KEYS:
            for req_noz_c in _extract_numeric_temps(uv, uk):
                if req_noz_c < 0.0 or req_noz_c > float(thermal.max_nozzle_temp_c):
                    raise SlicerPipelineError(
                        "NOZZLE_TEMP_EXCEEDS_PRINTER_LIMIT",
                        f"Requested nozzle temperature {req_noz_c:g}C in {uk!r} exceeds "
                        f"{printer_spec.canonical_name} ({printer_spec.model_id}) limit of {thermal.max_nozzle_temp_c}C.",
                    )

    machine_preset = printer_spec.default_machine_preset
    if abs(eff_nozzle - 0.4) > 0.01 and machine_preset.lower().endswith(" 0.4 nozzle"):
        machine_preset = machine_preset[: -len(" 0.4 nozzle")] + f" {eff_nozzle:g} nozzle"
    process_preset = printer_spec.default_process_preset
    base_filament = (
        filament_preset.strip()
        if (isinstance(filament_preset, str) and filament_preset.strip())
        else printer_spec.default_filament_preset
    )
    bed_type = str(overrides_in.get("curr_bed_type") or overrides_in.get("bed_type") or printer_spec.default_bed_type)

    proc_ov: dict[str, Any] = {}
    fil_ov: dict[str, Any] = {}
    warnings: list[str] = []

    is_p2s = printer_spec.model_id == "N7"

    if intent == "draft":
        if is_p2s:
            process_preset = "0.28mm Extra Draft @BBL P2S"
        proc_ov.update(
            {
                "layer_height": "0.28",
                "initial_layer_print_height": "0.28",
                "wall_loops": "2",
                "top_shell_layers": "3",
                "bottom_shell_layers": "3",
                "sparse_infill_density": "10%",
                "sparse_infill_pattern": "grid",
            }
        )
    elif intent == "standard":
        proc_ov.update(
            {
                "layer_height": "0.2",
                "wall_loops": "3",
                "top_shell_layers": "5",
                "bottom_shell_layers": "4",
                "sparse_infill_density": "15%",
                "sparse_infill_pattern": "gyroid",
            }
        )
    elif intent == "structural":
        if is_p2s:
            process_preset = "0.20mm Strength @BBL P2S"
        proc_ov.update(
            {
                "layer_height": "0.2",
                "wall_loops": "5",
                "top_shell_layers": "6",
                "bottom_shell_layers": "5",
                "sparse_infill_density": "38%",
                "sparse_infill_pattern": "gyroid",
                "support_type": "normal(auto)",
            }
        )
    elif intent == "fine_detail":
        if is_p2s:
            process_preset = "0.12mm Fine @BBL P2S"
        proc_ov.update(
            {
                "layer_height": "0.12",
                "initial_layer_print_height": "0.16",
                "wall_loops": "3",
                "top_shell_layers": "6",
                "bottom_shell_layers": "5",
                "sparse_infill_density": "18%",
                "sparse_infill_pattern": "gyroid",
                "wall_generator": "arachne",
                "outer_wall_speed": "80",
                "support_type": "tree(auto)",
            }
        )
    elif intent == "flexible_tpu":
        if filament_preset is None:
            base_filament = "Bambu TPU 95A @BBL P2S"
        proc_ov.update(
            {
                "layer_height": "0.2",
                "wall_loops": "3",
                "top_shell_layers": "5",
                "bottom_shell_layers": "4",
                "sparse_infill_density": "15%",
                "sparse_infill_pattern": "gyroid",
                "support_top_z_distance": "0.28",
            }
        )
        safe_tpu_bed = min(40, thermal.max_bed_temp_c)
        fil_ov.update(
            {
                "filament_type": "TPU",
                "filament_max_volumetric_speed": "3.5",
                "nozzle_temperature": "230",
                "nozzle_temperature_initial_layer": "230",
                "textured_plate_temp": str(safe_tpu_bed),
                "textured_plate_temp_initial_layer": str(safe_tpu_bed),
                "hot_plate_temp": str(safe_tpu_bed),
                "hot_plate_temp_initial_layer": str(safe_tpu_bed),
            }
        )
        warnings.append(
            "TPU 95A AMS CAUTION: Standard Bambu AMS units should NOT feed soft TPU 95A; "
            "use the external spool holder (use_ams=False) unless printing Bambu TPU for AMS."
        )
    elif intent == "high_temp_engineering":
        proc_ov.update(
            {
                "layer_height": "0.2",
                "wall_loops": "4",
                "top_shell_layers": "5",
                "bottom_shell_layers": "5",
                "sparse_infill_density": "25%",
                "sparse_infill_pattern": "gyroid",
                "brim_type": "outer_only",
                "brim_width": "8",
            }
        )
        if thermal.is_enclosed:
            if filament_preset is None:
                base_filament = "Bambu ASA @BBL P2S"
            safe_ht_bed = min(95, thermal.max_bed_temp_c)
            fil_ov.update(
                {
                    "filament_type": effective_material,
                    "nozzle_temperature": "260",
                    "nozzle_temperature_initial_layer": "260",
                    "textured_plate_temp": str(safe_ht_bed),
                    "textured_plate_temp_initial_layer": str(safe_ht_bed),
                    "hot_plate_temp": str(safe_ht_bed),
                    "hot_plate_temp_initial_layer": str(safe_ht_bed),
                }
            )
            warnings.append(
                "HIGH-TEMP ENGINEERING (ASA/ABS): Keep chamber door closed during printing and allow slow cooldown to prevent warping."
            )
        else:
            # Open-frame printer explicitly configured with an open-frame-allowed material (e.g. PETG)
            safe_of_bed = min(70, thermal.max_bed_temp_c)
            of_noz = "245" if effective_material == "PETG" else "220"
            fil_ov.update(
                {
                    "filament_type": effective_material,
                    "nozzle_temperature": of_noz,
                    "nozzle_temperature_initial_layer": of_noz,
                    "textured_plate_temp": str(safe_of_bed),
                    "textured_plate_temp_initial_layer": str(safe_of_bed),
                    "hot_plate_temp": str(safe_of_bed),
                    "hot_plate_temp_initial_layer": str(safe_of_bed),
                }
            )
            warnings.append(
                f"OPEN-FRAME ENGINEERING ({effective_material}): Avoid ambient room drafts around {printer_spec.canonical_name} during printing."
            )
    elif intent == "watertight_container":
        if is_p2s:
            process_preset = "0.16mm Optimal @BBL P2S"
        proc_ov.update(
            {
                "layer_height": "0.16",
                "wall_loops": "4",
                "top_shell_layers": "6",
                "bottom_shell_layers": "6",
                "sparse_infill_density": "20%",
                "sparse_infill_pattern": "gyroid",
                "seam_position": "random",
            }
        )
    elif intent == "multi_color_batch":
        proc_ov.update(
            {
                "layer_height": "0.2",
                "wall_loops": "3",
                "sparse_infill_density": "15%",
                "sparse_infill_pattern": "gyroid",
                "enable_prime_tower": "1",
            }
        )

    # Scale intent baseline layer height & line widths when nozzle != 0.4 mm (before explicit user overrides)
    if abs(eff_nozzle - 0.4) > 0.01:
        base_lh = float(proc_ov.get("layer_height", "0.2"))
        scaled_lh = _scale_layer_height_str(base_lh, eff_nozzle)
        proc_ov["layer_height"] = scaled_lh
        if "initial_layer_print_height" in proc_ov:
            proc_ov["initial_layer_print_height"] = _scale_layer_height_str(
                float(proc_ov["initial_layer_print_height"]),
                eff_nozzle,
            )
        else:
            init_lh = max(float(scaled_lh), round(0.50 * eff_nozzle, 2))
            init_lh = min(round(0.70 * eff_nozzle, 2), init_lh)
            proc_ov["initial_layer_print_height"] = f"{init_lh:.2f}".rstrip("0").rstrip(".")

        outer_lw = f"{round(eff_nozzle * 1.05, 2):.2f}".rstrip("0").rstrip(".")
        inner_lw = f"{round(eff_nozzle * 1.125, 2):.2f}".rstrip("0").rstrip(".")
        init_lw = f"{round(eff_nozzle * 1.25, 2):.2f}".rstrip("0").rstrip(".")
        proc_ov["line_width"] = outer_lw
        proc_ov["outer_wall_line_width"] = outer_lw
        proc_ov["inner_wall_line_width"] = inner_lw
        proc_ov["initial_layer_line_width"] = init_lw

    # Geometry-driven automatic upgrades from M2 10-point PrintabilityReport
    if printability.recommended_arachne:
        proc_ov.setdefault("wall_generator", "arachne")

    if printability.recommended_brim and proc_ov.get("brim_type") in (None, "no_brim"):
        proc_ov["brim_type"] = "outer_only"
        proc_ov["brim_width"] = "5"

    # Dual-angle support rule: Bambu horizontal threshold = 90 - theta_vert (clamped to [20, 45])
    horiz_angle = max(20, min(45, int(round(90.0 - float(printability.max_overhang_vert_deg or 60.0)))))
    if printability.recommended_supports:
        proc_ov["enable_support"] = "1"
        proc_ov["support_threshold_angle"] = str(horiz_angle)

    # Determine slot count from filament_colors, multi_color_batch, and detected 3MF extruders
    default_palette = ["#00AE42", "#FFFFFF", "#202020", "#2563EB", "#F59E0B", "#EF4444", "#8B5CF6", "#14B8A6"]
    cleaned_colors: list[str] = []
    for c in (filament_colors or []):
        if isinstance(c, str) and c.strip():
            cs = c.strip()
            if not cs.startswith("#"):
                cs = "#" + cs
            cleaned_colors.append(cs.upper())

    slot_count = max(
        1,
        len(cleaned_colors),
        detected_extruder_count,
        2 if (intent == "multi_color_batch" and len(cleaned_colors) == 0 and detected_extruder_count < 2) else 1,
    )
    while len(cleaned_colors) < slot_count:
        cleaned_colors.append(default_palette[len(cleaned_colors) % len(default_palette)])
    cleaned_colors = cleaned_colors[:slot_count]

    if slot_count > 1:
        proc_ov.setdefault("enable_prime_tower", "1")

    # Apply explicit user overrides last (highest priority)
    filament_keys = {
        "filament_type",
        "filament_density",
        "filament_colour",
        "nozzle_temperature",
        "nozzle_temperature_initial_layer",
        "textured_plate_temp",
        "textured_plate_temp_initial_layer",
        "hot_plate_temp",
        "hot_plate_temp_initial_layer",
        "cool_plate_temp",
        "cool_plate_temp_initial_layer",
        "eng_plate_temp",
        "eng_plate_temp_initial_layer",
        "filament_max_volumetric_speed",
    }
    for uk, uv in overrides_in.items():
        if uk in ("curr_bed_type", "bed_type", "nozzle_diameter", "nozzle_diameter_mm"):
            continue
        if uk in filament_keys:
            fil_ov[uk] = uv
            if uk == "textured_plate_temp" and "textured_plate_temp_initial_layer" not in overrides_in:
                fil_ov["textured_plate_temp_initial_layer"] = uv
            elif uk == "hot_plate_temp" and "hot_plate_temp_initial_layer" not in overrides_in:
                fil_ov["hot_plate_temp_initial_layer"] = uv
            elif uk == "nozzle_temperature" and "nozzle_temperature_initial_layer" not in overrides_in:
                fil_ov["nozzle_temperature_initial_layer"] = uv
        else:
            proc_ov[uk] = uv
            if uk == "enable_support" and uv in (True, 1, "1", "true") and "support_threshold_angle" not in overrides_in:
                proc_ov.setdefault("support_threshold_angle", str(horiz_angle))

    return IntentSlicingPlan(
        part_intent=intent,
        machine_preset=machine_preset,
        process_preset=process_preset,
        filament_presets=[base_filament] * slot_count,
        filament_colors=cleaned_colors,
        bed_type=bed_type,
        nozzle_diameter_mm=eff_nozzle,
        process_overrides=proc_ov,
        filament_overrides=fil_ov,
        warnings=warnings,
    )
