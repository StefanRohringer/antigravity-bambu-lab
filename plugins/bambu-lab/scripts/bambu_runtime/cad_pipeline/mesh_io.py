"""Deterministic binary/ASCII STL and multi-object Bambu 3MF mesh I/O helpers."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from .errors import CadPipelineError

_SAFE_PART_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,95}$")
_DOUBLE_QUOTE_ATTR_RE = re.compile(r'value=""([^"]*?)""')
_XML_DOCTYPE_OR_ENTITY_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_3MF_CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
_3MF_PROD_NS = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"


@dataclass
class LoadedMeshPart:
    """Single mesh body extracted from a 3D file (preserving multi-body & AMS extruder metadata)."""

    name: str
    mesh: trimesh.Trimesh
    object_id: int = 1
    extruder: int | None = None
    color_hex: str | None = None


def validate_and_slugify_part_name(part_name: str) -> str:
    """Validate `part_name` against path traversal and return safe filesystem slug."""
    if not isinstance(part_name, str) or not part_name.strip():
        raise CadPipelineError("INVALID_PART_NAME", "part_name must be a non-empty string.")
    raw = part_name.strip()
    if ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw:
        raise CadPipelineError(
            "INVALID_PART_NAME",
            f"Invalid part_name {part_name!r}: path separators and '..' traversal are prohibited.",
        )
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    if not slug:
        raise CadPipelineError("INVALID_PART_NAME", f"Invalid part_name {part_name!r}: contains no alphanumeric characters.")
    return slug[:80]


def sanitize_bambu_xml_text(xml_text: str) -> tuple[str, bool]:
    """Repair Bambu Studio 02.08 malformed double-quoted XML attributes (`value=""...""`)."""
    fixed, count = _DOUBLE_QUOTE_ATTR_RE.subn(r'value="\1"', xml_text)
    return fixed, count > 0


def is_unsafe_zip_member_path(arcname: str) -> bool:
    """Return True if a ZIP member path has leading '/', '\\', drive letters, NUL bytes, or '..' traversal."""
    if not isinstance(arcname, str) or not arcname:
        return True
    if "\x00" in arcname:
        return True
    if arcname.startswith(("/", "\\")) or "\\" in arcname:
        return True
    if _WINDOWS_DRIVE_PREFIX_RE.match(arcname):
        return True
    return any(seg == ".." for seg in arcname.split("/"))


def looks_like_xml_bytes(raw: bytes) -> bool:
    """Return True if raw bytes (UTF-8, UTF-16LE/BE, or UTF-32LE/BE) start with XML markup '<'."""
    if not raw:
        return False
    head = raw[:512]
    for bom in (b"\xef\xbb\xbf", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff"):
        if head.startswith(bom):
            head = head[len(bom) :]
            break
    stripped = head.replace(b"\x00", b"").lstrip()
    return stripped.startswith(b"<")


def assert_xml_no_doctype_or_entity(payload: bytes | str, *, source_name: str = "XML") -> None:
    """Reject any XML payload containing `<!DOCTYPE` or `<!ENTITY` (across UTF-8, UTF-16, and UTF-32)."""
    if isinstance(payload, bytes):
        text_no_nul = payload.replace(b"\x00", b"").decode("latin-1")
    else:
        text_no_nul = str(payload).replace("\x00", "")
    if _XML_DOCTYPE_OR_ENTITY_RE.search(text_no_nul):
        raise CadPipelineError(
            "UNSAFE_XML_ENTITY",
            f"Rejected unsafe XML DOCTYPE/ENTITY declaration in {source_name}.",
        )


def validate_stl_file_bytes(path: Path) -> None:
    """Validate binary or ASCII STL structural integrity, rejecting truncated binary headers."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CadPipelineError("MODEL_FILE_NOT_FOUND", f"Unable to read STL file {path}: {exc}") from exc

    if len(data) < 15:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"STL file {path.name} is empty or truncated ({len(data)} bytes).")

    head = data[:512].lstrip()
    is_ascii_candidate = head.lower().startswith(b"solid") and b"facet" in data[:4096].lower()
    if is_ascii_candidate:
        text_lower = data.lower()
        if b"vertex" not in text_lower or b"endfacet" not in text_lower:
            raise CadPipelineError("CORRUPT_MODEL_FILE", f"ASCII STL file {path.name} is missing facet/vertex records.")
        return

    if len(data) < 84:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"Binary STL file {path.name} truncated (< 84-byte header).")
    tri_count = struct.unpack("<I", data[80:84])[0]
    expected_len = 84 + 50 * tri_count
    if tri_count == 0 or len(data) < expected_len:
        raise CadPipelineError(
            "CORRUPT_MODEL_FILE",
            f"Binary STL {path.name} is truncated or empty: header claims {tri_count} triangles "
            f"(expected {expected_len} bytes, got {len(data)} bytes).",
        )


def write_binary_stl(mesh: trimesh.Trimesh, target_path: Path) -> Path:
    """Export `trimesh.Trimesh` to canonical binary STL."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    raw = trimesh.exchange.stl.export_stl(mesh)
    target_path.write_bytes(raw)
    return target_path


def _parse_3mf_transform(transform_str: str | None) -> np.ndarray:
    """Parse 3MF 12-float affine row/column transform `m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32`."""
    mat = np.eye(4, dtype=np.float64)
    if not transform_str or not transform_str.strip():
        return mat
    vals = [float(x) for x in transform_str.strip().split()]
    if len(vals) != 12 or not all(math.isfinite(v) for v in vals):
        return mat
    # 3MF spec: [m00 m01 m02 0; m10 m11 m12 0; m20 m21 m22 0; m30 m31 m32 1] applied to row vector [x y z 1]
    # For column vector M @ [x, y, z, 1]^T, transpose the 3x3 + translation column:
    mat[0, 0], mat[1, 0], mat[2, 0] = vals[0], vals[1], vals[2]
    mat[0, 1], mat[1, 1], mat[2, 1] = vals[3], vals[4], vals[5]
    mat[0, 2], mat[1, 2], mat[2, 2] = vals[6], vals[7], vals[8]
    mat[0, 3], mat[1, 3], mat[2, 3] = vals[9], vals[10], vals[11]
    return mat


def _unit_scale_to_mm(unit_attr: str | None) -> float:
    u = (unit_attr or "millimeter").strip().lower()
    return {
        "micron": 0.001,
        "millimeter": 1.0,
        "centimeter": 10.0,
        "inch": 25.4,
        "foot": 304.8,
        "meter": 1000.0,
    }.get(u, 1.0)


def read_3mf_parts(path: Path) -> tuple[list[LoadedMeshPart], dict[str, Any]]:
    """Parse a `.3mf` archive into `LoadedMeshPart` bodies + extracted `model_settings.config` metadata."""
    if not zipfile.is_zipfile(path):
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"File {path.name} is not a valid 3MF ZIP archive.")

    extruder_by_obj: dict[int, int] = {}
    raw_extruder_tokens: dict[int, str] = {}
    xml_sanitized = False

    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise CadPipelineError("CORRUPT_MODEL_FILE", f"Corrupt ZIP member {bad_member!r} in {path.name}.")

            raw_names = zf.namelist()
            for member in raw_names:
                if is_unsafe_zip_member_path(member):
                    raise CadPipelineError(
                        "UNSAFE_ZIP_MEMBER_PATH",
                        f"Unsafe ZIP member path {member!r} detected in 3MF archive {path.name}.",
                    )

            for member in raw_names:
                lower_m = member.lower()
                if lower_m.endswith((".xml", ".rels", ".model", ".amf", ".dae")) or member in (
                    "Metadata/model_settings.config",
                    "Metadata/slice_info.config",
                ):
                    assert_xml_no_doctype_or_entity(zf.read(member), source_name=f"{path.name}:{member}")
                elif lower_m.endswith(".config"):
                    m_bytes = zf.read(member)
                    if looks_like_xml_bytes(m_bytes):
                        assert_xml_no_doctype_or_entity(m_bytes, source_name=f"{path.name}:{member}")

            namelist = set(raw_names)
            if "Metadata/model_settings.config" in namelist:
                ms_bytes = zf.read("Metadata/model_settings.config")
                assert_xml_no_doctype_or_entity(ms_bytes, source_name=f"{path.name}:Metadata/model_settings.config")
                ms_raw = ms_bytes.decode("utf-8", errors="replace")
                ms_clean, was_fixed = sanitize_bambu_xml_text(ms_raw)
                xml_sanitized = xml_sanitized or was_fixed
                assert_xml_no_doctype_or_entity(ms_clean, source_name=f"{path.name}:Metadata/model_settings.config")
                try:
                    ms_root = ET.fromstring(ms_clean)
                    for obj_el in ms_root.findall(".//object"):
                        oid_raw = obj_el.attrib.get("id", "")
                        if not oid_raw.strip().lstrip("-").isdigit():
                            continue
                        oid = int(oid_raw.strip())
                        for meta_el in obj_el.findall("./metadata"):
                            if meta_el.attrib.get("key") == "extruder":
                                val_str = meta_el.attrib.get("value", "").strip()
                                raw_extruder_tokens[oid] = val_str
                                if val_str.lstrip("-").isdigit():
                                    extruder_by_obj[oid] = int(val_str)
                        for part_el in obj_el.findall("./part"):
                            for meta_el in part_el.findall("./metadata"):
                                if meta_el.attrib.get("key") == "extruder" and oid not in extruder_by_obj:
                                    val_str = meta_el.attrib.get("value", "").strip()
                                    raw_extruder_tokens[oid] = val_str
                                    if val_str.lstrip("-").isdigit():
                                        extruder_by_obj[oid] = int(val_str)
                except ET.ParseError as exc:
                    raise CadPipelineError(
                        "CORRUPT_MODEL_FILE",
                        f"Malformed Metadata/model_settings.config XML in {path.name}: {exc}",
                    ) from exc

            model_files = [n for n in raw_names if n.lower().endswith(".model")]
            if not model_files:
                raise CadPipelineError("CORRUPT_MODEL_FILE", f"3MF archive {path.name} contains no .model XML geometry.")

            # Parse every .model XML document inside the 3MF archive
            parsed_models: dict[str, tuple[float, dict[int, ET.Element], list[ET.Element]]] = {}
            for mf in model_files:
                norm_key = "/" + mf.lstrip("/")
                try:
                    xml_bytes = zf.read(mf)
                    assert_xml_no_doctype_or_entity(xml_bytes, source_name=f"{path.name}:{mf}")
                    m_root = ET.fromstring(xml_bytes)
                except ET.ParseError as exc:
                    raise CadPipelineError("CORRUPT_MODEL_FILE", f"Malformed 3MF XML {mf} in {path.name}: {exc}") from exc
                scale_mm = _unit_scale_to_mm(m_root.attrib.get("unit"))
                objs: dict[int, ET.Element] = {}
                for obj_el in m_root.findall(".//{*}object"):
                    oid_s = obj_el.attrib.get("id", "")
                    if oid_s.strip().isdigit():
                        objs[int(oid_s.strip())] = obj_el
                build_items = m_root.findall(".//{*}build/{*}item")
                parsed_models[norm_key] = (scale_mm, objs, build_items)
    except CadPipelineError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"Unable to open 3MF archive {path.name}: {exc}") from exc

    primary_key = "/3D/3dmodel.model"
    if primary_key not in parsed_models:
        primary_key = sorted(parsed_models.keys())[0]

    def _resolve_object_meshes(
        model_key: str,
        obj_id: int,
        parent_tf: np.ndarray,
        depth: int = 0,
    ) -> list[tuple[int, str, trimesh.Trimesh]]:
        if depth > 12 or model_key not in parsed_models:
            return []
        scale_mm, objs, _ = parsed_models[model_key]
        obj_el = objs.get(obj_id)
        if obj_el is None:
            return []
        obj_name = obj_el.attrib.get("name") or f"object_{obj_id}"
        out_list: list[tuple[int, str, trimesh.Trimesh]] = []

        mesh_el = obj_el.find("./{*}mesh")
        if mesh_el is not None:
            verts: list[list[float]] = []
            for v_el in mesh_el.findall("./{*}vertices/{*}vertex"):
                verts.append(
                    [
                        float(v_el.attrib["x"]) * scale_mm,
                        float(v_el.attrib["y"]) * scale_mm,
                        float(v_el.attrib["z"]) * scale_mm,
                    ]
                )
            faces: list[list[int]] = []
            for t_el in mesh_el.findall("./{*}triangles/{*}triangle"):
                faces.append([int(t_el.attrib["v1"]), int(t_el.attrib["v2"]), int(t_el.attrib["v3"])])
            if verts and faces:
                tm = trimesh.Trimesh(vertices=np.asarray(verts, dtype=np.float64), faces=np.asarray(faces, dtype=np.int64), process=False)
                tm.apply_transform(parent_tf)
                out_list.append((obj_id, obj_name, tm))

        for comp_el in obj_el.findall("./{*}components/{*}component"):
            child_id_s = comp_el.attrib.get("objectid", "")
            if not child_id_s.strip().isdigit():
                continue
            child_id = int(child_id_s.strip())
            child_path = comp_el.attrib.get(f"{{{_3MF_PROD_NS}}}path") or comp_el.attrib.get("path")
            target_model_key = ("/" + child_path.lstrip("/")) if child_path else model_key
            comp_tf = parent_tf @ _parse_3mf_transform(comp_el.attrib.get("transform"))
            sub = _resolve_object_meshes(target_model_key, child_id, comp_tf, depth + 1)
            for _, sub_name, sub_tm in sub:
                out_list.append((obj_id, obj_name if obj_name != f"object_{obj_id}" else sub_name, sub_tm))
        return out_list

    _, primary_objs, primary_items = parsed_models[primary_key]
    parts: list[LoadedMeshPart] = []

    if primary_items:
        for item_el in primary_items:
            oid_s = item_el.attrib.get("objectid", "")
            if not oid_s.strip().isdigit():
                continue
            oid = int(oid_s.strip())
            item_tf = _parse_3mf_transform(item_el.attrib.get("transform"))
            resolved = _resolve_object_meshes(primary_key, oid, item_tf, 0)
            if resolved:
                combined = resolved[0][2] if len(resolved) == 1 else trimesh.util.concatenate([r[2] for r in resolved])
                parts.append(
                    LoadedMeshPart(
                        name=resolved[0][1],
                        mesh=combined,
                        object_id=oid,
                        extruder=extruder_by_obj.get(oid),
                    )
                )
    else:
        for oid in sorted(primary_objs.keys()):
            resolved = _resolve_object_meshes(primary_key, oid, np.eye(4, dtype=np.float64), 0)
            if resolved:
                combined = resolved[0][2] if len(resolved) == 1 else trimesh.util.concatenate([r[2] for r in resolved])
                parts.append(
                    LoadedMeshPart(
                        name=resolved[0][1],
                        mesh=combined,
                        object_id=oid,
                        extruder=extruder_by_obj.get(oid),
                    )
                )

    if not parts:
        raise CadPipelineError("CORRUPT_MODEL_FILE", f"3MF archive {path.name} contains zero buildable mesh triangles.")

    meta = {
        "extruder_by_object": extruder_by_obj,
        "raw_extruder_tokens": raw_extruder_tokens,
        "xml_double_quote_sanitized": xml_sanitized,
    }
    return parts, meta


def write_3mf_archive(
    parts: list[LoadedMeshPart],
    target_path: Path,
    *,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    """Write a clean Bambu-compatible millimeter `.3mf` archive preserving multi-object extruder tags."""
    if not parts:
        raise CadPipelineError("EMPTY_CAD_GEOMETRY", "Cannot export empty part list to 3MF.")
    target_path.parent.mkdir(parents=True, exist_ok=True)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
        '<Default Extension="config" ContentType="text/xml"/>'
        '<Default Extension="gcode" ContentType="text/x.gcode"/>'
        '<Default Extension="md5" ContentType="text/plain"/>'
        '<Default Extension="json" ContentType="application/json"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        "</Types>\n"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        "</Relationships>\n"
    )

    obj_blocks: list[str] = []
    build_items: list[str] = []
    ms_objects: list[str] = []
    assemble_items: list[str] = []

    for idx, part in enumerate(parts, start=1):
        oid = idx
        safe_name = (
            part.name.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        verts = np.asarray(part.mesh.vertices, dtype=np.float64)
        faces = np.asarray(part.mesh.faces, dtype=np.int64)
        v_lines = [f'          <vertex x="{v[0]:.5f}" y="{v[1]:.5f}" z="{v[2]:.5f}"/>' for v in verts]
        t_lines = [f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}"/>' for f in faces]
        obj_blocks.append(
            f'    <object id="{oid}" name="{safe_name}" type="model">\n'
            f"      <mesh>\n"
            f"        <vertices>\n" + "\n".join(v_lines) + "\n        </vertices>\n"
            f"        <triangles>\n" + "\n".join(t_lines) + "\n        </triangles>\n"
            f"      </mesh>\n"
            f"    </object>"
        )
        build_items.append(f'    <item objectid="{oid}"/>')
        ext_num = part.extruder if (part.extruder is not None and 1 <= part.extruder <= 16) else 1
        ms_objects.append(
            f'  <object id="{oid}">\n'
            f'    <metadata key="name" value="{safe_name}"/>\n'
            f'    <metadata key="extruder" value="{ext_num}"/>\n'
            f'    <part id="1" subtype="normal_part">\n'
            f'      <metadata key="name" value="{safe_name}"/>\n'
            f'      <metadata key="extruder" value="{ext_num}"/>\n'
            f"    </part>\n"
            f"  </object>"
        )
        assemble_items.append(
            f'    <assemble_item object_id="{oid}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 0 0 0" offset="0 0 0"/>'
        )

    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<model unit="millimeter" xml:lang="en-US" xmlns="{_3MF_CORE_NS}">\n'
        "  <metadata name=\"Application\">Antigravity-BambuLab</metadata>\n"
        "  <resources>\n"
        + "\n".join(obj_blocks)
        + "\n  </resources>\n"
        "  <build>\n"
        + "\n".join(build_items)
        + "\n  </build>\n"
        "</model>\n"
    )

    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        + "\n".join(ms_objects)
        + "\n  <plate>\n"
        '    <metadata key="plater_id" value="1"/>\n'
        '    <metadata key="plater_name" value="Plate 1"/>\n'
        '    <metadata key="locked" value="false"/>\n'
        + "\n".join(assemble_items)
        + "\n  </plate>\n"
        "</config>\n"
    )

    entries: dict[str, bytes] = {
        "[Content_Types].xml": content_types.encode("utf-8"),
        "_rels/.rels": rels_xml.encode("utf-8"),
        "3D/3dmodel.model": model_xml.encode("utf-8"),
        "Metadata/model_settings.config": model_settings_xml.encode("utf-8"),
    }
    if extra_entries:
        entries.update(extra_entries)

    for arcname in entries:
        if is_unsafe_zip_member_path(arcname):
            raise CadPipelineError(
                "UNSAFE_ZIP_MEMBER_PATH",
                f"Refusing to write unsafe ZIP member path {arcname!r} into 3MF archive.",
            )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, payload in entries.items():
            zf.writestr(arcname, payload)
    target_path.write_bytes(buf.getvalue())
    return target_path


def encode_viewer_mesh_b64(parts: list[LoadedMeshPart], *, max_total_faces: int = 3500) -> str:
    """Encode packed build-plate meshes into a compact JSON base64 triangle buffer for the 3D web viewer."""
    total_faces = sum(int(len(p.mesh.faces)) for p in parts)
    stride = max(1, math.ceil(total_faces / max_total_faces)) if total_faces > max_total_faces else 1

    palette = ["#00AE42", "#202020", "#E5E7EB", "#2563EB", "#F59E0B", "#EF4444", "#8B5CF6", "#14B8A6"]
    encoded_objects: list[dict[str, Any]] = []
    all_tris_count = 0

    for idx, part in enumerate(parts):
        verts = np.asarray(part.mesh.vertices, dtype=np.float64)
        faces = np.asarray(part.mesh.faces, dtype=np.int64)
        if len(faces) == 0:
            continue
        if stride > 1 and len(faces) > 24:
            faces_sub = faces[::stride]
        else:
            faces_sub = faces
        used_v_idx, inv_faces = np.unique(faces_sub.reshape(-1), return_inverse=True)
        compact_verts = np.round(verts[used_v_idx], 3)
        compact_faces = inv_faces.reshape(-1, 3)
        ext_idx = (part.extruder - 1) if (part.extruder is not None and part.extruder >= 1) else idx
        color = part.color_hex or palette[ext_idx % len(palette)]
        encoded_objects.append(
            {
                "name": part.name,
                "extruder": part.extruder or 1,
                "color": color,
                "vertices": compact_verts.tolist(),
                "faces": compact_faces.tolist(),
            }
        )
        all_tris_count += int(len(compact_faces))

    combined = trimesh.util.concatenate([p.mesh for p in parts if len(p.mesh.faces) > 0])
    bounds = combined.bounds if len(combined.faces) > 0 else np.zeros((2, 3))
    extents = (bounds[1] - bounds[0]).tolist()
    payload = {
        "format": "bambu_plate_mesh_v1",
        "triangle_count": all_tris_count,
        "bbox_mm": [round(float(x), 3) for x in extents],
        "bounds_min_mm": [round(float(x), 3) for x in bounds[0].tolist()],
        "bounds_max_mm": [round(float(x), 3) for x in bounds[1].tolist()],
        "objects": encoded_objects,
    }
    raw_json = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw_json).decode("ascii")
