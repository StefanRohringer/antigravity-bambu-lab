"""10-point `.gcode.3mf` forensic validator, Bambu Studio `02.08` workarounds, and `auto_slice_and_audit`."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image

from ..cad_pipeline.errors import CadPipelineError
from ..cad_pipeline.mesh_io import (
    assert_xml_no_doctype_or_entity,
    is_unsafe_zip_member_path,
    looks_like_xml_bytes,
    read_3mf_parts,
    sanitize_bambu_xml_text,
    validate_and_slugify_part_name,
)
from ..cad_pipeline.visual_qa import render_plate_thumbnail_512
from ..env_bootstrap import _clean_path_value, _is_executable_file, discover_binaries, resolve_plugin_paths
from ..models import (
    DEFAULT_PRINTER_MODEL,
    FORENSIC_3MF_CHECK_IDS,
    FilamentSlotRequirement,
    ForensicSliceReceipt,
    PrinterModelSpec,
    SliceAuditResult,
)
from .cli_slicer import (
    FILAMENT_CROSS_SECTION_CM3_PER_M,
    _first_float,
    _first_int,
    _first_str,
    run_builtin_planar_slicer,
    run_external_slicer_cli,
)
from .errors import SlicerPipelineError
from .fleet_registry import get_model_thermal_limits, requires_enclosed_chamber, resolve_printer_model_spec
from .intent_heuristics import build_intent_slicing_plan
from .profile_flattener import (
    BblProfileIndex,
    adapt_flattened_profiles_for_nozzle,
    apply_stringified_overrides,
    get_bundled_bbl_profiles_dir,
    validate_bed_type_for_printer,
)

_NOZZLE_TEMP_CMD_RE = re.compile(r"^\s*M10[49]\b[^;\n]*?\bS([0-9]+(?:\.[0-9]+)?)", re.MULTILINE)
_BED_TEMP_CMD_RE = re.compile(r"^\s*M1[49]0\b[^;\n]*?\bS([0-9]+(?:\.[0-9]+)?)", re.MULTILINE)
_MAX_Z_HEADER_RE = re.compile(r";\s*max_z_height\s*:\s*([0-9]+(?:\.[0-9]*)?|\.[0-9]+)", re.IGNORECASE)
_EXTRUSION_MOVE_RE = re.compile(
    r"^\s*G0?[123]\b[^;\n]*?(?<![A-Za-z0-9_.])E\s*([+]?(?:\d+(?:\.\d*)?|\.\d+))",
    re.MULTILINE | re.IGNORECASE,
)
_GCODE_CMD_RE = re.compile(r"^([GM]\d+(?:\.\d+)?)\b", re.IGNORECASE)
_GCODE_XYZE_ARG_RE = re.compile(r"(?<![A-Za-z0-9_.])([XYZE])\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))", re.IGNORECASE)
_PRINTER_MODEL_NOZZLE_SUFFIX_RE = re.compile(r"\s+(0\.[2468])\s+nozzle$", re.IGNORECASE)


def _assert_slicer_xml_safe(payload: bytes | str, *, source_name: str) -> None:
    try:
        assert_xml_no_doctype_or_entity(payload, source_name=source_name)
    except CadPipelineError as exc:
        raise SlicerPipelineError("UNSAFE_XML_ENTITY", exc.message) from exc


def _rewrite_zip_entries(zip_path: Path, replacements: dict[str, bytes]) -> None:
    """Atomically replace or insert archive entries inside `zip_path`, stripping any unsafe ZipSlip paths."""
    for rep_key in replacements:
        if is_unsafe_zip_member_path(rep_key):
            raise SlicerPipelineError("UNSAFE_ZIP_MEMBER_PATH", f"Refusing to write unsafe ZIP member path {rep_key!r}.")
    with zipfile.ZipFile(zip_path, "r") as zin:
        existing = {
            name: zin.read(name)
            for name in zin.namelist()
            if not is_unsafe_zip_member_path(name)
        }
    existing.update(replacements)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for arcname, data in existing.items():
            zout.writestr(arcname, data)
    zip_path.write_bytes(buf.getvalue())


def _has_active_layer_markers(gcode_text: str) -> bool:
    """Return True if `gcode_text` has `; CHANGE_LAYER` / `; LAYER_CHANGE` markers outside header/config blocks."""
    in_header = False
    in_config = False
    for raw_line in gcode_text.splitlines():
        s = raw_line.strip()
        if not s.startswith(";"):
            continue
        cup = s[1:].strip().upper()
        if cup.startswith("HEADER_BLOCK_START"):
            in_header = True
            continue
        if cup.startswith("HEADER_BLOCK_END"):
            in_header = False
            continue
        if cup.startswith("CONFIG_BLOCK_START"):
            in_config = True
            continue
        if cup.startswith("CONFIG_BLOCK_END"):
            in_config = False
            continue
        if in_header or in_config:
            continue
        if cup in ("CHANGE_LAYER", "LAYER_CHANGE") or cup.startswith(("CHANGE_LAYER ", "LAYER_CHANGE ")):
            return True
    return False


def _extract_print_extrusion_nozzle_temps(gcode_text: str, *, default_nozzle_c: float = 0.0) -> list[float]:
    """Track active `M104`/`M109` hotend setpoints at actual print-layer extrusion moves (excluding service macros)."""
    has_layer_markers = _has_active_layer_markers(gcode_text)
    in_header = False
    in_config = False
    saw_first_layer = not has_layer_markers
    in_end_gcode = False
    current_feature_is_custom = False

    abs_e = False
    cur_e = 0.0
    cur_nozzle_c = float(default_nozzle_c)
    recorded: list[float] = []
    seen_vals: set[float] = set()

    for raw_line in gcode_text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith(";"):
            cbody = s[1:].strip()
            cup = cbody.upper()
            if cup.startswith("HEADER_BLOCK_START"):
                in_header = True
            elif cup.startswith("HEADER_BLOCK_END"):
                in_header = False
            elif cup.startswith("CONFIG_BLOCK_START"):
                in_config = True
            elif cup.startswith("CONFIG_BLOCK_END"):
                in_config = False
            elif not (in_header or in_config):
                if cup in ("CHANGE_LAYER", "LAYER_CHANGE") or cup.startswith(("CHANGE_LAYER ", "LAYER_CHANGE ")):
                    saw_first_layer = True
                    current_feature_is_custom = False
                elif cup.startswith(("MACHINE_END_GCODE", "EXECUTABLE_BLOCK_END")) or "MACHINE: END" in cup:
                    in_end_gcode = True
                    current_feature_is_custom = True
                elif cup.startswith("TYPE:"):
                    current_feature_is_custom = cbody[5:].strip().lower() == "custom"
            continue

        code = s.split(";", 1)[0].strip()
        if not code:
            continue
        m_noz = _NOZZLE_TEMP_CMD_RE.match(code)
        if m_noz:
            cur_nozzle_c = float(m_noz.group(1))
            continue

        cmd_m = _GCODE_CMD_RE.match(code)
        if not cmd_m:
            continue
        cmd = cmd_m.group(1).upper()
        rest = code[cmd_m.end() :]
        if cmd == "M82":
            abs_e = True
            continue
        if cmd == "M83":
            abs_e = False
            continue
        if cmd == "G92":
            for m_arg in _GCODE_XYZE_ARG_RE.finditer(rest):
                if m_arg.group(1).upper() == "E":
                    cur_e = float(m_arg.group(2))
            continue
        if cmd in ("G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"):
            is_service_macro = bool(has_layer_markers and (not saw_first_layer or in_end_gcode or current_feature_is_custom))
            for m_arg in _GCODE_XYZE_ARG_RE.finditer(rest):
                if m_arg.group(1).upper() == "E":
                    cmd_e = float(m_arg.group(2))
                    is_pos_e = (cmd_e > cur_e + 1e-6) if abs_e else (cmd_e > 1e-6)
                    cur_e = cmd_e if abs_e else (cur_e + cmd_e)
                    if is_pos_e and not is_service_macro and cur_nozzle_c > 0.0:
                        rounded = round(cur_nozzle_c, 2)
                        if rounded not in seen_vals:
                            seen_vals.add(rounded)
                            recorded.append(cur_nozzle_c)
    return recorded


def _scan_gcode_xyz_bounds(
    gcode_text: str,
    *,
    bed_w: float,
    bed_d: float,
    bed_h: float,
    xy_margin_mm: float = 5.0,
) -> tuple[bool, float, float, bool, str | None]:
    """Scan G-code motion lines (`G0`..`G3`) tracking `G90`/`G91`, `G28`, `G92`, and `M82`/`M83` against bed & service-zone bounds."""
    has_layer_markers = _has_active_layer_markers(gcode_text)
    in_header = False
    in_config = False
    saw_first_layer = not has_layer_markers
    in_end_gcode = False
    current_feature_is_custom = False

    abs_xyz = True
    abs_e = False
    cur_x = 0.0
    cur_y = 0.0
    cur_z = 0.0
    cur_e = 0.0
    travel_max_z = 0.0
    extrusion_max_z = 0.0
    has_z_move = False

    print_min_x, print_max_x = -xy_margin_mm, bed_w + xy_margin_mm
    print_min_y, print_max_y = -xy_margin_mm, bed_d + xy_margin_mm
    # Bambu hardware service-zone bounds for start/end/filament-change/timelapse macros:
    # A1 left wiper (X=-48.5mm), X1/P1/P2S/H2 rear poop chute & cutter (Y=265..280mm), rear nozzle-wipe recess (Z=-3.5mm)
    svc_min_x, svc_max_x = -60.0, bed_w + 35.0
    svc_min_y, svc_max_y = -35.0, bed_d + 40.0
    svc_min_z, svc_max_z = -6.0, bed_h + 15.0

    for line_no, raw_line in enumerate(gcode_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith(";"):
            cbody = stripped[1:].strip()
            cup = cbody.upper()
            if cup.startswith("HEADER_BLOCK_START"):
                in_header = True
            elif cup.startswith("HEADER_BLOCK_END"):
                in_header = False
            elif cup.startswith("CONFIG_BLOCK_START"):
                in_config = True
            elif cup.startswith("CONFIG_BLOCK_END"):
                in_config = False
            elif not (in_header or in_config):
                if cup in ("CHANGE_LAYER", "LAYER_CHANGE") or cup.startswith(("CHANGE_LAYER ", "LAYER_CHANGE ")):
                    saw_first_layer = True
                    current_feature_is_custom = False
                elif cup.startswith(("MACHINE_END_GCODE", "EXECUTABLE_BLOCK_END")) or "MACHINE: END" in cup:
                    in_end_gcode = True
                    current_feature_is_custom = True
                elif cup.startswith("TYPE:"):
                    current_feature_is_custom = cbody[5:].strip().lower() == "custom"
            continue

        code = stripped.split(";", 1)[0].strip()
        if not code:
            continue
        cmd_m = _GCODE_CMD_RE.match(code)
        if not cmd_m:
            continue
        cmd = cmd_m.group(1).upper()
        rest = code[cmd_m.end() :]

        if cmd == "G90":
            abs_xyz = True
            continue
        if cmd == "G91":
            abs_xyz = False
            continue
        if cmd == "M82":
            abs_e = True
            continue
        if cmd == "M83":
            abs_e = False
            continue
        if cmd == "G28":
            has_x = bool(re.search(r"(?<![A-Za-z])X", rest, re.IGNORECASE))
            has_y = bool(re.search(r"(?<![A-Za-z])Y", rest, re.IGNORECASE))
            has_z = bool(re.search(r"(?<![A-Za-z])Z", rest, re.IGNORECASE))
            if not (has_x or has_y or has_z):
                cur_x = cur_y = cur_z = 0.0
            else:
                if has_x:
                    cur_x = 0.0
                if has_y:
                    cur_y = 0.0
                if has_z:
                    cur_z = 0.0
            continue
        if cmd == "G92":
            for m_arg in _GCODE_XYZE_ARG_RE.finditer(rest):
                ax = m_arg.group(1).upper()
                val = float(m_arg.group(2))
                if ax == "X":
                    cur_x = val
                elif ax == "Y":
                    cur_y = val
                elif ax == "Z":
                    cur_z = val
                elif ax == "E":
                    cur_e = val
            continue

        if cmd in ("G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"):
            is_service_macro = bool(has_layer_markers and (not saw_first_layer or in_end_gcode or current_feature_is_custom))
            min_x, max_x = (svc_min_x, svc_max_x) if is_service_macro else (print_min_x, print_max_x)
            min_y, max_y = (svc_min_y, svc_max_y) if is_service_macro else (print_min_y, print_max_y)
            min_z, max_z = (svc_min_z, svc_max_z) if is_service_macro else (-0.5, bed_h + 2.5)

            cmd_x: float | None = None
            cmd_y: float | None = None
            cmd_z: float | None = None
            cmd_e: float | None = None
            for m_arg in _GCODE_XYZE_ARG_RE.finditer(rest):
                ax = m_arg.group(1).upper()
                val = float(m_arg.group(2))
                if ax == "X":
                    cmd_x = val
                elif ax == "Y":
                    cmd_y = val
                elif ax == "Z":
                    cmd_z = val
                elif ax == "E":
                    cmd_e = val

            if cmd_x is not None:
                cur_x = cmd_x if abs_xyz else (cur_x + cmd_x)
                if cur_x < min_x or cur_x > max_x:
                    return (
                        False,
                        travel_max_z,
                        extrusion_max_z,
                        has_z_move,
                        f"G-code line {line_no} ({code!r}) moves X={cur_x:.2f}mm outside [{min_x:.1f}, {max_x:.1f}]mm",
                    )
            if cmd_y is not None:
                cur_y = cmd_y if abs_xyz else (cur_y + cmd_y)
                if cur_y < min_y or cur_y > max_y:
                    return (
                        False,
                        travel_max_z,
                        extrusion_max_z,
                        has_z_move,
                        f"G-code line {line_no} ({code!r}) moves Y={cur_y:.2f}mm outside [{min_y:.1f}, {max_y:.1f}]mm",
                    )
            if cmd_z is not None:
                cur_z = cmd_z if abs_xyz else (cur_z + cmd_z)
                if not is_service_macro:
                    has_z_move = True
                    travel_max_z = max(travel_max_z, cur_z)
                if cur_z < min_z or cur_z > max_z:
                    return (
                        False,
                        travel_max_z,
                        extrusion_max_z,
                        has_z_move,
                        f"G-code line {line_no} ({code!r}) moves Z={cur_z:.2f}mm outside [{min_z:.1f}, {max_z:.1f}]mm",
                    )
            if cmd_e is not None:
                is_pos_e = (cmd_e > cur_e + 1e-6) if abs_e else (cmd_e > 1e-6)
                cur_e = cmd_e if abs_e else (cur_e + cmd_e)
                if is_pos_e and not is_service_macro:
                    extrusion_max_z = max(extrusion_max_z, cur_z)
                    if cur_z > bed_h + 0.5:
                        return (
                            False,
                            travel_max_z,
                            extrusion_max_z,
                            has_z_move,
                            f"G-code line {line_no} ({code!r}) extrudes at Z={cur_z:.2f}mm > bed height {bed_h:.1f}mm",
                        )

    return True, travel_max_z, extrusion_max_z, has_z_move, None


def audit_and_seal_gcode_3mf(
    gcode_3mf_path: Path,
    *,
    printer_spec: PrinterModelSpec,
    part_intent: str,
    slicer_backend_used: str,
    bed_type: str,
    nozzle_diameter_mm: float,
    receipts_dir: Path,
    preview_output_dir: Path,
    plate_index: int = 1,
    expected_process_cfg: dict[str, Any] | None = None,
) -> ForensicSliceReceipt:
    """Run all 10 `FORENSIC_3MF_CHECK_IDS` checks + `02.08` workarounds and persist `ForensicSliceReceipt`."""
    if not gcode_3mf_path.is_file() or not zipfile.is_zipfile(gcode_3mf_path):
        raise SlicerPipelineError("FORENSIC_3MF_AUDIT_FAILED", f"{gcode_3mf_path.name} is not a valid ZIP/.gcode.3mf archive.")

    workarounds: list[str] = []
    zip_rewrites: dict[str, bytes] = {}
    checks_by_id: dict[str, dict[str, Any]] = {}

    required_entries = (
        "Metadata/slice_info.config",
        "Metadata/model_settings.config",
        "Metadata/project_settings.config",
        f"Metadata/plate_{plate_index}.gcode",
        f"Metadata/plate_{plate_index}.gcode.md5",
        "3D/3dmodel.model",
    )

    with zipfile.ZipFile(gcode_3mf_path, "r") as zf:
        bad_zip_member = zf.testzip()
        all_names = zf.namelist()
        unsafe_names = [n for n in all_names if is_unsafe_zip_member_path(n)]
        safe_names = [n for n in all_names if not is_unsafe_zip_member_path(n)]
        safe_namelist = set(safe_names)
        missing_entries = [req for req in required_entries if req not in safe_namelist]
        chk1_ok = (bad_zip_member is None) and (len(missing_entries) == 0)
        checks_by_id["zip_and_required_entries"] = {
            "check_id": "zip_and_required_entries",
            "passed": chk1_ok,
            "message": (
                "All mandatory Bambu .gcode.3mf ZIP entries present and intact."
                if chk1_ok
                else f"Corrupt or incomplete .gcode.3mf (bad_member={bad_zip_member}, missing={missing_entries})."
            ),
        }
        if not chk1_ok:
            raise SlicerPipelineError("FORENSIC_3MF_AUDIT_FAILED", checks_by_id["zip_and_required_entries"]["message"])

        raw_entries = {name: zf.read(name) for name in safe_names}

    # Strip any ZipSlip / unsafe archive member paths from disk immediately before read_3mf_parts & SHA-256 sealing
    if unsafe_names:
        workarounds.append("unsafe_zip_entries_stripped")
        _rewrite_zip_entries(gcode_3mf_path, {})

    # Pre-scan all XML-bearing ZIP entries for `<!DOCTYPE` / `<!ENTITY` before any ElementTree parsing
    for entry_name, entry_bytes in raw_entries.items():
        lower_en = entry_name.lower()
        if lower_en.endswith((".xml", ".rels", ".model", ".amf", ".dae")) or entry_name in (
            "Metadata/model_settings.config",
            "Metadata/slice_info.config",
        ):
            _assert_slicer_xml_safe(entry_bytes, source_name=f"{gcode_3mf_path.name}:{entry_name}")
        elif lower_en.endswith(".config") and looks_like_xml_bytes(entry_bytes):
            _assert_slicer_xml_safe(entry_bytes, source_name=f"{gcode_3mf_path.name}:{entry_name}")

    # Check 2: G-code MD5 tamper/truncation check
    gcode_key = f"Metadata/plate_{plate_index}.gcode"
    md5_key = f"Metadata/plate_{plate_index}.gcode.md5"
    gcode_bytes = raw_entries[gcode_key]
    actual_md5 = hashlib.md5(gcode_bytes).hexdigest().upper()
    declared_md5 = raw_entries[md5_key].decode("ascii", errors="replace").strip().upper()
    chk2_ok = bool(len(declared_md5) == 32 and actual_md5 == declared_md5)
    checks_by_id["gcode_md5_integrity"] = {
        "check_id": "gcode_md5_integrity",
        "passed": chk2_ok,
        "message": (
            f"plate_{plate_index}.gcode MD5 verified ({actual_md5})."
            if chk2_ok
            else f"MD5 mismatch on {gcode_key}: declared={declared_md5!r} != actual={actual_md5!r}."
        ),
    }

    # Check 3: Bambu Studio 02.08 XML double-quote sanitization (`value=""...""`) + DOCTYPE/ENTITY guard
    xml_docs: dict[str, ET.Element] = {}
    chk3_ok = True
    chk3_msg = "Metadata XML files valid."
    for xml_key in ("Metadata/model_settings.config", "Metadata/slice_info.config"):
        _assert_slicer_xml_safe(raw_entries[xml_key], source_name=f"{gcode_3mf_path.name}:{xml_key}")
        raw_xml = raw_entries[xml_key].decode("utf-8", errors="replace")
        clean_xml, fixed_quotes = sanitize_bambu_xml_text(raw_xml)
        _assert_slicer_xml_safe(clean_xml, source_name=f"{gcode_3mf_path.name}:{xml_key}")
        if fixed_quotes:
            if "xml_double_quote_sanitized" not in workarounds:
                workarounds.append("xml_double_quote_sanitized")
            zip_rewrites[xml_key] = clean_xml.encode("utf-8")
        try:
            xml_docs[xml_key] = ET.fromstring(clean_xml)
        except ET.ParseError as exc:
            chk3_ok = False
            chk3_msg = f"XML parse error in {xml_key}: {exc}"
            break
    checks_by_id["xml_metadata_sanitization"] = {
        "check_id": "xml_metadata_sanitization",
        "passed": chk3_ok,
        "message": chk3_msg,
    }
    if not chk3_ok:
        raise SlicerPipelineError("FORENSIC_3MF_AUDIT_FAILED", chk3_msg)

    # Parse project_settings.config JSON
    try:
        proj_cfg = json.loads(raw_entries["Metadata/project_settings.config"].decode("utf-8", errors="replace"))
        if not isinstance(proj_cfg, dict):
            raise ValueError("project_settings.config is not a JSON object")
    except Exception as exc:
        raise SlicerPipelineError("FORENSIC_3MF_AUDIT_FAILED", f"Malformed Metadata/project_settings.config: {exc}") from exc

    slice_root = xml_docs["Metadata/slice_info.config"]
    plate_el = slice_root.find(".//plate")
    if plate_el is None:
        raise SlicerPipelineError("FORENSIC_3MF_AUDIT_FAILED", "Metadata/slice_info.config contains no <plate> element.")

    plate_meta: dict[str, str] = {}
    for m_el in plate_el.findall("./metadata"):
        k = m_el.attrib.get("key", "").strip()
        if k:
            plate_meta[k] = m_el.attrib.get("value", "").strip()

    # Check 4: Weight & Filament Slot Extraction (+ Bambu Studio 02.08 empty-weight workaround)
    densities_raw = proj_cfg.get("filament_density") or ["1.26"]
    densities = [_first_float(d, 1.26) for d in (densities_raw if isinstance(densities_raw, list) else [densities_raw])]
    nozzle_temps_raw = proj_cfg.get("nozzle_temperature") or ["220"]
    bed_temps_raw = proj_cfg.get("textured_plate_temp") or proj_cfg.get("hot_plate_temp") or ["55"]
    fil_ids_cfg = proj_cfg.get("filament_id") or ["GFA00"]
    fil_colors_cfg = proj_cfg.get("filament_colour") or ["#00AE42"]
    fil_types_cfg = proj_cfg.get("filament_type") or ["PLA"]

    filaments: list[FilamentSlotRequirement] = []
    computed_weight_from_m = False
    sum_fil_g = 0.0

    for idx, f_el in enumerate(plate_el.findall("./filament")):
        slot_1b = int(f_el.attrib.get("id", str(idx + 1))) if f_el.attrib.get("id", "").isdigit() else (idx + 1)
        arr_i = max(0, slot_1b - 1)
        rho = densities[arr_i] if arr_i < len(densities) and densities[arr_i] > 0 else (densities[0] if densities and densities[0] > 0 else 1.24)
        used_m = _first_float(f_el.attrib.get("used_m"), 0.0)
        used_g = _first_float(f_el.attrib.get("used_g"), 0.0)
        if used_g <= 0.0 and used_m > 0.0:
            used_g = used_m * FILAMENT_CROSS_SECTION_CM3_PER_M * rho
            f_el.set("used_g", f"{used_g:.3f}")
            computed_weight_from_m = True
        sum_fil_g += used_g

        f_type = f_el.attrib.get("type") or (
            fil_types_cfg[arr_i] if isinstance(fil_types_cfg, list) and arr_i < len(fil_types_cfg) else _first_str(fil_types_cfg, "PLA")
        )
        f_id = f_el.attrib.get("tray_info_idx") or (
            fil_ids_cfg[arr_i] if isinstance(fil_ids_cfg, list) and arr_i < len(fil_ids_cfg) else _first_str(fil_ids_cfg, "GFA00")
        )
        f_col = f_el.attrib.get("color") or (
            fil_colors_cfg[arr_i] if isinstance(fil_colors_cfg, list) and arr_i < len(fil_colors_cfg) else _first_str(fil_colors_cfg, "#00AE42")
        )
        if not f_col.startswith("#"):
            f_col = "#" + f_col
        n_temp = _first_int(
            nozzle_temps_raw[arr_i] if isinstance(nozzle_temps_raw, list) and arr_i < len(nozzle_temps_raw) else nozzle_temps_raw,
            220,
        )
        b_temp = _first_int(
            bed_temps_raw[arr_i] if isinstance(bed_temps_raw, list) and arr_i < len(bed_temps_raw) else bed_temps_raw,
            55,
        )

        filaments.append(
            FilamentSlotRequirement(
                project_slot_1based=slot_1b,
                filament_id=str(f_id),
                filament_type=str(f_type).upper(),
                color_hex=str(f_col).upper(),
                used_g=round(used_g, 3),
                used_m=round(used_m, 4),
                nozzle_temp_c=n_temp,
                bed_temp_c=b_temp,
            )
        )

    raw_weight_str = plate_meta.get("weight", "")
    parsed_weight = _first_float(raw_weight_str, 0.0) if raw_weight_str else 0.0
    if parsed_weight <= 0.0:
        if sum_fil_g > 0.0:
            parsed_weight = sum_fil_g
            computed_weight_from_m = True
        for m_el in plate_el.findall("./metadata"):
            if m_el.attrib.get("key") == "weight":
                m_el.set("value", f"{parsed_weight:.3f}")
                break
        else:
            ET.SubElement(plate_el, "metadata", {"key": "weight", "value": f"{parsed_weight:.3f}"})

    if computed_weight_from_m:
        if "weight_computed_from_used_m" not in workarounds:
            workarounds.append("weight_computed_from_used_m")
        zip_rewrites["Metadata/slice_info.config"] = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(slice_root, encoding="utf-8")
        )

    if not filaments and parsed_weight > 0.0:
        rho0 = densities[0] if densities and densities[0] > 0 else 1.26
        est_m = parsed_weight / (FILAMENT_CROSS_SECTION_CM3_PER_M * rho0)
        filaments.append(
            FilamentSlotRequirement(
                project_slot_1based=1,
                filament_id=_first_str(fil_ids_cfg, "GFA00"),
                filament_type=_first_str(fil_types_cfg, "PLA").upper(),
                color_hex=_first_str(fil_colors_cfg, "#00AE42").upper(),
                used_g=round(parsed_weight, 3),
                used_m=round(est_m, 4),
                nozzle_temp_c=_first_int(nozzle_temps_raw, 220),
                bed_temp_c=_first_int(bed_temps_raw, 55),
            )
        )

    prediction_s = _first_int(plate_meta.get("prediction"), 0)
    chk4_ok = parsed_weight > 0.0 and prediction_s > 0 and len(filaments) >= 1 and all(d > 0.5 for d in densities if d != 0)
    checks_by_id["weight_and_filament_metrics"] = {
        "check_id": "weight_and_filament_metrics",
        "passed": chk4_ok,
        "message": (
            f"Estimated weight={parsed_weight:.2f}g, prediction={prediction_s}s across {len(filaments)} filament slot(s)."
            if chk4_ok
            else f"Invalid weight ({parsed_weight}g) or prediction ({prediction_s}s) in slice_info.config."
        ),
    }

    # Check 5: Target Printer Model ID & Nozzle Match
    sliced_model_id = plate_meta.get("printer_model_id", "").strip().upper()
    raw_noz_meta = plate_meta.get("nozzle_diameters", "").strip()
    if raw_noz_meta:
        sliced_nozzle = _first_float(raw_noz_meta.split(";")[0].strip(), 0.4)
    else:
        sliced_nozzle = _first_float(proj_cfg.get("nozzle_diameter"), 0.4)
    model_ok = sliced_model_id == printer_spec.model_id.upper()
    supported_noz_ok = any(abs(nozzle_diameter_mm - float(s)) < 0.015 for s in printer_spec.supported_nozzles_mm)
    nozzle_ok = supported_noz_ok and (abs(sliced_nozzle - nozzle_diameter_mm) < 0.02)
    chk5_ok = model_ok and nozzle_ok
    checks_by_id["printer_model_and_nozzle_match"] = {
        "check_id": "printer_model_and_nozzle_match",
        "passed": chk5_ok,
        "message": (
            f"Target printer {printer_spec.canonical_name} ({printer_spec.model_id}) & {nozzle_diameter_mm:.1f}mm nozzle matched."
            if chk5_ok
            else f"Printer/nozzle mismatch: slice has model_id={sliced_model_id!r} nozzle={sliced_nozzle}mm vs expected {printer_spec.model_id!r} {nozzle_diameter_mm}mm."
        ),
    }

    # Check 6: Build Volume, Plate Bounds, G-Code X/Y/Z Motion Bounds & `outside == "false"`
    bed_w, bed_d, bed_h = printer_spec.build_volume_mm
    outside_val = plate_meta.get("outside", "false").strip().lower()
    gcode_text = gcode_bytes.decode("utf-8", errors="replace")
    z_hdr_match = _MAX_Z_HEADER_RE.search(gcode_text)
    hdr_z = float(z_hdr_match.group(1)) if z_hdr_match else 0.0

    gcode_xyz_ok, travel_max_z, extrusion_max_z, has_z_move, gcode_xyz_err = _scan_gcode_xyz_bounds(
        gcode_text,
        bed_w=bed_w,
        bed_d=bed_d,
        bed_h=bed_h,
        xy_margin_mm=5.0,
    )
    if hdr_z > 0.0 or extrusion_max_z > 0.0:
        max_z_mm = max(hdr_z, extrusion_max_z)
    elif has_z_move:
        max_z_mm = travel_max_z
    else:
        max_z_mm = 0.0

    plate_json_key = f"Metadata/plate_{plate_index}.json"
    bbox_xy: list[float] | None = None
    if plate_json_key in raw_entries:
        try:
            p_json = json.loads(raw_entries[plate_json_key].decode("utf-8", errors="replace"))
            if isinstance(p_json, dict) and isinstance(p_json.get("bbox_all"), list) and len(p_json["bbox_all"]) == 4:
                bbox_xy = [float(x) for x in p_json["bbox_all"]]
        except Exception:
            bbox_xy = None

    # Parse 3D/3dmodel.model mesh for manifold & volume plausibility
    if zip_rewrites:
        _rewrite_zip_entries(gcode_3mf_path, zip_rewrites)
        zip_rewrites.clear()
    try:
        mesh_parts, _ = read_3mf_parts(gcode_3mf_path)
        combined_mesh = trimesh.util.concatenate([p.mesh for p in mesh_parts])
        mesh_bounds = np.asarray(combined_mesh.bounds, dtype=np.float64)
        mesh_ext = (mesh_bounds[1] - mesh_bounds[0]).tolist()
        mesh_manifold_ok = all(bool(p.mesh.is_watertight) for p in mesh_parts) and len(combined_mesh.faces) >= 4
    except CadPipelineError as exc:
        if exc.error_code == "UNSAFE_XML_ENTITY":
            raise SlicerPipelineError("UNSAFE_XML_ENTITY", exc.message) from exc
        combined_mesh = None
        mesh_bounds = np.zeros((2, 3))
        mesh_ext = [0.0, 0.0, 0.0]
        mesh_manifold_ok = False

    if max_z_mm <= 0.0 and mesh_ext[2] > 0.0:
        max_z_mm = float(mesh_ext[2])

    xy_bounds_ok = True
    if bbox_xy is not None:
        if (bbox_xy[2] - bbox_xy[0]) > bed_w + 0.5 or (bbox_xy[3] - bbox_xy[1]) > bed_d + 0.5:
            xy_bounds_ok = False
        if bbox_xy[0] < -0.5 or bbox_xy[1] < -0.5 or bbox_xy[2] > bed_w + 0.5 or bbox_xy[3] > bed_d + 0.5:
            xy_bounds_ok = False
    elif mesh_ext[0] > bed_w + 0.5 or mesh_ext[1] > bed_d + 0.5:
        xy_bounds_ok = False

    chk6_ok = (
        (outside_val == "false")
        and xy_bounds_ok
        and gcode_xyz_ok
        and (max_z_mm <= bed_h + 0.5)
        and (travel_max_z <= bed_h + 2.5)
    )
    if chk6_ok:
        chk6_msg = f"Plate & G-code toolpaths inside {bed_w:.0f}x{bed_d:.0f}x{bed_h:.0f}mm envelope (outside=false, max_z={max_z_mm:.2f}mm)."
    elif gcode_xyz_err is not None:
        chk6_msg = f"G-code motion exceeds {printer_spec.canonical_name} ({bed_w:.0f}x{bed_d:.0f}x{bed_h:.0f}mm) bounds: {gcode_xyz_err}."
    else:
        chk6_msg = f"Plate exceeds build volume or outside={outside_val!r} (max_z={max_z_mm:.2f}mm, travel_z={travel_max_z:.2f}mm, bbox_xy={bbox_xy})."

    checks_by_id["build_volume_and_outside_flag"] = {
        "check_id": "build_volume_and_outside_flag",
        "passed": chk6_ok,
        "message": chk6_msg,
    }

    # Check 7: Mesh Manifoldness & Nozzle-Scaled Mass Flow Plausibility
    flow_g_per_h = (parsed_weight / (prediction_s / 3600.0)) if prediction_s > 0 else 0.0
    if nozzle_diameter_mm <= 0.25:
        min_flow_bound, max_flow_bound = 0.8, 25.0
    elif nozzle_diameter_mm <= 0.45:
        min_flow_bound, max_flow_bound = 2.0, 65.0
    else:
        min_flow_bound, max_flow_bound = 2.0, 120.0
    # Factory Bambu Studio `prediction` includes ~5-7 min of start calibration/purge prep,
    # which amortizes apparent g/h throughput on sub-5g micro-parts (e.g. 0.2-1.0g O-rings).
    if 0.05 <= parsed_weight < 5.0 and 0 < prediction_s <= 1800:
        min_flow_bound = min(min_flow_bound, 0.25)
    flow_ok = min_flow_bound <= flow_g_per_h <= max_flow_bound
    chk7_ok = mesh_manifold_ok and flow_ok and parsed_weight > 0.0
    checks_by_id["mesh_manifold_and_flow_plausibility"] = {
        "check_id": "mesh_manifold_and_flow_plausibility",
        "passed": chk7_ok,
        "message": (
            f"Manifold 3D model verified; mass throughput {flow_g_per_h:.2f} g/h within [{min_flow_bound:.2f}, {max_flow_bound:.1f}] g/h."
            if chk7_ok
            else f"Implausible flow rate ({flow_g_per_h:.3f} g/h outside [{min_flow_bound:.2f}, {max_flow_bound:.1f}] g/h) or non-manifold 3D model (manifold={mesh_manifold_ok})."
        ),
    }

    # Check 8: Thermal, Model Max Bed Temp & Enclosure Compatibility Safety Bounds
    thermal = get_model_thermal_limits(printer_spec)
    eff_bed = str(proj_cfg.get("curr_bed_type") or proj_cfg.get("bed_type") or bed_type).strip()
    bed_supported = eff_bed.lower() not in {b.lower() for b in printer_spec.unsupported_bed_types}

    default_fil_noz = float(filaments[0].nozzle_temp_c) if filaments else 0.0
    nozzle_cmds = [float(m.group(1)) for m in _NOZZLE_TEMP_CMD_RE.finditer(gcode_text)]
    print_extrusion_nozzle_temps = _extract_print_extrusion_nozzle_temps(gcode_text, default_nozzle_c=default_fil_noz)
    bed_cmds = [float(m.group(1)) for m in _BED_TEMP_CMD_RE.finditer(gcode_text)]
    active_nozzle_temps = (
        print_extrusion_nozzle_temps
        if print_extrusion_nozzle_temps
        else [t for t in nozzle_cmds if t >= 170.0]
    )

    all_nozzle_vals = [*nozzle_cmds, *(float(f.nozzle_temp_c) for f in filaments)]
    print_nozzle_vals = [*(print_extrusion_nozzle_temps or []), *(float(f.nozzle_temp_c) for f in filaments)]
    all_bed_vals = [*bed_cmds, *(float(f.bed_temp_c) for f in filaments)]
    max_nozzle_c = max(all_nozzle_vals) if all_nozzle_vals else 0.0
    max_print_nozzle_c = max(print_nozzle_vals) if print_nozzle_vals else max_nozzle_c
    min_active_nozzle_c = min(active_nozzle_temps) if active_nozzle_temps else default_fil_noz
    max_bed_c = max(all_bed_vals) if all_bed_vals else 0.0
    min_bed_c = min(all_bed_vals) if all_bed_vals else 0.0

    primary_mat = filaments[0].filament_type.upper() if filaments else "PLA"
    mat_temp_ok = True
    # Factory start/filament-change G-code briefly flushes poop chute up to 250-260C even on PLA before cooling to 220C for layers
    if primary_mat == "PLA" and (max_print_nozzle_c > 250.0 or max_nozzle_c > 265.0 or max_bed_c > 75.0):
        mat_temp_ok = False

    enclosure_violations = [
        f.filament_type for f in filaments if (not thermal.is_enclosed and requires_enclosed_chamber(f.filament_type))
    ]
    enclosure_ok = len(enclosure_violations) == 0
    max_bed_limit = float(thermal.max_bed_temp_c)
    max_nozzle_limit = float(thermal.max_nozzle_temp_c)

    thermal_ok = (
        bed_supported
        and enclosure_ok
        and (170.0 <= min_active_nozzle_c <= max_nozzle_limit)
        and (max_nozzle_c <= max_nozzle_limit)
        and (0.0 <= min_bed_c)
        and (0.0 <= max_bed_c <= max_bed_limit)
        and mat_temp_ok
    )
    checks_by_id["thermal_and_bed_safety_bounds"] = {
        "check_id": "thermal_and_bed_safety_bounds",
        "passed": thermal_ok,
        "message": (
            f"Safe thermal & plate profile (nozzle max {max_nozzle_c:.0f}C <= {max_nozzle_limit:.0f}C, "
            f"bed max {max_bed_c:.0f}C <= {max_bed_limit:.0f}C, plate={eff_bed!r})."
            if thermal_ok
            else (
                f"Unsafe thermal/enclosure/bed settings on {printer_spec.canonical_name}: "
                f"nozzle_max={max_nozzle_c}C (limit {max_nozzle_limit:.0f}C), "
                f"bed_max={max_bed_c}C (limit {max_bed_limit:.0f}C), "
                f"material={primary_mat}, enclosed={thermal.is_enclosed}, "
                f"enclosure_violations={enclosure_violations}, plate={eff_bed!r}."
            )
        ),
    }

    # Check 9: Plate Preview Thumbnail (`Metadata/plate_1.png`, 512x512 backfill if missing on headless Linux)
    png_key = f"Metadata/plate_{plate_index}.png"
    preview_output_dir.mkdir(parents=True, exist_ok=True)
    preview_disk_path = preview_output_dir / f"{gcode_3mf_path.stem}_plate_{plate_index}.png"

    png_valid = False
    if png_key in raw_entries and len(raw_entries[png_key]) >= 64:
        try:
            with Image.open(io.BytesIO(raw_entries[png_key])) as pim:
                pim.verify()
            with Image.open(io.BytesIO(raw_entries[png_key])) as pim2:
                if pim2.size != (512, 512):
                    resized_buf = io.BytesIO()
                    pim2.convert("RGB").resize((512, 512), Image.Resampling.LANCZOS).save(resized_buf, format="PNG")
                    raw_entries[png_key] = resized_buf.getvalue()
                    zip_rewrites[png_key] = raw_entries[png_key]
            preview_disk_path.write_bytes(raw_entries[png_key])
            png_valid = True
        except Exception:
            png_valid = False

    if not png_valid:
        render_plate_thumbnail_512(
            combined_mesh,
            preview_disk_path,
            title=f"{printer_spec.canonical_name} • {parsed_weight:.1f}g",
            color_hex=filaments[0].color_hex if filaments else "#00AE42",
            bed_xy_mm=(bed_w, bed_d),
        )
        injected_bytes = preview_disk_path.read_bytes()
        zip_rewrites[png_key] = injected_bytes
        if "plate_png_injected" not in workarounds:
            workarounds.append("plate_png_injected")
        png_valid = True

    checks_by_id["plate_preview_thumbnail"] = {
        "check_id": "plate_preview_thumbnail",
        "passed": png_valid and preview_disk_path.is_file(),
        "message": f"512x512 plate thumbnail verified at {preview_disk_path.name}.",
    }

    # Check 10: G-Code Start/Extrusion/End Completeness
    has_extrusion = any(float(m.group(1)) > 1e-6 for m in _EXTRUSION_MOVE_RE.finditer(gcode_text))
    has_cooldown = ("M104 S0" in gcode_text) or ("M109 S0" in gcode_text)
    chk10_ok = len(gcode_text) > 64 and has_extrusion and has_cooldown
    checks_by_id["gcode_start_end_completeness"] = {
        "check_id": "gcode_start_end_completeness",
        "passed": chk10_ok,
        "message": (
            "G-code contains start header, active E extrusion toolpaths, and M104 S0 thermal cooldown."
            if chk10_ok
            else f"Incomplete G-code stream (has_extrusion={has_extrusion}, has_cooldown={has_cooldown})."
        ),
    }

    ordered_results = [checks_by_id[cid] for cid in FORENSIC_3MF_CHECK_IDS]
    all_passed = all(item["passed"] is True for item in ordered_results)

    if not all_passed:
        failed_msgs = [f"{item['check_id']}: {item['message']}" for item in ordered_results if not item["passed"]]
        raise SlicerPipelineError(
            "FORENSIC_3MF_AUDIT_FAILED",
            "Forensic .gcode.3mf audit rejected plate: " + " | ".join(failed_msgs),
        )

    if zip_rewrites:
        _rewrite_zip_entries(gcode_3mf_path, zip_rewrites)

    final_bytes = gcode_3mf_path.read_bytes()
    slice_sha256 = hashlib.sha256(final_bytes).hexdigest().lower()

    bbox_tuple = (
        round(float(mesh_ext[0]), 3),
        round(float(mesh_ext[1]), 3),
        round(float(max(max_z_mm, mesh_ext[2])), 3),
    )
    raw_sup = proj_cfg.get("enable_support")
    if raw_sup is None and expected_process_cfg is not None:
        raw_sup = expected_process_cfg.get("enable_support")
    support_used = (
        plate_meta.get("support_used", "false").lower() == "true"
        or _first_str(raw_sup, "0") in ("1", "true", "True")
    )
    raw_brim = proj_cfg.get("brim_type")
    if raw_brim is None and expected_process_cfg is not None:
        raw_brim = expected_process_cfg.get("brim_type")
    brim_t = _first_str(raw_brim, "no_brim")
    brim_used = brim_t not in ("no_brim", "none", "0", "")

    receipt = ForensicSliceReceipt(
        slice_sha256=slice_sha256,
        gcode_3mf_path=str(gcode_3mf_path.resolve(strict=False)),
        gcode_md5=actual_md5,
        plate_index=plate_index,
        printer_model=printer_spec.canonical_name,
        printer_model_id=printer_spec.model_id,
        nozzle_diameter_mm=nozzle_diameter_mm,
        bed_type=eff_bed,
        part_intent=part_intent,
        slicer_backend_used=slicer_backend_used,
        estimated_time_s=prediction_s,
        estimated_weight_g=round(parsed_weight, 3),
        max_z_height_mm=round(max_z_mm, 3),
        bbox_mm=bbox_tuple,
        support_used=support_used,
        brim_used=brim_used,
        filaments=filaments,
        preview_png_path=str(preview_disk_path.resolve(strict=False)),
        workarounds_applied=workarounds,
        checks_passed=True,
        check_results=ordered_results,
    )

    receipts_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = receipts_dir / f"{slice_sha256}.json"
    receipt_file.write_text(receipt.to_json(indent=2) + "\n", encoding="utf-8")
    return receipt


def _detect_external_slicer(data_dir: str | Path | None) -> tuple[str | None, str]:
    """Detect external `bambu-studio` or `orca-slicer` executable if installed/shimmed."""
    for env_key, backend in (("BAMBU_STUDIO_BIN", "bambu_studio_cli"), ("ORCA_SLICER_BIN", "orca_slicer_cli")):
        explicit = _clean_path_value(os.environ.get(env_key))
        if explicit is not None:
            cand = Path(explicit).expanduser()
            if not _is_executable_file(cand):
                raise SlicerPipelineError(
                    "MISSING_SLICER_BINARY",
                    f"Explicit {env_key}={explicit!r} does not point to an executable slicer binary.",
                )
            return str(cand.resolve(strict=False)), backend

    bins = discover_binaries(data_dir)
    if bins.get("bambu-studio"):
        return bins["bambu-studio"], "bambu_studio_cli"
    if bins.get("orca-slicer"):
        return bins["orca-slicer"], "orca_slicer_cli"
    return None, "builtin_planar_slicer"


def _coerce_and_validate_nozzle_mm(raw_nozzle: Any, printer_spec: PrinterModelSpec) -> float:
    val = raw_nozzle
    if isinstance(val, (list, tuple)):
        if not val:
            raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", "nozzle_diameter_mm list must not be empty.")
        val = val[0]
    if isinstance(val, bool) or val is None:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"Invalid nozzle_diameter_mm {raw_nozzle!r}.")
    try:
        s = str(val).strip().lower()
        if s.endswith("mm"):
            s = s[:-2].strip()
        f_val = float(s) if isinstance(val, str) else float(val)
    except (TypeError, ValueError) as exc:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"Non-numeric nozzle_diameter_mm {raw_nozzle!r}.") from exc
    if not math.isfinite(f_val) or f_val <= 0.0:
        raise SlicerPipelineError("INVALID_NOZZLE_DIAMETER", f"nozzle_diameter_mm must be finite and > 0 (got {raw_nozzle!r}).")
    for sup in printer_spec.supported_nozzles_mm:
        if abs(f_val - float(sup)) < 1e-2:
            return float(sup)
    raise SlicerPipelineError(
        "UNSUPPORTED_NOZZLE_DIAMETER",
        f"Nozzle diameter {f_val:g}mm is not supported on {printer_spec.canonical_name} ({printer_spec.model_id}). "
        f"Supported nozzles: {printer_spec.supported_nozzles_mm}.",
    )


def _resolve_effective_nozzle_mm(
    *,
    explicit_nozzle: float | None,
    printer_model_raw: str,
    overrides: dict[str, Any] | None,
    printer_spec: PrinterModelSpec,
    printer_config_file: Path,
) -> float:
    """Resolve `nozzle_diameter_mm`: explicit arg -> model suffix -> overrides -> printers.json default -> 0.4."""
    if explicit_nozzle is not None:
        return _coerce_and_validate_nozzle_mm(explicit_nozzle, printer_spec)

    if isinstance(printer_model_raw, str):
        m_suf = _PRINTER_MODEL_NOZZLE_SUFFIX_RE.search(printer_model_raw.strip())
        if m_suf:
            return _coerce_and_validate_nozzle_mm(float(m_suf.group(1)), printer_spec)

    if overrides:
        if overrides.get("nozzle_diameter_mm") is not None:
            return _coerce_and_validate_nozzle_mm(overrides["nozzle_diameter_mm"], printer_spec)
        if overrides.get("nozzle_diameter") is not None:
            return _coerce_and_validate_nozzle_mm(overrides["nozzle_diameter"], printer_spec)

    try:
        if printer_config_file.exists() and not printer_config_file.is_symlink() and printer_config_file.is_file():
            cfg_doc = json.loads(printer_config_file.read_text(encoding="utf-8"))
            if isinstance(cfg_doc, dict):
                printers_map = cfg_doc.get("printers")
                default_entry = printers_map.get("default") if isinstance(printers_map, dict) else None
                if isinstance(default_entry, dict):
                    cfg_mid = str(default_entry.get("model_id", "")).strip().upper()
                    cfg_noz = default_entry.get("nozzle_diameter_mm")
                    if cfg_mid == printer_spec.model_id.upper() and cfg_noz is not None:
                        return _coerce_and_validate_nozzle_mm(cfg_noz, printer_spec)
    except SlicerPipelineError:
        raise
    except Exception:
        pass

    return _coerce_and_validate_nozzle_mm(0.4, printer_spec)


def _clamp_filament_bed_temps_to_limit(f_flat: dict[str, Any], max_bed_c: int) -> None:
    """Clamp inherited preset default bed temperatures on allowed materials to `<= max_bed_c`."""
    for bk in (
        "textured_plate_temp",
        "textured_plate_temp_initial_layer",
        "hot_plate_temp",
        "hot_plate_temp_initial_layer",
    ):
        existing = f_flat.get(bk)
        if isinstance(existing, list):
            new_list: list[str] = []
            for item in existing:
                v = _first_float(item, 0.0)
                new_list.append(str(max_bed_c) if v > float(max_bed_c) else str(item))
            f_flat[bk] = new_list
        elif existing is not None:
            v = _first_float(existing, 0.0)
            if v > float(max_bed_c):
                f_flat[bk] = str(max_bed_c)


def auto_slice_and_audit(
    model_path: str | Path,
    printer_model: str = DEFAULT_PRINTER_MODEL,
    part_intent: str = "standard",
    filament_preset: str | None = None,
    filament_colors: list[str] | None = None,
    quantity: int = 1,
    overrides: dict[str, Any] | None = None,
    output_dir: str | Path | None = None,
    nozzle_diameter_mm: float | None = None,
    *,
    data_dir: str | Path | None = None,
) -> SliceAuditResult:
    """End-to-end M3/M8 pipeline: ingest/pack -> flatten 3-layer BBL JSON -> 8-intent map -> slice -> 10-point forensic receipt."""
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1 or quantity > 256:
        raise SlicerPipelineError("INVALID_QUANTITY", f"`quantity` must be an integer >= 1 (got {quantity!r}).")
    if overrides is not None and not isinstance(overrides, dict):
        raise SlicerPipelineError("INVALID_OVERRIDES", "`overrides` must be a JSON object/dict when provided.")

    try:
        printer_spec = resolve_printer_model_spec(printer_model)
    except ValueError as exc:
        raise SlicerPipelineError("UNKNOWN_PRINTER_MODEL", str(exc)) from exc

    paths = resolve_plugin_paths(data_dir, initialize=True)
    eff_nozzle = _resolve_effective_nozzle_mm(
        explicit_nozzle=nozzle_diameter_mm,
        printer_model_raw=printer_model,
        overrides=overrides,
        printer_spec=printer_spec,
        printer_config_file=paths.printer_config_file,
    )
    thermal = get_model_thermal_limits(printer_spec)

    if not isinstance(model_path, (str, Path)) or not str(model_path).strip():
        raise SlicerPipelineError("MODEL_FILE_NOT_FOUND", "`model_path` must be a non-empty path.")
    src_path = Path(str(model_path).strip()).expanduser().resolve(strict=False)
    if not src_path.is_file():
        raise SlicerPipelineError("MODEL_FILE_NOT_FOUND", f"Model file not found: {src_path}")

    stem_raw = src_path.name[:-10] if src_path.name.lower().endswith(".gcode.3mf") else src_path.stem
    try:
        slug = validate_and_slugify_part_name(stem_raw or "part")
    except CadPipelineError as exc:
        raise SlicerPipelineError(exc.error_code, exc.message) from exc

    if output_dir is not None and str(output_dir).strip():
        out_dir = Path(str(output_dir).strip()).expanduser().resolve(strict=False)
    else:
        import uuid

        intent_slug = re.sub(r"[^a-z0-9_]+", "_", str(part_intent).strip().lower()) or "slice"
        out_dir = (paths.work_dir / f"slice_{slug}_{intent_slug}_{uuid.uuid4().hex[:8]}").resolve(strict=False)
    if out_dir == paths.plugin_root or paths.plugin_root in out_dir.parents:
        raise SlicerPipelineError("IMMUTABLE_PLUGIN_ROOT", "output_dir must not reside inside immutable PLUGIN_ROOT.")
    out_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: Normalize & pack `quantity` copies via M2 (detects plate overflow, thin ribs, slender brim, overhangs, extruders)
    from ..cad_pipeline.normalizer import ingest_and_verify_model

    try:
        norm_art = ingest_and_verify_model(
            input_path=src_path,
            printer_model=printer_spec.canonical_name,
            quantity=quantity,
            auto_orient=False,
            auto_repair=True,
            output_dir=out_dir / ".norm",
            data_dir=data_dir,
        )
        packed_parts, _ = read_3mf_parts(Path(norm_art.canonical_3mf_path))
    except CadPipelineError as exc:
        raise SlicerPipelineError(exc.error_code, exc.message) from exc

    env_fit_check = next((c for c in norm_art.printability.checks if c.check_id == "build_envelope_fit"), None)
    if env_fit_check is not None and not env_fit_check.passed:
        raise SlicerPipelineError("PLATE_ENVELOPE_OVERFLOW", env_fit_check.message)
    if not norm_art.printability.watertight:
        raise SlicerPipelineError("NON_MANIFOLD_MODEL", "Cannot slice non-manifold open mesh; repair geometry first.")

    detected_extruders = max([p.extruder or 1 for p in packed_parts] + [1])

    # Step 2: Build 8-archetype slicing plan & validate bed type + preset names + thermal/enclosure safety
    plan = build_intent_slicing_plan(
        printer_spec=printer_spec,
        part_intent=part_intent,
        printability=norm_art.printability,
        filament_preset=filament_preset,
        filament_colors=filament_colors,
        detected_extruder_count=detected_extruders,
        user_overrides=overrides,
        nozzle_diameter_mm=eff_nozzle,
    )
    bed_type = validate_bed_type_for_printer(plan.bed_type, printer_spec)

    slicer_bin, backend_used = _detect_external_slicer(data_dir)
    profile_index = BblProfileIndex(
        get_bundled_bbl_profiles_dir(paths.plugin_root),
        prefer_local_bambu_studio=(slicer_bin is not None),
        slicer_bin=slicer_bin,
        preferred_backend=backend_used,
    )
    flat_machine = profile_index.flatten("machine", plan.machine_preset)
    flat_machine.setdefault("printer_model_id", printer_spec.model_id)
    flat_process = profile_index.flatten("process", plan.process_preset)
    adapt_flattened_profiles_for_nozzle(flat_machine, flat_process, eff_nozzle)

    variant_count = len(flat_machine.get("printer_extruder_variant") or ["Direct Drive Standard"])
    applied_proc = apply_stringified_overrides(flat_process, plan.process_overrides, variant_count=variant_count)

    flat_filaments: list[dict[str, Any]] = []
    applied_fil: dict[str, str] = {}
    for idx, f_preset_name in enumerate(plan.filament_presets):
        f_flat = profile_index.flatten("filament", f_preset_name)
        slot_fil_ov = dict(plan.filament_overrides)
        if idx < len(plan.filament_colors):
            slot_fil_ov["filament_colour"] = plan.filament_colors[idx]
        applied_fil.update(apply_stringified_overrides(f_flat, slot_fil_ov, variant_count=variant_count))
        resolved_ft = _first_str(f_flat.get("filament_type"), "PLA").upper()
        if not thermal.is_enclosed and requires_enclosed_chamber(resolved_ft):
            raise SlicerPipelineError(
                "OPEN_FRAME_ENCLOSURE_REQUIRED",
                f"{printer_spec.canonical_name} ({printer_spec.model_id}) is an open-frame printer without an enclosure "
                f"and cannot safely print {resolved_ft} (preset {f_preset_name!r}).",
            )
        _clamp_filament_bed_temps_to_limit(f_flat, thermal.max_bed_temp_c)
        flat_filaments.append(f_flat)

    # Step 3: Execute Headless Slicer (`bambu_studio_cli` / `orca_slicer_cli` or `builtin_planar_slicer`)
    out_gcode_3mf = out_dir / f"{slug}.gcode.3mf"

    if slicer_bin is not None:
        with tempfile.TemporaryDirectory(dir=str(out_dir), prefix=".cli_slice_") as tmp_s:
            # Pass `.stl` for single-extruder parts to avoid bare-3MF CLI segfaults, or `.3mf` for multi-color
            cli_input = Path(norm_art.canonical_3mf_path) if len(flat_filaments) > 1 else Path(norm_art.canonical_stl_path)
            run_external_slicer_cli(
                slicer_bin=slicer_bin,
                backend_name=backend_used,
                input_model_path=cli_input,
                output_gcode_3mf_path=out_gcode_3mf,
                scratch_dir=Path(tmp_s),
                machine_cfg=flat_machine,
                process_cfg=flat_process,
                filament_cfgs=flat_filaments,
                filament_colors=plan.filament_colors,
                bed_type=bed_type,
            )
    else:
        run_builtin_planar_slicer(
            packed_parts=packed_parts,
            output_gcode_3mf_path=out_gcode_3mf,
            printer_spec=printer_spec,
            machine_cfg=flat_machine,
            process_cfg=flat_process,
            filament_cfgs=flat_filaments,
            filament_colors=plan.filament_colors,
            bed_type=bed_type,
            nozzle_diameter_mm=eff_nozzle,
        )

    # Also keep clean canonical `<slug>.stl` alongside `<slug>.gcode.3mf` for Air-Gap `druckdateien/` export pairing!
    paired_stl = out_dir / f"{slug}.stl"
    if not paired_stl.is_file() and Path(norm_art.canonical_stl_path).is_file():
        paired_stl.write_bytes(Path(norm_art.canonical_stl_path).read_bytes())

    # Step 4: 10-Point Forensic `.gcode.3mf` Audit & Cryptographic Receipt Emission
    receipt = audit_and_seal_gcode_3mf(
        out_gcode_3mf,
        printer_spec=printer_spec,
        part_intent=plan.part_intent,
        slicer_backend_used=backend_used,
        bed_type=bed_type,
        nozzle_diameter_mm=eff_nozzle,
        receipts_dir=paths.receipts_dir,
        preview_output_dir=out_dir,
        plate_index=1,
        expected_process_cfg=flat_process,
    )

    result_warnings = list(plan.warnings)
    if backend_used == "builtin_planar_slicer":
        result_warnings.append(
            "SLICER BACKEND ADVISORY: Sliced via built-in planar FFF fallback engine (builtin_planar_slicer) "
            "because external Bambu Studio / OrcaSlicer CLI binary was not detected."
        )

    receipt_path = paths.receipts_dir / f"{receipt.slice_sha256}.json"
    return SliceAuditResult(
        receipt=receipt,
        receipt_path=str(receipt_path),
        flattened_profiles={
            "machine": flat_machine.get("name", plan.machine_preset),
            "process": plan.process_preset,
            "filaments": plan.filament_presets,
            "bed_type": bed_type,
        },
        applied_overrides={**applied_proc, **applied_fil},
        warnings=result_warnings,
    )
