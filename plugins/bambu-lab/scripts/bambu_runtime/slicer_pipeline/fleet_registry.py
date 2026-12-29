"""Authoritative Bambu Lab printer fleet registry (Bambu Lab P2S N7 default + 8 fleet peers)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

try:
    from ..models import MODEL_NAME_TO_ID, PrinterModelSpec
except ModuleNotFoundError:  # pragma: no cover - pure-stdlib cold-start fallback when pydantic is absent
    MODEL_NAME_TO_ID = {
        "bambu lab p2s": "N7",
        "p2s": "N7",
        "n7": "N7",
        "bambu lab x1 carbon": "BL-P001",
        "bambu lab x1c": "BL-P001",
        "x1 carbon": "BL-P001",
        "x1c": "BL-P001",
        "bl-p001": "BL-P001",
        "bambu lab x1": "BL-P002",
        "x1": "BL-P002",
        "bl-p002": "BL-P002",
        "bambu lab x1e": "C13",
        "x1e": "C13",
        "c13": "C13",
        "bambu lab p1s": "C12",
        "p1s": "C12",
        "c12": "C12",
        "bambu lab p1p": "C11",
        "p1p": "C11",
        "c11": "C11",
        "bambu lab a1": "N2S",
        "a1": "N2S",
        "n2s": "N2S",
        "bambu lab a1 mini": "N1",
        "a1 mini": "N1",
        "a1mini": "N1",
        "n1": "N1",
        "bambu lab h2s": "O1S",
        "h2s": "O1S",
        "o1s": "O1S",
        "bambu lab h2d": "O1D",
        "bambu lab h2d pro": "O1D",
        "h2d": "O1D",
        "h2d pro": "O1D",
        "o1d": "O1D",
    }

    @dataclass
    class PrinterModelSpec:  # type: ignore[no-redef]
        """Pure-stdlib fallback PrinterModelSpec when pydantic is unavailable."""

        model_id: str
        canonical_name: str
        default_machine_preset: str
        default_process_preset: str
        default_filament_preset: str
        build_volume_mm: tuple[float, float, float] = (256.0, 256.0, 256.0)
        bed_exclude_zones_mm: list[tuple[float, float, float, float]] = field(default_factory=list)
        supported_nozzles_mm: list[float] = field(default_factory=lambda: [0.2, 0.4, 0.6, 0.8])
        default_bed_type: str = "Textured PEI Plate"
        unsupported_bed_types: list[str] = field(default_factory=list)
        project_file_url_scheme: str = "ftp"
        camera_protocol: str = "rtsps_322"
        uses_ams_mapping2: bool = True
        uses_integer_cali_flags: bool = True

        def to_dict(self) -> dict[str, Any]:
            raw = asdict(self)
            raw["build_volume_mm"] = list(self.build_volume_mm)
            raw["bed_exclude_zones_mm"] = [list(z) for z in self.bed_exclude_zones_mm]
            return raw

        def to_json(self, indent: int | None = 2) -> str:
            return json.dumps(self.to_dict(), indent=indent)


@dataclass(frozen=True)
class ModelThermalSpec:
    """Hardware enclosure and maximum thermal limits for a Bambu Lab printer model."""

    model_id: str
    max_bed_temp_c: int
    max_nozzle_temp_c: int
    is_enclosed: bool
    has_active_chamber_heater: bool = False


ENCLOSURE_REQUIRED_FILAMENT_TYPES: frozenset[str] = frozenset(
    {
        "ASA",
        "ABS",
        "ABS-GF",
        "ASA-CF",
        "ASA-AERO",
        "PC",
        "PC-CF",
        "PA",
        "PA-CF",
        "PA-GF",
        "PAHT-CF",
        "PA6-CF",
        "PA6-GF",
        "PA12-CF",
        "PET-CF",
        "PPA-CF",
        "PPS-CF",
    }
)


FLEET_THERMAL_SPECS: dict[str, ModelThermalSpec] = {
    "N7": ModelThermalSpec("N7", max_bed_temp_c=110, max_nozzle_temp_c=300, is_enclosed=True, has_active_chamber_heater=False),
    "BL-P001": ModelThermalSpec("BL-P001", max_bed_temp_c=110, max_nozzle_temp_c=300, is_enclosed=True, has_active_chamber_heater=False),
    "BL-P002": ModelThermalSpec("BL-P002", max_bed_temp_c=110, max_nozzle_temp_c=300, is_enclosed=True, has_active_chamber_heater=False),
    "C13": ModelThermalSpec("C13", max_bed_temp_c=120, max_nozzle_temp_c=320, is_enclosed=True, has_active_chamber_heater=True),
    "C12": ModelThermalSpec("C12", max_bed_temp_c=100, max_nozzle_temp_c=300, is_enclosed=True, has_active_chamber_heater=False),
    "C11": ModelThermalSpec("C11", max_bed_temp_c=100, max_nozzle_temp_c=300, is_enclosed=False, has_active_chamber_heater=False),
    "N2S": ModelThermalSpec("N2S", max_bed_temp_c=100, max_nozzle_temp_c=300, is_enclosed=False, has_active_chamber_heater=False),
    "N1": ModelThermalSpec("N1", max_bed_temp_c=80, max_nozzle_temp_c=300, is_enclosed=False, has_active_chamber_heater=False),
    "O1S": ModelThermalSpec("O1S", max_bed_temp_c=120, max_nozzle_temp_c=320, is_enclosed=True, has_active_chamber_heater=True),
    "O1D": ModelThermalSpec("O1D", max_bed_temp_c=120, max_nozzle_temp_c=320, is_enclosed=True, has_active_chamber_heater=True),
}


FLEET_MODEL_SPECS: dict[str, PrinterModelSpec] = {
    "N7": PrinterModelSpec(
        model_id="N7",
        canonical_name="Bambu Lab P2S",
        default_machine_preset="Bambu Lab P2S 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL P2S",
        default_filament_preset="Bambu PLA Basic @BBL P2S",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=["Cool Plate", "3D Effect Plate"],
        project_file_url_scheme="ftp",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=True,
        uses_integer_cali_flags=True,
    ),
    "BL-P001": PrinterModelSpec(
        model_id="BL-P001",
        canonical_name="Bambu Lab X1 Carbon",
        default_machine_preset="Bambu Lab X1 Carbon 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL X1C",
        default_filament_preset="Bambu PLA Basic @BBL X1C",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[(0.0, 0.0, 18.0, 28.0)],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "BL-P002": PrinterModelSpec(
        model_id="BL-P002",
        canonical_name="Bambu Lab X1",
        default_machine_preset="Bambu Lab X1 Carbon 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL X1C",
        default_filament_preset="Bambu PLA Basic @BBL X1C",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[(0.0, 0.0, 18.0, 28.0)],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "C13": PrinterModelSpec(
        model_id="C13",
        canonical_name="Bambu Lab X1E",
        default_machine_preset="Bambu Lab X1E 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL X1E",
        default_filament_preset="Bambu PLA Basic @BBL X1E",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[(0.0, 0.0, 18.0, 28.0)],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "C12": PrinterModelSpec(
        model_id="C12",
        canonical_name="Bambu Lab P1S",
        default_machine_preset="Bambu Lab P1S 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL P1S",
        default_filament_preset="Bambu PLA Basic @BBL P1S",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[(0.0, 0.0, 18.0, 28.0)],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="tls_6000",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "C11": PrinterModelSpec(
        model_id="C11",
        canonical_name="Bambu Lab P1P",
        default_machine_preset="Bambu Lab P1P 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL P1P",
        default_filament_preset="Bambu PLA Basic @BBL P1P",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[(0.0, 0.0, 18.0, 28.0)],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="tls_6000",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "N2S": PrinterModelSpec(
        model_id="N2S",
        canonical_name="Bambu Lab A1",
        default_machine_preset="Bambu Lab A1 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL A1",
        default_filament_preset="Bambu PLA Basic @BBL A1",
        build_volume_mm=(256.0, 256.0, 256.0),
        bed_exclude_zones_mm=[],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="tls_6000",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "N1": PrinterModelSpec(
        model_id="N1",
        canonical_name="Bambu Lab A1 Mini",
        default_machine_preset="Bambu Lab A1 mini 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL A1M",
        default_filament_preset="Bambu PLA Basic @BBL A1M",
        build_volume_mm=(180.0, 180.0, 180.0),
        bed_exclude_zones_mm=[],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="sdcard",
        camera_protocol="tls_6000",
        uses_ams_mapping2=False,
        uses_integer_cali_flags=False,
    ),
    "O1S": PrinterModelSpec(
        model_id="O1S",
        canonical_name="Bambu Lab H2S",
        default_machine_preset="Bambu Lab H2S 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL H2S",
        default_filament_preset="Bambu PLA Basic @BBL H2S",
        build_volume_mm=(340.0, 320.0, 340.0),
        bed_exclude_zones_mm=[],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="ftp",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=True,
        uses_integer_cali_flags=True,
    ),
    "O1D": PrinterModelSpec(
        model_id="O1D",
        canonical_name="Bambu Lab H2D",
        default_machine_preset="Bambu Lab H2D 0.4 nozzle",
        default_process_preset="0.20mm Standard @BBL H2D",
        default_filament_preset="Bambu PLA Basic @BBL H2D",
        build_volume_mm=(350.0, 320.0, 325.0),
        bed_exclude_zones_mm=[],
        supported_nozzles_mm=[0.2, 0.4, 0.6, 0.8],
        default_bed_type="Textured PEI Plate",
        unsupported_bed_types=[],
        project_file_url_scheme="ftp",
        camera_protocol="rtsps_322",
        uses_ams_mapping2=True,
        uses_integer_cali_flags=True,
    ),
}

PRIMARY_FLEET_ORDER: tuple[str, ...] = (
    "N7",
    "BL-P001",
    "C13",
    "C12",
    "C11",
    "N2S",
    "N1",
    "O1S",
    "O1D",
)


def list_fleet_specs() -> list[PrinterModelSpec]:
    """Return all 9 primary supported Bambu Lab printer model specs in canonical order."""
    return [FLEET_MODEL_SPECS[mid] for mid in PRIMARY_FLEET_ORDER]


def resolve_printer_model_spec(printer_model: str) -> PrinterModelSpec:
    """Resolve `printer_model` (canonical name, short alias, or model_id) or raise ValueError if unknown."""
    if not isinstance(printer_model, str) or not printer_model.strip():
        raise ValueError("printer_model must be a non-empty string")
    raw = printer_model.strip()
    key = raw.lower()
    # Allow nozzle suffix such as "Bambu Lab P2S 0.4 nozzle"
    for suffix in (" 0.2 nozzle", " 0.4 nozzle", " 0.6 nozzle", " 0.8 nozzle"):
        if key.endswith(suffix):
            key = key[: -len(suffix)].strip()
            break
    if key in MODEL_NAME_TO_ID:
        return FLEET_MODEL_SPECS[MODEL_NAME_TO_ID[key]]
    upper = raw.upper()
    if upper in FLEET_MODEL_SPECS:
        return FLEET_MODEL_SPECS[upper]
    supported = ", ".join(f"{FLEET_MODEL_SPECS[m].canonical_name} ({m})" for m in PRIMARY_FLEET_ORDER)
    raise ValueError(f"Unsupported printer_model {printer_model!r}. Supported Bambu Lab models: {supported}")


def _resolve_model_id_for_thermal(printer_model_or_spec: str | PrinterModelSpec) -> str:
    if hasattr(printer_model_or_spec, "model_id") and not isinstance(printer_model_or_spec, str):
        mid = str(getattr(printer_model_or_spec, "model_id", "")).strip().upper()
        if mid in FLEET_THERMAL_SPECS:
            return mid
    spec = resolve_printer_model_spec(str(printer_model_or_spec))
    return spec.model_id


def get_model_thermal_limits(printer_model_or_spec: str | PrinterModelSpec) -> ModelThermalSpec:
    """Return authoritative `ModelThermalSpec` (`max_bed_temp_c`, `max_nozzle_temp_c`, `is_enclosed`) for a printer."""
    mid = _resolve_model_id_for_thermal(printer_model_or_spec)
    return FLEET_THERMAL_SPECS[mid]


def is_printer_enclosed(printer_model_or_spec: str | PrinterModelSpec) -> bool:
    """Return True if the printer model has an enclosed build chamber."""
    return get_model_thermal_limits(printer_model_or_spec).is_enclosed


def get_max_bed_temp_c(printer_model_or_spec: str | PrinterModelSpec) -> int:
    """Return the hardware maximum heated bed temperature (°C) for the printer model."""
    return get_model_thermal_limits(printer_model_or_spec).max_bed_temp_c


def requires_enclosed_chamber(filament_type: str) -> bool:
    """Return True if `filament_type` requires an enclosed build chamber (ASA, ABS, PC, PA/Nylon, PPA, PPS)."""
    ft = (filament_type or "").strip().upper()
    if not ft:
        return False
    if ft in ENCLOSURE_REQUIRED_FILAMENT_TYPES or ft in {"PA6", "PA12", "PAHT", "NYLON", "PPA", "PPS"}:
        return True
    if ft.startswith(("ASA", "ABS", "PC-", "PC ", "PA-", "PA ", "PA6", "PA12", "PAHT", "PPA", "PPS")):
        return True
    return False
