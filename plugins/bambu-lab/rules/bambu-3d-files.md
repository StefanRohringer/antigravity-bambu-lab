---
trigger: glob
globs: "**/*.scad, **/*.step, **/*.stp, **/*.stl, **/*.3mf, **/*.obj, **/*.blend, **/*.FCStd"
description: Automatic millimeter CAD tolerances, 10-point mesh verification, and 3-stage human approval guardrails for 3D CAD, mesh, and 3MF files.
---

# Bambu Lab 3D CAD, Mesh & `.3mf` File Guardrails

Whenever 3D CAD, mesh, Blender, or `.3mf` files matching `**/*.scad, **/*.step, **/*.stp, **/*.stl, **/*.3mf, **/*.obj, **/*.blend, **/*.FCStd` are in context:

1. **Units & Bed Seating**: Keep all dimensions strictly in **millimeters (`mm`)** with the primary flat bed-contact surface seated at **`Z = 0`**. Apply empirical FFF clearances (`+0.15 mm` press fit, `+0.25 mm` slip fit, `+0.40 mm` free clearance).
2. **Mandatory Mesh & Visual QA**: Pass imported or generated geometry through `bambu_ingest_and_verify_model` and inspect the rendered 6-panel `contact_sheet_png_path` via `view_file` before slicing.
3. **Forensic `.gcode.3mf` Slicing**: Always slice or audit `.3mf` print plates via `bambu_auto_slice_and_audit` so recursive 3-layer BBL profile inheritance flattening, Bambu Studio `02.08` workarounds, and cryptographic `slice_sha256` receipt validation run automatically.
4. **3-Stage Human Approval**: Never dispatch a physical print without first presenting the Stage 1 3D Design preview and the Stage 2 Slicer, Supports & G-code Layer Safety Cockpit (`bambu_render_ui_preview`) and receiving explicit user approval.
