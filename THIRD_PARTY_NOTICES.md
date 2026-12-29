# Third-Party Open-Source Notices & License Compliance

**Project:** 3D Print Studio for Bambu Lab (`bambu-lab`)
**License:** MIT License (`SPDX-License-Identifier: MIT`)
**Copyright:** Copyright (c) 2026 Stefan Rohringer

---

## 1. Clean-Room & Process-Boundary Architecture (Bambu Studio / AGPL-3.0 Compliance)

- **Zero Embedded `AGPL-3.0` or Proprietary Code**:
  - [`bambulab/BambuStudio`](https://github.com/bambulab/BambuStudio) and [`OrcaSlicer/OrcaSlicer`](https://github.com/OrcaSlicer/OrcaSlicer) (derived from [`prusa3d/PrusaSlicer`](https://github.com/prusa3d/PrusaSlicer) and [`Slic3r/Slic3r`](https://github.com/Slic3r/Slic3r)) are licensed under the **GNU Affero General Public License v3.0 (`AGPL-3.0`)**, while Bambu Lab's optional cloud networking library (`bambu_networking`) is proprietary closed-source software.
  - This repository **does not copy, link against, or redistribute** any C++/GUI source code, binary libraries, or proprietary networking components from Bambu Studio or OrcaSlicer.
  - All 65 minimal JSON preset parameter schemas (`19` `filament/`, `27` `machine/`, `19` `process/`) under `plugins/bambu-lab/skills/bambu-dfm-and-slicing/resources/profiles/BBL/` are clean-room authored under the MIT License (zero `AGPL-3.0` presets or factory G-code macros are bundled).
- **External CLI & URL Process Boundary ("Mere Execution")**:
  - When a user has **Bambu Studio**, **OrcaSlicer**, **Blender**, **OpenSCAD**, **FreeCAD**, **FFmpeg**, or **Bambu Connect** installed locally on their machine, `bambu-lab` invokes those user-installed applications strictly as **separate external OS child processes or OS URL-scheme handlers** over documented command-line flags, `stdin`/`stdout` pipes, and standard file formats (`.stl`, `.step`, `.3mf`, `.gcode.3mf`) — and optionally reads the user's locally installed Bambu Studio / OrcaSlicer `system/BBL` presets directly from their own disk into ephemeral scratch space at runtime without redistributing them.

---

## 2. Runtime Python Package Dependencies (Installed in `${PLUGIN_DATA}/venv`)

The plugin's entrypoints (`bambu_mcp_server.py`, `pre_print_safety_hook.py`, `bambu_local_bridge.py`) run on pure Python standard library (`PSF-2.0`) at cold start. When `${PLUGIN_DATA}/venv` is provisioned, `pip` / `uv` installs the following open-source packages from PyPI under their respective licenses:

| Package | Version Constraint | SPDX License | Upstream Project |
| :--- | :--- | :--- | :--- |
| `pydantic` | `>=2.10.0` | `MIT` | https://github.com/pydantic/pydantic |
| `cryptography` | `>=42.0.0` | `Apache-2.0 OR BSD-3-Clause` | https://github.com/pyca/cryptography |
| `trimesh` | `>=4.0.0` | `MIT` | https://github.com/mikedh/trimesh |
| `manifold3d` | `>=3.0.0` | `Apache-2.0` | https://github.com/elalish/manifold |
| `shapely` | `>=2.0.0` | `BSD-3-Clause` | https://github.com/shapely/shapely |
| `scipy` | `>=1.11.0` | `BSD-3-Clause` | https://github.com/scipy/scipy |
| `numpy` | `>=1.26.0` *(transitive via `scipy` / `trimesh` / `shapely` / `matplotlib`)* | `BSD-3-Clause` | https://github.com/numpy/numpy |
| `matplotlib` | `>=3.8.0` | `PSF-2.0` (BSD-compatible) | https://github.com/matplotlib/matplotlib |
| `pillow` | `>=10.0.0` | `MIT-CMU` | https://github.com/python-pillow/Pillow |
| `paho-mqtt` | `>=2.0.0` | `EPL-2.0 OR BSD-3-Clause` (`EDL-1.0`) | https://github.com/eclipse-paho/paho.mqtt.python |
| `mcp` | `>=1.9.0,<2.0.0` | `MIT` | https://github.com/modelcontextprotocol/python-sdk |
| `lxml` | `>=5.0.0` | `BSD-3-Clause` | https://github.com/lxml/lxml |
| `build123d` | `==0.12.0` | `Apache-2.0` | https://github.com/gumyr/build123d |
| `cadquery` | `==2.8.0` | `Apache-2.0` | https://github.com/CadQuery/cadquery |
| `cadquery-ocp` | `==7.9.3.1.1` | `Apache-2.0` (OCP bindings) / `LGPL-2.1-only` (OpenCascade OCCT dynamic libraries) | https://github.com/CadQuery/OCP |
| `networkx` | `>=3.0` | `BSD-3-Clause` | https://github.com/networkx/networkx |
| `rtree` | `>=1.2.0` | `MIT` (`libspatialindex` `MIT`) | https://github.com/Toblerity/rtree |

---

## 3. Optional External Host CLI & Desktop Programs (Not Bundled)

| External Program | Upstream License | Interaction Boundary |
| :--- | :--- | :--- |
| **Bambu Studio** | `AGPL-3.0-or-later` | Optional external CLI/GUI subprocess (`--slice`, `--export-3mf`, detached desktop launch) & runtime local `system/BBL` profile reader (zero file redistribution) |
| **OrcaSlicer** | `AGPL-3.0-or-later` | Optional external CLI/GUI subprocess (`--slice`, `--export-3mf`, detached desktop launch) & runtime local `system/BBL` profile reader (zero file redistribution) |
| **Blender** | `GPL-3.0-or-later` | Optional external headless CLI subprocess (`blender -b --factory-startup -P ...`) |
| **OpenSCAD** | `GPL-2.0-or-later` | Optional external CLI subprocess (`openscad -o out.stl in.scad`) |
| **FreeCAD** | `LGPL-2.0-or-later` | Optional external CLI subprocess (`freecadcmd script.py`) |
| **FFmpeg** *(+ optional host `PyAV`)* | `LGPL-2.1-or-later` / `GPL-2.0-or-later` *(host build)* | Optional zero-network `stdin`/`stdout` CLI pipe (`ffmpeg -i pipe:0 ...`) for RTSPS `:322` H.264 single-frame decode (with optional unbundled `PyAV` `BSD-3-Clause` fallback if pre-installed on host) |
| **Bambu Connect** | Proprietary (Bambu Lab) | Optional OS URL-scheme handoff (`bambu-connect://import-file?...` via `open` / `xdg-open`, zero bundled SDK or proprietary code) |

---

## 4. Open-Source Protocol Research Acknowledgements

Clean-room LAN MQTT/FTPS/RTSPS interoperability documentation and permissive protocol references consulted during hardware verification:
- **OpenBambuAPI** (`Doridian/OpenBambuAPI`, public MQTT/FTPS protocol documentation)
- **bambu-printer-manager** (`synman/bambu-printer-manager`, `WTFPL`, and `dgonzo27/py-iot-utils`, `MIT` — P2S/H2 external-spool `ams_mapping2` & FTPS root behavior)
- **ha-bambulab** (`greghesp/ha-bambulab`, `Apache-2.0` — P2S `ftp:///` URL & integer calibration flag findings)

---

## 5. Trademark Disclaimer

*Bambu Lab*, *Bambu Studio*, *Bambu Handy*, *Bambu Connect*, *MakerWorld*, *AMS*, *X1*, *X1C*, *X1E*, *P1P*, *P1S*, *P2S*, *A1*, *A1 Mini*, *H2S*, and *H2D* are trademarks or registered trademarks of **Shenzhen Tuozhu Technology Co., Ltd. (Bambu Lab)**.
This repository is an independent open-source software project created by **Stefan Rohringer** under the MIT License and is **not** affiliated with, sponsored by, or endorsed by Bambu Lab.
