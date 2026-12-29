# Third-Party Open-Source Notices & License Compliance

**Project:** Antigravity Bambu Lab 3D Print Studio (`bambu-lab`)
**License:** MIT License (`SPDX-License-Identifier: MIT`)
**Copyright:** Copyright (c) 2026 Stefan Rohringer

---

## 1. Clean-Room & Process-Boundary Architecture (Bambu Studio / AGPL-3.0 Compliance)

- **Zero Embedded `AGPL-3.0` or Proprietary Code**:
  - [`bambulab/BambuStudio`](https://github.com/bambulab/BambuStudio) and [`OrcaSlicer/OrcaSlicer`](https://github.com/OrcaSlicer/OrcaSlicer) (derived from [`prusa3d/PrusaSlicer`](https://github.com/prusa3d/PrusaSlicer) and [`Slic3r/Slic3r`](https://github.com/Slic3r/Slic3r)) are licensed under the **GNU Affero General Public License v3.0 (`AGPL-3.0`)**, while Bambu Lab's optional cloud networking library (`bambu_networking`) is proprietary closed-source software.
  - This plugin **does not copy, link against, or redistribute** any C++/GUI source code, binary libraries, or proprietary networking components from Bambu Studio or OrcaSlicer.
  - All 56 minimal JSON preset parameter schemas under `skills/bambu-dfm-and-slicing/resources/profiles/BBL/` are clean-room authored under the MIT License.
- **External CLI Process Boundary ("Mere Execution")**:
  - When a user has **Bambu Studio**, **OrcaSlicer**, **Blender**, **OpenSCAD**, or **FreeCAD** installed locally on their machine, `bambu-lab` invokes those user-installed executables strictly as **separate external OS child processes** over documented command-line flags and standard file formats (`.stl`, `.step`, `.3mf`, `.gcode.3mf`) — and optionally reads the user's locally installed Bambu Studio `system/BBL` presets directly from their own disk at runtime without redistributing them.

---

## 2. Runtime Python Package Dependencies (Installed in `${PLUGIN_DATA}/venv`)

| Package | Version Constraint | SPDX License |
| :--- | :--- | :--- |
| `pydantic` | `>=2.10.0` | `MIT` |
| `cryptography` | `>=42.0.0` | `Apache-2.0 OR BSD-3-Clause` |
| `trimesh` | `>=4.0.0` | `MIT` |
| `manifold3d` | `>=3.0.0` | `Apache-2.0` |
| `shapely` | `>=2.0.0` | `BSD-3-Clause` |
| `scipy` | `>=1.11.0` | `BSD-3-Clause` |
| `matplotlib` | `>=3.8.0` | `PSF-2.0` (BSD-compatible) |
| `pillow` | `>=10.0.0` | `MIT-CMU` |
| `paho-mqtt` | `>=2.0.0` | `EPL-2.0 OR BSD-3-Clause` (`EDL-1.0`) |
| `mcp` | `>=1.9.0,<2.0.0` | `MIT` |
| `lxml` | `>=5.0.0` | `BSD-3-Clause` |
| `build123d` | `==0.12.0` | `Apache-2.0` |
| `cadquery` | `==2.8.0` | `Apache-2.0` |
| `cadquery-ocp` | `==7.9.3.1.1` | `LGPL-2.1-only` (OpenCascade OCCT) |
| `networkx` | `>=3.0` | `BSD-3-Clause` |
| `rtree` | `>=1.2.0` | `MIT` |

---

## 3. Trademark Disclaimer

*Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *MakerWorld*, *AMS*, *X1*, *X1C*, *X1E*, *P1P*, *P1S*, *P2S*, *A1*, *A1 Mini*, *H2S*, and *H2D* are trademarks or registered trademarks of **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**.
This plugin is an independent open-source software project created by **Stefan Rohringer** under the MIT License and is **not** affiliated with, sponsored by, or endorsed by Bambu Lab.
