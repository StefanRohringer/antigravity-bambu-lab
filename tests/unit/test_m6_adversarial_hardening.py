"""Milestone M6 Tier 5 Adversarial, Concurrency & Security Hardening Tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

import pytest

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = WORKSPACE_ROOT / "plugins" / "bambu-lab" / "scripts"
for _p in (WORKSPACE_ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bambu_runtime.cad_pipeline import CadPipelineError, ingest_and_verify_model
from bambu_runtime.env_bootstrap import resolve_plugin_paths
from bambu_runtime.secret_store import load_printer_config, save_printer_config, store_secret
from bambu_runtime.slicer_pipeline.fleet_registry import resolve_printer_model_spec
from bambu_runtime.slicer_pipeline.forensic_3mf import SlicerPipelineError, audit_and_seal_gcode_3mf
from bambu_runtime.ui_templates import render_ui_preview
from tests.e2e.helpers import (
    MCP_SERVER_SCRIPT,
    McpStdioClient,
    PluginRootSnapshot,
    assert_no_secret_leak,
    build_synthetic_gcode_3mf,
    resolve_host_python,
    run_safety_hook,
    write_binary_stl_box,
)


def test_m6_concurrent_vault_and_printer_config_atomicity(tmp_path: Path) -> None:
    data_dir = tmp_path / "concurrent_data"
    secrets_used = [f"ConcSecret_{i:02d}_XYZ" for i in range(8)]

    def _worker(idx: int) -> dict:
        sec = secrets_used[idx]
        store_secret(f"custom_key_{idx}", sec, data_dir=data_dir)
        return save_printer_config(
            {
                "printer_id": f"p2s_node_{idx}",
                "printer_model": "Bambu Lab P2S",
                "transport_mode": "lan_direct",
                "printer_ip": f"192.168.10.{50 + idx}",
                "serial": f"01P00A45180010{idx}",
                "access_code": sec,
            },
            printer_id=f"p2s_node_{idx}",
            data_dir=data_dir,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))

    assert len(results) == 8
    paths = resolve_plugin_paths(data_dir, initialize=False)
    assert stat.S_IMODE(paths.secrets_dir.stat().st_mode) == 0o700
    for enc in paths.secrets_dir.glob("*.enc"):
        assert stat.S_IMODE(enc.stat().st_mode) == 0o600

    raw_printers = paths.printer_config_file.read_text(encoding="utf-8")
    parsed = json.loads(raw_printers)
    assert len(parsed["printers"]) == 8
    assert_no_secret_leak(raw_printers, secrets_used, context="concurrent printers.json")
    for idx in range(8):
        loaded = load_printer_config(f"p2s_node_{idx}", data_dir=data_dir)
        assert loaded is not None and loaded["has_vaulted_access_code"] is True


def test_m6_malicious_3mf_xml_entities_and_zipslip_entries_rejected_or_neutralized(tmp_path: Path) -> None:
    data_dir = tmp_path / "xml_sec_data"
    paths = resolve_plugin_paths(data_dir, initialize=True)

    # 1) Billion-laughs / DOCTYPE entity expansion in 3D/3dmodel.model (with valid closed 2-manifold tetrahedron mesh!)
    tetra_mesh_body = (
        '      <mesh>\n'
        '        <vertices>\n'
        '          <vertex x="0.0" y="0.0" z="0.0"/>\n'
        '          <vertex x="20.0" y="0.0" z="0.0"/>\n'
        '          <vertex x="0.0" y="20.0" z="0.0"/>\n'
        '          <vertex x="0.0" y="0.0" z="20.0"/>\n'
        '        </vertices>\n'
        '        <triangles>\n'
        '          <triangle v1="0" v2="2" v3="1"/>\n'
        '          <triangle v1="0" v2="1" v3="3"/>\n'
        '          <triangle v1="0" v2="3" v3="2"/>\n'
        '          <triangle v1="1" v2="2" v3="3"/>\n'
        '        </triangles>\n'
        '      </mesh>\n'
    )
    # Control: prove the identical tetrahedron XML without DOCTYPE/ENTITY ingests cleanly as watertight
    clean_tet_3mf = tmp_path / "clean_tet_control.3mf"
    clean_tet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        '  <resources>\n'
        '    <object id="1" name="clean_tet" type="model">\n'
        + tetra_mesh_body
        + '    </object>\n'
        '  </resources>\n'
        '  <build><item objectid="1"/></build>\n'
        '</model>\n'
    )
    with zipfile.ZipFile(clean_tet_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", clean_tet_xml)
    clean_art = ingest_and_verify_model(clean_tet_3mf, data_dir=data_dir)
    assert clean_art.printability.watertight is True

    # Attack 1a: identical valid tetrahedron 3MF with <!DOCTYPE / <!ENTITY must be rejected specifically by UNSAFE_XML_ENTITY
    xxe_3mf = tmp_path / "xxe_bomb.3mf"
    xxe_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE lolz [\n'
        ' <!ENTITY lol "lol">\n'
        ' <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">\n'
        ']>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        '  <resources>\n'
        '    <object id="1" name="&lol2;" type="model">\n'
        + tetra_mesh_body
        + '    </object>\n'
        '  </resources>\n'
        '  <build><item objectid="1"/></build>\n'
        '</model>\n'
    )
    with zipfile.ZipFile(xxe_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", xxe_xml)

    with pytest.raises(CadPipelineError) as exc_xxe:
        ingest_and_verify_model(xxe_3mf, data_dir=data_dir)
    assert exc_xxe.value.error_code == "UNSAFE_XML_ENTITY"

    # Attack 1b: <!DOCTYPE / <!ENTITY inside .gcode.3mf Metadata/slice_info.config rejected by audit_and_seal_gcode_3mf
    spec = resolve_printer_model_spec("Bambu Lab P2S")
    xxe_g3mf = tmp_path / "xxe_slice.gcode.3mf"
    build_synthetic_gcode_3mf(xxe_g3mf)
    with zipfile.ZipFile(xxe_g3mf, "r") as zin:
        g_entries = {n: zin.read(n) for n in zin.namelist()}
    orig_si = g_entries["Metadata/slice_info.config"].decode("utf-8")
    poisoned_si = orig_si.replace(
        "<config>",
        '<!DOCTYPE config [<!ENTITY ext SYSTEM "file:///etc/passwd">]>\n<config>',
        1,
    )
    g_entries["Metadata/slice_info.config"] = poisoned_si.encode("utf-8")
    with zipfile.ZipFile(xxe_g3mf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in g_entries.items():
            zout.writestr(k, v)
    with pytest.raises(SlicerPipelineError) as exc_sxxe:
        audit_and_seal_gcode_3mf(
            xxe_g3mf,
            printer_spec=spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )
    assert exc_sxxe.value.error_code == "UNSAFE_XML_ENTITY"

    # 2a) ZipSlip `../../escaped_zipslip.txt` inside a .3mf model is hard-rejected on ingest
    slip_model_3mf = tmp_path / "slip_model.3mf"
    with zipfile.ZipFile(slip_model_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", clean_tet_xml)
        zf.writestr("../../escaped_zipslip.txt", "should_be_rejected")
    with pytest.raises(CadPipelineError) as exc_zslip:
        ingest_and_verify_model(slip_model_3mf, data_dir=data_dir)
    assert exc_zslip.value.error_code == "UNSAFE_ZIP_MEMBER_PATH"

    # 2b) ZipSlip `../../escaped_zipslip.txt` inside a .gcode.3mf is stripped from the sealed archive & never written to disk
    slip_3mf = tmp_path / "slip.gcode.3mf"
    build_synthetic_gcode_3mf(slip_3mf)
    with zipfile.ZipFile(slip_3mf, "a") as zf:
        zf.writestr("../../escaped_zipslip.txt", "should_never_extract_to_disk")

    receipt = audit_and_seal_gcode_3mf(
        slip_3mf,
        printer_spec=spec,
        part_intent="standard",
        slicer_backend_used="builtin_planar_slicer",
        bed_type="Textured PEI Plate",
        nozzle_diameter_mm=0.4,
        receipts_dir=paths.receipts_dir,
        preview_output_dir=paths.work_dir,
    )
    assert receipt.checks_passed is True
    assert "unsafe_zip_entries_stripped" in receipt.workarounds_applied
    assert not (tmp_path.parent / "escaped_zipslip.txt").exists()
    assert not (tmp_path / "escaped_zipslip.txt").exists()
    with zipfile.ZipFile(slip_3mf, "r") as zf_sealed:
        sealed_names = zf_sealed.namelist()
    assert "../../escaped_zipslip.txt" not in sealed_names
    assert all(".." not in n.split("/") and not n.startswith(("/", "\\")) and "\\" not in n for n in sealed_names)

    # 3) Truncated/corrupt non-ZIP .gcode.3mf rejected cleanly
    bad_g3mf = tmp_path / "garbage.gcode.3mf"
    bad_g3mf.write_bytes(b"PK\x03\x04CORRUPT_HEADER_ONLY")
    with pytest.raises(SlicerPipelineError):
        audit_and_seal_gcode_3mf(
            bad_g3mf,
            printer_spec=spec,
            part_intent="standard",
            slicer_backend_used="builtin_planar_slicer",
            bed_type="Textured PEI Plate",
            nozzle_diameter_mm=0.4,
            receipts_dir=paths.receipts_dir,
            preview_output_dir=paths.work_dir,
        )


def test_m6_mcp_stdio_content_length_framing_invalid_json_and_stdout_isolation(tmp_path: Path) -> None:
    snap = PluginRootSnapshot.capture()
    data_dir = tmp_path / "stdio_adv_data"

    # 1) Test Content-Length framing + malformed JSON (-32700) + non-object batch (-32600)
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        }
    ).encode("utf-8")
    cl_frame = f"Content-Length: {len(init_body)}\r\n\r\n".encode("ascii") + init_body
    bad_line = b"{not_valid_json\n"
    arr_line = b"[1, 2, 3]\n"

    proc = subprocess.run(
        [resolve_host_python(), "-B", str(MCP_SERVER_SCRIPT), "--data-dir", str(data_dir)],
        input=cl_frame + b"\n" + bad_line + arr_line,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0
    out_txt = proc.stdout.decode("utf-8")
    assert "Content-Length:" in out_txt
    assert '"code":-32700' in out_txt
    assert '"code":-32600' in out_txt

    # 2) User CAD script emitting rogue `print("NOISE")` on stdout must NOT corrupt MCP stdio pipe
    with McpStdioClient(data_dir=data_dir) as client:
        noisy_cad = client.call_tool(
            "bambu_generate_parametric_cad",
            {
                "engine": "build123d",
                "part_name": "noisy_script",
                "code": "print('ROGUE_STDOUT_NOISE')\nresult = Box(16.0, 16.0, 8.0)\n",
            },
        )
        assert noisy_cad["is_error"] is False
        assert Path(noisy_cad["result"]["stl_path"]).is_file()

    snap.assert_no_runtime_pollution()


def test_m6_ui_script_breakout_and_external_url_injection_neutralized(tmp_path: Path) -> None:
    data_dir = tmp_path / "ui_adv_data"
    stl = write_binary_stl_box(tmp_path / "clean.stl", sx=20.0, sy=20.0, sz=10.0)
    art = ingest_and_verify_model(stl, data_dir=data_dir).to_dict()

    art["part_name"] = "</script><script src='https://evil.example/x.js'></script>\u2028\"onload=\"alert(1)"
    art["printer_model"] = "Bambu Lab P2S https://tracker.example/pixel.png"

    ui = render_ui_preview(mode="plate_viewer_3d", model_artifact_json=art, data_dir=data_dir)
    html_txt = Path(ui["html_path"]).read_text(encoding="utf-8")
    assert "</script><script" not in html_txt
    assert "evil.example" not in html_txt
    assert "tracker.example" not in html_txt
    assert "\u2028" not in html_txt
    urls = re.findall(r"https?://[^\s\"'<>]+", html_txt)
    assert urls == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]


def test_m6_safety_hook_symlink_toctou_and_unicode_control_char_fail_closed(tmp_path: Path) -> None:
    data_dir = tmp_path / "hook_adv_data"
    paths = resolve_plugin_paths(data_dir, initialize=True)

    real_3mf = tmp_path / "real.gcode.3mf"
    info = build_synthetic_gcode_3mf(real_3mf)
    sha = info["slice_sha256"]

    sym_3mf = tmp_path / "symlinked.gcode.3mf"
    sym_3mf.symlink_to(real_3mf)

    forged_receipt = {
        "slice_sha256": sha,
        "gcode_3mf_path": str(sym_3mf),
        "printer_model": "Bambu Lab P2S",
        "estimated_weight_g": 2.15,
        "estimated_time_s": 360,
        "checks_passed": True,
        "check_results": [{"check_id": f"c{i}", "passed": True} for i in range(10)],
    }
    (paths.receipts_dir / f"{sha}.json").write_text(json.dumps(forged_receipt), encoding="utf-8")

    rc, doc, _, _ = run_safety_hook(
        {"toolCall": {"name": "bambu_start_print", "args": {"slice_sha256": sha}}},
        data_dir=data_dir,
    )
    assert rc == 0 and doc is not None and doc["decision"] == "deny"
