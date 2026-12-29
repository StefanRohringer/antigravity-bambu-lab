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


def discover_local_bambu_studio_profile_dirs(
    *,
    slicer_bin: str | Path | None = None,
    preferred_backend: str | None = None,
) -> list[Path]:
    """Discover locally installed Bambu Studio / OrcaSlicer `BBL` profile directories at runtime (zero AGPL redistribution)."""
    home = Path.home()
    xdg_cfg_raw = _clean_path_value(os.environ.get("XDG_CONFIG_HOME"))
    xdg_cfg = Path(xdg_cfg_raw).expanduser() if xdg_cfg_raw else (home / ".config")

    slicer_rel_candidates: list[Path] = []
    if slicer_bin is not None and str(slicer_bin).strip():
        sb_path = Path(str(slicer_bin).strip()).expanduser().resolve(strict=False)
        slicer_rel_candidates.extend(
            [
                sb_path.parent / "resources" / "profiles" / "BBL",
                sb_path.parent.parent / "Resources" / "profiles" / "BBL",
                sb_path.parent.parent / "share" / "BambuStudio" / "resources" / "profiles" / "BBL",
                sb_path.parent.parent / "share" / "OrcaSlicer" / "resources" / "profiles" / "BBL",
            ]
        )

    bambu_candidates = (
        xdg_cfg / "BambuStudio" / "system" / "BBL",
        home / ".config" / "BambuStudio" / "system" / "BBL",
        home / ".config" / "BambuStudio-ubuntu" / "system" / "BBL",
        home / ".local" / "share" / "BambuStudio" / "system" / "BBL",
        home / ".var" / "app" / "com.bambulab.BambuStudio" / "config" / "BambuStudio" / "system" / "BBL",
        home / "snap" / "bambu-studio" / "current" / ".config" / "BambuStudio" / "system" / "BBL",
        Path("/opt/BambuStudio/resources/profiles/BBL"),
        Path("/opt/bambu-studio/resources/profiles/BBL"),
        Path("/usr/share/BambuStudio/resources/profiles/BBL"),
        home / "Library" / "Application Support" / "BambuStudio" / "system" / "BBL",
        Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL"),
        Path("/Applications/Bambu Studio.app/Contents/Resources/profiles/BBL"),
        home / "Applications" / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL",
        home / "Applications" / "Bambu Studio.app" / "Contents" / "Resources" / "profiles" / "BBL",
    )
    orca_candidates = (
        xdg_cfg / "OrcaSlicer" / "system" / "BBL",
        home / ".config" / "OrcaSlicer" / "system" / "BBL",
        home / ".local" / "share" / "OrcaSlicer" / "system" / "BBL",
        home / ".var" / "app" / "io.github.softfever.OrcaSlicer" / "config" / "OrcaSlicer" / "system" / "BBL",
        home / ".var" / "app" / "com.orcaslicer.OrcaSlicer" / "config" / "OrcaSlicer" / "system" / "BBL",
        Path("/opt/OrcaSlicer/resources/profiles/BBL"),
        Path("/opt/orca-slicer/resources/profiles/BBL"),
        Path("/usr/share/OrcaSlicer/resources/profiles/BBL"),
        home / "Library" / "Application Support" / "OrcaSlicer" / "system" / "BBL",
        Path("/Applications/OrcaSlicer.app/Contents/Resources/profiles/BBL"),
        home / "Applications" / "OrcaSlicer.app" / "Contents" / "Resources" / "profiles" / "BBL",
    )

    if preferred_backend == "orca_slicer_cli":
        candidates: tuple[Path, ...] = (*slicer_rel_candidates, *orca_candidates, *bambu_candidates)
    else:
        candidates = (*slicer_rel_candidates, *bambu_candidates, *orca_candidates)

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

    def __init__(
        self,
        profiles_root: Path,
        *,
        prefer_local_bambu_studio: bool = False,
        slicer_bin: str | Path | None = None,
        preferred_backend: str | None = None,
    ) -> None:
        self.profiles_root = profiles_root
        self.prefer_local_bambu_studio = bool(prefer_local_bambu_studio)
        self.slicer_bin = slicer_bin
        self.preferred_backend = preferred_backend
        self.by_category: dict[str, dict[str, dict[str, Any]]] = {cat: {} for cat in PROFILE_CATEGORIES}
        self.bundled_by_category: dict[str, dict[str, dict[str, Any]]] = {cat: {} for cat in PROFILE_CATEGORIES}
        self._load_all()

    def _index_directory(self, base_dir: Path, *, overwrite: bool) -> None:
        for cat in PROFILE_CATEGORIES:
            cat_dir = base_dir / cat
            if not cat_dir.is_dir():
                continue
            cat_map = self.by_category[cat]
            lower_to_key = {k.lower(): k for k in cat_map}
            for json_path in sorted(cat_dir.rglob("*.json")):
                try:
                    doc = json.loads(json_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(doc, dict):
                    continue
                # Skip machine_model catalog descriptors so they never shadow runnable machine presets/templates
                if cat == "machine" and str(doc.get("type") or "").strip().lower() == "machine_model":
                    continue
                name = str(doc.get("name") or json_path.stem).strip()
                if name:
                    existing_key = lower_to_key.get(name.lower())
                    if overwrite:
                        if existing_key is not None and existing_key != name:
                            cat_map.pop(existing_key, None)
                        cat_map[name] = doc
                        lower_to_key[name.lower()] = name
                    elif existing_key is None:
                        cat_map[name] = doc
                        lower_to_key[name.lower()] = name
                stem = json_path.stem.strip()
                if stem:
                    existing_stem_key = lower_to_key.get(stem.lower())
                    if overwrite and name and stem.lower() == name.lower():
                        pass
                    elif overwrite and existing_stem_key is not None and existing_stem_key == stem:
                        cat_map[stem] = doc
                        lower_to_key[stem.lower()] = stem
                    elif existing_stem_key is None:
                        cat_map[stem] = doc
                        lower_to_key[stem.lower()] = stem

    def _load_all(self) -> None:
        self._index_directory(self.profiles_root, overwrite=True)
        self.bundled_by_category = copy.deepcopy(self.by_category)
        # Supplement (or, for real Bambu Studio / OrcaSlicer CLI runs, overlay) with local system BBL profiles
        if not _clean_path_value(os.environ.get("BAMBU_PROFILES_ROOT")):
            root_resolved = self.profiles_root.resolve(strict=False)
            extra_roots = [
                p
                for p in discover_local_bambu_studio_profile_dirs(
                    slicer_bin=self.slicer_bin,
                    preferred_backend=self.preferred_backend,
                )
                if p != root_resolved
            ]
            if self.prefer_local_bambu_studio:
                # Reverse order so highest-priority local slicer directory wins last over bundled clean-room fallbacks
                for extra_root in reversed(extra_roots):
                    self._index_directory(extra_root, overwrite=True)
            else:
                for extra_root in extra_roots:
                    self._index_directory(extra_root, overwrite=False)

    @staticmethod
    def _lookup_in_map(category: str, cat_map: dict[str, dict[str, Any]], requested_name: str) -> str | None:
        clean = requested_name.strip()
        if clean in cat_map:
            return clean
        lower_map = {k.lower(): k for k in cat_map}
        return lower_map.get(clean.lower())

    def resolve_preset_name(self, category: str, requested_name: str) -> str:
        """Resolve exact or case-insensitive preset name within `category` or raise SlicerPipelineError."""
        if category not in self.by_category:
            raise SlicerPipelineError("INVALID_PROFILE_CATEGORY", f"Unknown profile category {category!r}.")
        cat_map = self.by_category[category]
        matched = self._lookup_in_map(category, cat_map, requested_name)
        if matched is not None:
            return matched
        avail = sorted(k for k, v in cat_map.items() if str(v.get("instantiation", "false")).lower() == "true")
        raise SlicerPipelineError(
            f"UNKNOWN_{category.upper()}_PRESET",
            f"Unknown {category} preset {requested_name!r}. Available {category} presets: {', '.join(avail[:16])}",
        )

    def _flatten_from_map(
        self,
        category: str,
        canonical_name: str,
        cat_map: dict[str, dict[str, Any]],
        fallback_map: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        def _resolve_recursive(name: str, stack: tuple[str, ...]) -> dict[str, Any]:
            if len(stack) > _MAX_INHERIT_DEPTH:
                raise SlicerPipelineError("PROFILE_INHERITANCE_DEPTH", f"Profile inheritance depth > {_MAX_INHERIT_DEPTH} at {name!r}.")
            resolved_key = self._lookup_in_map(category, cat_map, name)
            source_map = cat_map
            if resolved_key is None and fallback_map is not None:
                resolved_key = self._lookup_in_map(category, fallback_map, name)
                source_map = fallback_map
            if resolved_key is None:
                self.resolve_preset_name(category, name)
                raise AssertionError("unreachable")
            if resolved_key in stack:
                cycle = " -> ".join([*stack, resolved_key])
                raise SlicerPipelineError("PROFILE_INHERITANCE_CYCLE", f"Cyclic BBL profile inheritance: {cycle}")
            preset = source_map[resolved_key]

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
                if (
                    fallback_map is not None
                    and self._lookup_in_map(category, cat_map, inc_name) is None
                    and self._lookup_in_map(category, fallback_map, inc_name) is None
                ):
                    # Tolerate partial local OTA cache referencing an optional AppImage-internal include template
                    continue
                inc_resolved = _resolve_recursive(inc_name, (*stack, resolved_key))
                for k, v in inc_resolved.items():
                    if k not in ("name", "type", "from", "setting_id", "inherits", "include", "instantiation"):
                        merged[k] = copy.deepcopy(v)

            # Layer 3: Preset's own leaf keys
            for k, v in preset.items():
                if k not in ("inherits", "include", "instantiation"):
                    merged[k] = copy.deepcopy(v)

            return merged

        return _resolve_recursive(canonical_name, ())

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
        bundled_map = self.bundled_by_category.get(category, {})

        try:
            flat = self._flatten_from_map(
                category,
                canonical_name,
                cat_map,
                fallback_map=bundled_map if self.prefer_local_bambu_studio else None,
            )
        except SlicerPipelineError:
            bundled_key = self._lookup_in_map(category, bundled_map, canonical_name) if self.prefer_local_bambu_studio else None
            if bundled_key is not None:
                flat = self._flatten_from_map(category, bundled_key, bundled_map, fallback_map=None)
            else:
                raise

        if category == "machine" and "printer_model_id" not in flat:
            bundled_key = self._lookup_in_map("machine", bundled_map, canonical_name)
            if bundled_key is not None and "printer_model_id" in bundled_map[bundled_key]:
                flat["printer_model_id"] = copy.deepcopy(bundled_map[bundled_key]["printer_model_id"])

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
