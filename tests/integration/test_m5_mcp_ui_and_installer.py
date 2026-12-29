"""Milestone M5 integration tests for `bambu_mcp_server.py`, SEP-1865 UI widgets, SKILL.md files, and `install_global.sh`."""

from __future__ import annotations

import json
from pathlib import Path
import re

from tests.e2e.helpers import (
    CANONICAL_14_TOOLS,
    PLUGIN_ROOT,
    McpStdioClient,
    PluginRootSnapshot,
    assert_cli_ok,
    assert_no_secret_leak,
    run_cli_tool,
    run_install_global,
    run_safety_hook,
    write_binary_stl_box,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


def test_m5_mcp_stdio_14_tools_sep1865_resources_and_error_recovery(tmp_path: Path) -> None:
    snap = PluginRootSnapshot.capture()
    data_dir = tmp_path / "plugin_data"

    with McpStdioClient(data_dir=data_dir) as client:
        tools = client.list_tools()
        names = [t["name"] for t in tools]
        assert tuple(names) == CANONICAL_14_TOOLS
        by_name = {t["name"]: t for t in tools}
        assert by_name["bambu_ingest_and_verify_model"]["_meta"]["ui"]["resourceUri"] == "ui://bambu-lab/studio-viewer"
        assert ".3mf" in by_name["bambu_auto_slice_and_audit"]["_meta"]["extensions"]

        resources = client.list_resources()
        uris = {r["uri"]: r for r in resources}
        assert "ui://bambu-lab/studio-viewer" in uris
        assert "ui://bambu-lab/safety-card" in uris
        assert "text/html;profile=mcp-app" in uris["ui://bambu-lab/studio-viewer"]["mimeType"]

        for uri in ("ui://bambu-lab/studio-viewer", "ui://bambu-lab/safety-card"):
            contents = client.read_resource(uri)
            assert len(contents) == 1
            html_txt = contents[0]["text"]
            assert "tailwindcss.min.js" in html_txt
            assert "100vh" not in html_txt and "h-screen" not in html_txt
            assert "themechange" in html_txt

        # Error recovery on the same persistent stdio pipe (T2-F16-02)
        bad_tool = client.call_tool("bambu_nonexistent_tool", {})
        assert bad_tool["is_error"] is True

        bad_res = client.request("resources/read", {"uri": "ui://bambu-lab/nonexistent"})
        assert "error" in bad_res

        ok_setup = client.call_tool("bambu_setup_environment", {"install_missing_python_deps": False})
        assert ok_setup["is_error"] is False
        assert ok_setup["result"]["ready"] is True

    snap.assert_no_runtime_pollution()


def test_m5_cli_ui_xss_csp_secret_hygiene_and_end_to_end_dispatch(tmp_path: Path) -> None:
    data_dir = tmp_path / "plugin_data"
    secret = "HtmlSec9988"

    bad_cli = run_cli_tool("bambu_unknown", {}, data_dir=data_dir)
    assert bad_cli.returncode == 2
    assert bad_cli.payload is not None and bad_cli.payload["ok"] is False

    bad_json = run_cli_tool("bambu_setup_environment", None, data_dir=data_dir, raw_args_json="{broken")
    assert bad_json.returncode == 2
    assert bad_json.payload is not None and bad_json.payload["ok"] is False

    stl_path = write_binary_stl_box(tmp_path / "clip.stl", sx=24.0, sy=18.0, sz=10.0)
    env_ov = {"BAMBU_LAN_ACCESS_CODE": secret}

    with MockBambuP2SHarness(access_code=secret) as harness:
        assert_cli_ok(
            run_cli_tool(
                "bambu_configure_printer",
                harness.configure_args(printer_id="default", transport_mode="lan_direct"),
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )

        ing = assert_cli_ok(
            run_cli_tool(
                "bambu_ingest_and_verify_model",
                {"input_path": str(stl_path), "quantity": 2},
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )
        # Inject XSS payload into part_name to verify escaping
        xss_artifact = dict(ing)
        xss_artifact["part_name"] = "<script>alert(1)</script>Clip"

        ui_3d = assert_cli_ok(
            run_cli_tool(
                "bambu_render_ui_preview",
                {"mode": "plate_viewer_3d", "model_artifact_json": xss_artifact},
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )
        html_3d = Path(ui_3d["html_path"]).read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in html_3d
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_3d
        assert_no_secret_leak(html_3d, [secret], context="plate_viewer_3d HTML")
        ext_urls = re.findall(r"https?://[^\s\"'<>]+", html_3d)
        assert ext_urls == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]

        sliced = assert_cli_ok(
            run_cli_tool(
                "bambu_auto_slice_and_audit",
                {"model_path": str(stl_path), "part_intent": "standard"},
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )
        sha = sliced["slice_sha256"]

        ui_sliced_3d = assert_cli_ok(
            run_cli_tool(
                "bambu_render_ui_preview",
                {"mode": "plate_viewer_3d", "slice_sha256": sha},
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )
        html_sliced_3d = Path(ui_sliced_3d["html_path"]).read_text(encoding="utf-8")
        assert "STAGE 2 · SLICED PLATE" in html_sliced_3d
        assert 'id="btn-toolpaths"' in html_sliced_3d
        assert 'id="layer-slider"' in html_sliced_3d
        assert 'id="gcode-legend"' in html_sliced_3d
        assert '"toolpaths":[[' in html_sliced_3d
        assert_no_secret_leak(html_sliced_3d, [secret], context="sliced plate_viewer_3d HTML")
        ext_urls_sliced = re.findall(r"https?://[^\s\"'<>]+", html_sliced_3d)
        assert ext_urls_sliced == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]

        ui_card = assert_cli_ok(
            run_cli_tool(
                "bambu_render_ui_preview",
                {"mode": "safety_approval_card", "slice_sha256": sha, "printer_id": "default", "language": "de"},
                data_dir=data_dir,
                env_overrides=env_ov,
            )
        )
        assert ui_card["language"] == "de"
        html_card = Path(ui_card["html_path"]).read_text(encoding="utf-8")
        assert '<html lang="de">' in html_card
        assert 'id="btn-lang"' in html_card
        assert "STUFE 2 · SLICER-" in html_card
        assert "data:image/png;base64," in html_card
        assert_no_secret_leak(html_card, [secret], context="safety_approval_card HTML")
        ext_urls_card = re.findall(r"https?://[^\s\"'<>]+", html_card)
        assert ext_urls_card == ["https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"]


def test_m5_skills_frontmatter_and_install_global_sh(tmp_path: Path) -> None:
    for skill_name in ("bambu-design-to-print", "bambu-dfm-and-slicing", "bambu-printer-connect"):
        md_path = PLUGIN_ROOT / "skills" / skill_name / "SKILL.md"
        assert md_path.is_file()
        raw = md_path.read_text(encoding="utf-8")
        assert raw.startswith("---\n")
        parts = raw.split("---\n", 2)
        assert len(parts) == 3
        front = parts[1]
        body = parts[2].strip()
        assert f"name: {skill_name}" in front
        assert "description:" in front
        assert len(body) > 350

    ver_out = run_install_global(["--version"])
    assert ver_out.returncode == 0 and ver_out.stdout.strip() == "bambu-lab 1.0.0"

    bad_flag = run_install_global(["--unknown-flag"])
    assert bad_flag.returncode != 0
    missing_arg = run_install_global(["--target-dir"])
    assert missing_arg.returncode != 0

    install_dir = tmp_path / "installed_plugin"
    dry = run_install_global(["--target-dir", str(install_dir), "--dry-run"])
    assert dry.returncode == 0
    assert not install_dir.exists()

    real1 = run_install_global(["--target-dir", str(install_dir)])
    assert real1.returncode == 0
    real2 = run_install_global(["--target-dir", str(install_dir), "--verify"])
    assert real2.returncode == 0

    assert (install_dir / "plugin.json").is_file()
    assert (install_dir / "hooks.json").is_file()
    assert json.loads((install_dir / "plugin.json").read_text(encoding="utf-8"))["version"] == "1.0.0"
    assert (install_dir / "README.md").is_file()
    assert not (install_dir / "README.de.md").exists()
    assert not (install_dir / "VERSION").exists()
    assert not (install_dir / "THIRD_PARTY_NOTICES.md").exists()
    assert not (install_dir / "scripts" / "validate_plugin.py").exists()
    assert (install_dir / "agents" / "bambu-print-engineer.md").is_file()
    assert not list(install_dir.rglob("__pycache__"))
    assert not list(install_dir.rglob("*.pyc"))
    assert not (install_dir / "secrets").exists()
    assert not (install_dir / "printers.json").exists()

    ext_data = tmp_path / "ext_data"
    installed_mcp = install_dir / "scripts" / "bambu_mcp_server.py"
    installed_hook = install_dir / "scripts" / "pre_print_safety_hook.py"

    res = assert_cli_ok(run_cli_tool("bambu_setup_environment", {}, data_dir=ext_data, script_path=installed_mcp))
    assert res["ready"] is True
    assert res["plugin_version"] == "1.0.0"

    rc, hook_doc, _, _ = run_safety_hook(
        {"toolCall": {"name": "bambu_control_print", "args": {"action": "stop"}}},
        data_dir=ext_data,
        cwd=install_dir,
        script_path=installed_hook,
    )
    assert rc == 0 and hook_doc is not None and hook_doc["decision"] == "allow"


def test_m5_mcp_stdio_hot_reloads_bambu_runtime_on_mtime_increase(tmp_path: Path) -> None:
    import os

    hot_plugin = tmp_path / "hot_installed_plugin"
    hot_data = tmp_path / "hot_plugin_data"
    inst = run_install_global(["--target-dir", str(hot_plugin)])
    assert inst.returncode == 0, inst.stderr

    hot_mcp_script = hot_plugin / "scripts" / "bambu_mcp_server.py"
    fleet_py = hot_plugin / "scripts" / "bambu_runtime" / "slicer_pipeline" / "fleet_registry.py"
    assert fleet_py.is_file()

    with McpStdioClient(data_dir=hot_data, script_path=hot_mcp_script) as client:
        first = client.call_tool("bambu_setup_environment", {"install_missing_python_deps": False})
        assert first["is_error"] is False
        assert first["result"]["supported_printers"][0]["default_bed_type"] == "Textured PEI Plate"

        # Simulate `git pull && install_global.sh` updating a bambu_runtime module while MCP stdio stays running
        old_stat = fleet_py.stat()
        updated_src = fleet_py.read_text(encoding="utf-8").replace(
            'default_bed_type="Textured PEI Plate"',
            'default_bed_type="Textured PEI HotReload"',
            1,
        )
        fleet_py.write_text(updated_src, encoding="utf-8")
        new_ns = max(fleet_py.stat().st_mtime_ns, old_stat.st_mtime_ns) + 1_000_000_000
        os.utime(fleet_py, ns=(new_ns, new_ns))

        second = client.call_tool("bambu_setup_environment", {"install_missing_python_deps": False})
        assert second["is_error"] is False
        assert second["result"]["supported_printers"][0]["default_bed_type"] == "Textured PEI HotReload"

    assert not list(hot_plugin.rglob("__pycache__"))
    assert not list(hot_plugin.rglob("*.pyc"))

