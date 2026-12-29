---
name: bambu-dfm-and-slicing
description: >-
  Audit 3D mesh printability, flatten 3-layer BBL JSON preset inheritance
  chains, apply 8 part-intent slicing heuristics and Bambu Studio 02.08 CLI
  workarounds, and forensically validate .gcode.3mf plates across the Bambu Lab
  fleet. Use when checking 3D printability, configuring supports/brim/infill,
  slicing STL/STEP/3MF models, or auditing .gcode.3mf files.
license: MIT
compatibility: Python 3.10+ on Linux or macOS; built-in planar fallback slicer plus optional Bambu Studio / OrcaSlicer CLI
---

# Bambu Lab DfAM, Profile Flattener & `.gcode.3mf` Forensics (`bambu-dfm-and-slicing`)

Use this skill when auditing 3D mesh printability, tuning slicer parameters (layer height, walls, gyroid/cubic infill, tree supports, Arachne walls, brims, multi-color AMS filament slots), troubleshooting Bambu Studio / OrcaSlicer headless CLI profiles, or validating `.gcode.3mf` packages. If `bambu_setup_environment()` reports `ready: false` or `MISSING_RUNTIME_DEPENDENCIES`, call `bambu_setup_environment(install_missing_python_deps=True)` once first (same-session delegation activates immediately without restarting Antigravity).

## Supported Bambu Lab Fleet & Bed Constraints

| Printer Model | `model_id` | Build Volume (`X × Y × Z mm`) | Default Plate | Special Constraints |
| :--- | :--- | :--- | :--- | :--- |
| **`Bambu Lab P2S`** *(Default)* | `N7` | `256 × 256 × 256` | `Textured PEI Plate` | Rejects legacy `Cool Plate` & `3D Effect Plate`; `ftp:///cache/` + `ams_mapping2` |
| `Bambu Lab X1 Carbon` (`X1C`) | `BL-P001` | `256 × 256 × 256` | `Textured PEI Plate` | Front-left cutter exclusion zone `(0, 0, 18, 28)` |
| `Bambu Lab X1E` | `C13` | `256 × 256 × 256` | `Textured PEI Plate` | High-temp chamber + cutter exclusion zone |
| `Bambu Lab P1S` / `P1P` | `C12` / `C11` | `256 × 256 × 256` | `Textured PEI Plate` | `file:///sdcard/cache/` + 5-element `ams_mapping` |
| `Bambu Lab A1` | `N2S` | `256 × 256 × 256` | `Textured PEI Plate` | No cutter exclusion zone; AMS Lite |
| `Bambu Lab A1 Mini` | `N1` | `180 × 180 × 180` | `Textured PEI Plate` | Compact `180 mm` bed; `0.2–0.8 mm` nozzles |
| `Bambu Lab H2S` / `H2D` | `O1S` / `O1D` | `340×320×340` / `350×320×325` | `Textured PEI Plate` | Large-format dual/single nozzle; `ftp:///cache/` + `ams_mapping2` |

## Why Recursive 3-Layer JSON Profile Flattening Is Mandatory

Headless `bambu-studio --slice 0` does **not** resolve `"inherits"` chains (`fdm_machine_common` -> `Bambu Lab P2S` -> `Bambu Lab P2S 0.4 nozzle`), silently falling back to `filament_density = 0` (`weight = 0 g`) and a `200 × 200 mm` default bed.
`bambu_auto_slice_and_audit` automatically flattens all 3 inheritance trees ([`machine`](./resources/profiles/BBL/machine/), [`process`](./resources/profiles/BBL/process/), [`filament`](./resources/profiles/BBL/filament/)) — prioritizing the user's locally installed Bambu Studio / OrcaSlicer `system/BBL` factory presets (read strictly from the user's own local disk into ephemeral scratch files at runtime — zero `AGPL-3.0` presets or factory G-code macros are bundled in this MIT repository, which ships 65 minimal clean-room MIT fallback profiles under [`resources/profiles/BBL/`](./resources/profiles/BBL/)) — into standalone zero-`"inherits"` JSON files (`LC_NUMERIC=C`), honoring optional `nozzle_diameter_mm` (`0.2`, `0.4`, `0.6`, or `0.8 mm`) and `overrides`.

## 8 Part-Intent Archetype Heuristics

- **`draft`**: `0.28 mm` layer height (scaled to nozzle), `2` walls, `10%` grid infill for fast fit checks.
- **`standard`**: `0.20 mm` layer height, `3` walls, `15%` gyroid infill (`0.20mm Standard @BBL P2S`).
- **`structural`**: `0.20 mm` layer height, `5` wall loops, `38%` gyroid infill, `6` top / `5` bottom shells, `normal(auto)` supports.
- **`fine_detail`**: `0.12 mm` layer height (`0.08–0.12 mm`), `3` walls, `18%` gyroid infill, Arachne variable walls (`wall_generator="arachne"`), `tree(auto)` supports, slowed outer wall speed (`80 mm/s`).
- **`flexible_tpu`**: `Bambu TPU 95A @BBL P2S` (`230 °C` / `40 °C`), disabled AMS (`use_ams=False`, `vt_tray=254` / `ams_id=255` external spool guard), `3.5 mm³/s` max volumetric flow cap (`filament_max_volumetric_speed="3.5"`), `0.28 mm` support Z-gap.
- **`high_temp_engineering`**: `Bambu ASA` / `ABS` / `PETG` / `PA-CF` (`260 °C` / `95 °C` enclosed), `4` walls, `25%` gyroid infill, outer brim enabled (`8 mm`), enclosed-printer check (blocks open-frame `P1P`/`A1`/`A1 Mini` for `ABS`/`ASA`/`PC`/`PA`).
- **`watertight_container`**: `0.16 mm` layer height, `4` wall loops, `6` top/bottom shells, `20%` gyroid infill, `random` seam (`seam_position="random"`) to prevent vertical zipper leak paths.
- **`multi_color_batch`**: Preserves per-object `extruder` assignments from `.3mf`, enables prime tower (`enable_prime_tower="1"`), and emits per-slot `FilamentSlotRequirement` metadata.

## Built-In Bambu Studio `02.08` Workarounds & 10 Forensic Checks

`bambu_auto_slice_and_audit` automatically repairs and records in `workarounds_applied`:
1. **`xml_double_quote_sanitized`**: Repairs malformed `value=""Bambu Lab P2S 0.4 nozzle""` attributes in `Metadata/model_settings.config` (`BambuStudio#9699`).
2. **`weight_computed_from_used_m`**: Computes filament mass via `used_m * 100 * pi * (0.175/2)^2 * density` (`~2.98–3.03 g/m` for PLA) when `slice_info.config` leaves `weight=""`.
3. **`plate_png_injected`**: Backfills a non-blank `512 × 512` `Metadata/plate_1.png` thumbnail when headless CLI omits OpenGL offscreen rendering.

Every `.gcode.3mf` must pass all 10 forensic checks (ZIP structure, G-code MD5 parity, target `printer_model_id` & `nozzle_diameter_mm` match, `outside=="false"` & bed envelope fit, supported `bed_type`, positive time/weight, `2–65 g/h` mass-flow plausibility, safe FFF thermal bounds, closed 2-manifold `3D/3dmodel.model`, and valid `512 × 512` `plate_1.png`) before a `ForensicSliceReceipt` (`slice_sha256`) is issued.
