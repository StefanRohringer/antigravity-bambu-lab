"""3-layer recursive BBL JSON preset flattener (`inherits` -> `include` -> leaf keys + `#9699` sanitizer)."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

from ..env_bootstrap import _clean_path_value
from ..models import PrinterModelSpec
from .errors import SlicerPipelineError

PROFILE_CATEGORIES: tuple[str, ...] = ("machine", "process", "filament")
_MAX_INHERIT_DEPTH = 32
_VIRTUAL_NOZZLE_RE = re.compile(r"^(.*?)\s+(0\.[2468])\s+nozzle$", re.IGNORECASE)


def discover_local_bambu_studio_profile_dirs() -> list[Path]:
    """Discover locally installed Bambu Studio / OrcaSlicer `BBL` profile directories at runtime (zero AGPL redistribution)."""
    home = Path.home()
    candidates = (
        home / ".config" / "BambuStudio" / "system" / "BBL",
        home / ".var" / "app" / "com.bambulab.BambuStudio" / "config" / "BambuStudio" / "system" / "BBL",
        home / "Library" / "Application Support" / "BambuStudio" / "system" / "BBL",
        Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL"),
        Path("/Applications/Bambu Studio.app/Contents/Resources/profiles/BBL"),
        home / "Applications" / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL",
        home / "Applications" / "Bambu Studio.app" / "Contents" / "Resources" / "profiles" / "BBL",
        home / ".config" / "OrcaSlicer" / "system" / "BBL",
        home / "Library" / "Application Support" / "OrcaSlicer" / "system" / "BBL",
        Path("/Applications/OrcaSlicer.app/Contents/Resources/profiles/BBL"),
    )
    found: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        try:
            if cand.is_dir() and not cand.is_symlink():
                resolved = cand.resolve(strict=False)
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(resolved)
        except OSError:
            continue
    return found


def get_bundled_bbl_profiles_dir(plugin_root: Path | None = None) -> Path:
    """Locate the BBL JSON preset root (`BAMBU_PROFILES_ROOT` override or bundled skill resources)."""
    env_override = _clean_path_value(os.environ.get("BAMBU_PROFILES_ROOT"))
    if env_override:
        cand = Path(env_override).expanduser().resolve(strict=False)
        if cand.is_dir():
            return cand
    root = plugin_root if plugin_root is not None else Path(__file__).resolve().parents[3]
    bundled = root / "skills" / "bambu-dfm-and-slicing" / "resources" / "profiles" / "BBL"
    if not bundled.is_dir():
        raise SlicerPipelineError("MISSING_PROFILES_ROOT", f"Bundled BBL profiles directory not found at {bundled}")
    return bundled


class BblProfileIndex:
    """Indexed repository of BBL `machine`, `process`, and `filament` JSON presets and templates."""

    def __init__(self, profiles_root: Path) -> None:
        self.profiles_root = profiles_root
        self.by_category: dict[str, dict[str, dict[str, Any]]] = {cat: {} for cat in PROFILE_CATEGORIES}
        self._load_all()

    def _index_directory(self, base_dir: Path, *, overwrite: bool) -> None:
        for cat in PROFILE_CATEGORIES:
            cat_dir = base_dir / cat
            if not cat_dir.is_dir():
                continue
            for json_path in sorted(cat_dir.rglob("*.json")):
                try:
                    doc = json.loads(json_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(doc, dict):
                    continue
                name = str(doc.get("name") or json_path.stem).strip()
                if name and (overwrite or name not in self.by_category[cat]):
                    self.by_category[cat][name] = doc
                if json_path.stem not in self.by_category[cat]:
                    self.by_category[cat][json_path.stem] = doc

    def _load_all(self) -> None:
        self._index_directory(self.profiles_root, overwrite=True)
        # Supplement clean-room bundled defaults with any locally installed Bambu Studio / OrcaSlicer presets at runtime
        if not _clean_path_value(os.environ.get("BAMBU_PROFILES_ROOT")):
            for extra_root in discover_local_bambu_studio_profile_dirs():
                if extra_root != self.profiles_root.resolve(strict=False):
                    self._index_directory(extra_root, overwrite=False)

    def resolve_preset_name(self, category: str, requested_name: str) -> str:
        """Resolve exact or case-insensitive preset name within `category` or raise SlicerPipelineError."""
        if category not in self.by_category:
            raise SlicerPipelineError("INVALID_PROFILE_CATEGORY", f"Unknown profile category {category!r}.")
        cat_map = self.by_category[category]
        clean = requested_name.strip()
        if clean in cat_map:
            return clean
        lower_map = {k.lower(): k for k in cat_map}
        if clean.lower() in lower_map:
            return lower_map[clean.lower()]
        # Support bare "Bambu PLA Basic" matching "Bambu PLA Basic @BBL P2S" or "@base" when unambiguous
        avail = sorted(k for k, v in cat_map.items() if str(v.get("instantiation", "false")).lower() == "true")
        raise SlicerPipelineError(
            f"UNKNOWN_{category.upper()}_PRESET",
            f"Unknown {category} preset {requested_name!r}. Available {category} presets: {', '.join(avail[:16])}",
        )

    def flatten(self, category: str, preset_name: str) -> dict[str, Any]:
        """Recursively flatten `inherits` -> `include` -> own keys identically to Bambu Studio `PresetBundle`."""
        virtual_nozzle_mm: float | None = None
        try:
            canonical_name = self.resolve_preset_name(category, preset_name)
        except SlicerPipelineError:
            if category == "machine":
                m_noz = _VIRTUAL_NOZZLE_RE.match(preset_name.strip())
                if m_noz:
                    base_prefix = m_noz.group(1).strip()
                    virtual_nozzle_mm = float(m_noz.group(2))
                    canonical_name = self.resolve_preset_name("machine", f"{base_prefix} 0.4 nozzle")
                else:
                    raise
            else:
                raise
        cat_map = self.by_category[category]

        def _resolve_recursive(name: str, stack: tuple[str, ...]) -> dict[str, Any]:
            if len(stack) > _MAX_INHERIT_DEPTH:
                raise SlicerPipelineError("PROFILE_INHERITANCE_DEPTH", f"Profile inheritance depth > {_MAX_INHERIT_DEPTH} at {name!r}.")
            if name in stack:
                cycle = " -> ".join([*stack, name])
                raise SlicerPipelineError("PROFILE_INHERITANCE_CYCLE", f"Cyclic BBL profile inheritance: {cycle}")
            resolved_key = self.resolve_preset_name(category, name)
            preset = cat_map[resolved_key]

            merged: dict[str, Any] = {}
            # Layer 1: Recursive `inherits` parent chain
            parent_name = preset.get("inherits")
            if isinstance(parent_name, str) and parent_name.strip():
                merged.update(_resolve_recursive(parent_name.strip(), (*stack, resolved_key)))

            # Layer 2: `include` template list (e.g. P2S's 6 G-code templates & 3-variant filament template)
            raw_inc = preset.get("include")
            inc_list: list[str] = []
            if isinstance(raw_inc, str) and raw_inc.strip():
                inc_list = [raw_inc.strip()]
            elif isinstance(raw_inc, list):
                inc_list = [str(x).strip() for x in raw_inc if str(x).strip()]

            for inc_name in inc_list:
                inc_resolved = _resolve_recursive(inc_name, (*stack, resolved_key))
                for k, v in inc_resolved.items():
                    if k not in ("name", "type", "from", "setting_id", "inherits", "include", "instantiation"):
                        merged[k] = copy.deepcopy(v)

            # Layer 3: Preset's own leaf keys
            for k, v in preset.items():
                if k not in ("inherits", "include", "instantiation"):
                    merged[k] = copy.deepcopy(v)

            return merged

        flat = _resolve_recursive(canonical_name, ())
        flat["name"] = canonical_name
        flat["type"] = category
        flat["from"] = "system"
        flat["instantiation"] = "true"
        flat.pop("inherits", None)
        flat.pop("include", None)

        # Bambu Studio 02.05-02.08 Bug #9699 prevention: space-containing `compatible_printers` array items
        # emit `value=""Bambu Lab P2S 0.4 nozzle""` in Metadata/model_settings.config unless cleared!
        if category == "process":
            flat["compatible_printers"] = []
            flat.pop("compatible_printers_condition", None)

        if virtual_nozzle_mm is not None:
            adapt_flattened_profiles_for_nozzle(flat, None, virtual_nozzle_mm)

        return flat


def _fmt_mm(val: float) -> str:
    s = f"{round(val, 2):.2f}".rstrip("0").rstrip(".")
    return s or "0"


def adapt_flattened_profiles_for_nozzle(
    flat_machine: dict[str, Any],
    flat_process: dict[str, Any] | None,
    nozzle_diameter_mm: float,
) -> None:
    """Adapt flattened `0.4 nozzle` machine & process profiles to `0.2`, `0.4`, `0.6`, or `0.8 mm` nozzles."""
    noz = round(float(nozzle_diameter_mm), 2)
    if abs(noz - 0.4) <= 0.01:
        return

    noz_str = f"{noz:g}"
    cur_name = str(flat_machine.get("name", "")).strip()
    if cur_name.lower().endswith(" 0.4 nozzle"):
        flat_machine["name"] = cur_name[: -len(" 0.4 nozzle")] + f" {noz_str} nozzle"
    flat_machine["nozzle_diameter"] = [noz_str]
    flat_machine["printer_variant"] = noz_str
    flat_machine["min_layer_height"] = [_fmt_mm(noz * 0.20)]
    flat_machine["max_layer_height"] = [_fmt_mm(noz * 0.75)]

    if flat_process is not None:
        if flat_machine.get("name"):
            flat_process["printer_settings_id"] = flat_machine["name"]
        outer_lw = _fmt_mm(noz * 1.05)
        inner_lw = _fmt_mm(noz * 1.125)
        init_lw = _fmt_mm(noz * 1.25)
        for k in ("line_width", "outer_wall_line_width", "top_surface_line_width", "support_line_width"):
            flat_process[k] = outer_lw
        for k in ("inner_wall_line_width", "sparse_infill_line_width", "internal_solid_infill_line_width"):
            flat_process[k] = inner_lw
        flat_process["initial_layer_line_width"] = init_lw


def _stringify_scalar(val: Any) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return f"{val:g}"
    return str(val)


def apply_stringified_overrides(
    flat_config: dict[str, Any],
    overrides: dict[str, Any] | None,
    *,
    variant_count: int = 1,
) -> dict[str, str]:
    """Apply user/heuristic overrides in Bambu Studio CLI's strict string/string-array JSON representation."""
    applied: dict[str, str] = {}
    if not overrides:
        return applied

    for raw_k, raw_v in overrides.items():
        if raw_v is None:
            continue
        k = str(raw_k).strip()
        if not k or k in ("inherits", "include"):
            continue
        existing = flat_config.get(k)
        if isinstance(raw_v, (list, tuple)):
            str_list = [_stringify_scalar(x) for x in raw_v]
            flat_config[k] = str_list
            applied[k] = ";".join(str_list)
        elif isinstance(existing, list):
            s_val = _stringify_scalar(raw_v)
            target_len = max(1, len(existing), variant_count if len(existing) > 1 else 1)
            flat_config[k] = [s_val] * target_len
            applied[k] = s_val
        else:
            s_val = _stringify_scalar(raw_v)
            flat_config[k] = s_val
            applied[k] = s_val
    return applied


def validate_bed_type_for_printer(bed_type: str, printer_spec: PrinterModelSpec) -> str:
    """Validate `bed_type` against `printer_spec.unsupported_bed_types` (e.g. Cool Plate / 3D Effect Plate on P2S)."""
    chosen = (bed_type or printer_spec.default_bed_type).strip() or printer_spec.default_bed_type
    unsupported_lower = {b.lower(): b for b in printer_spec.unsupported_bed_types}
    if chosen.lower() in unsupported_lower:
        bad = unsupported_lower[chosen.lower()]
        raise SlicerPipelineError(
            "UNSUPPORTED_BED_TYPE",
            f"Bed plate {bad!r} is not supported on {printer_spec.canonical_name} ({printer_spec.model_id}). "
            f"Default supported plate: {printer_spec.default_bed_type!r}.",
        )
    return chosen
