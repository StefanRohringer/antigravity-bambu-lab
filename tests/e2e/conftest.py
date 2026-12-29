"""Pytest configuration, strict marker registration, and opaque-box E2E fixtures."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
from typing import Any
import pytest

from tests.e2e.helpers import (
    CliResult,
    McpStdioClient,
    PluginRootSnapshot,
    run_cli_tool,
    run_safety_hook,
)
from tests.e2e.mock_bambu_harness import MockBambuP2SHarness


def pytest_configure(config: pytest.Config) -> None:
    """Register canonical E2E tier and feature markers so ``--strict-markers`` is warning-free."""
    config.addinivalue_line("markers", "tier1: Tier 1 happy-path single-feature verification tests")
    config.addinivalue_line(
        "markers", "tier2: Tier 2 boundary, negative, security, and corner-case E2E tests"
    )
    config.addinivalue_line("markers", "tier3: Tier 3 multi-feature combination E2E tests")
    config.addinivalue_line(
        "markers", "tier4: Tier 4 end-to-end real-world user workflow E2E tests"
    )
    config.addinivalue_line(
        "markers",
        "feature(id): Product feature ID covered by this E2E test ('F1'..'F16')",
    )


def pytest_collection_finish(session: pytest.Session) -> None:
    """Export collected item node IDs and tier/feature markers when requested by run_e2e.py."""
    report_path = os.environ.get("BAMBU_E2E_COLLECT_JSON", "").strip()
    if not report_path:
        return
    records: list[dict[str, Any]] = []
    for item in session.items:
        tiers = sorted({
            m.name
            for m in item.iter_markers()
            if m.name in ("tier1", "tier2", "tier3", "tier4")
        })
        features: set[str] = set()
        for m in item.iter_markers(name="feature"):
            for arg in m.args:
                if isinstance(arg, (list, tuple, set)):
                    features.update(str(x) for x in arg)
                else:
                    features.add(str(arg))
        records.append({
            "nodeid": item.nodeid,
            "path": str(item.path),
            "tiers": tiers,
            "features": sorted(features),
        })
    Path(report_path).write_text(json.dumps(records, indent=2), encoding="utf-8")


@pytest.fixture()
def plugin_data_dir(tmp_path: Path) -> Path:
    """Allocate a fresh, isolated ``${PLUGIN_DATA}`` directory per test."""
    data_dir = tmp_path / "plugin_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


@pytest.fixture()
def plugin_root_guard() -> Iterator[PluginRootSnapshot]:
    """Capture ``${PLUGIN_ROOT}`` snapshot before test and assert zero runtime pollution on teardown."""
    snap = PluginRootSnapshot.capture()
    yield snap
    snap.assert_no_runtime_pollution()


@pytest.fixture()
def mock_p2s_harness() -> Iterator[MockBambuP2SHarness]:
    """Start and cleanly tear down a live loopback 5-server MockBambuP2SHarness."""
    with MockBambuP2SHarness() as harness:
        yield harness


@pytest.fixture()
def cli_runner(
    plugin_data_dir: Path,
) -> Callable[..., CliResult]:
    """Convenience callable executing ``bambu_mcp_server.py --cli <tool_name>`` against ``plugin_data_dir``."""

    def _invoke(
        tool_name: str,
        args_dict: dict[str, Any] | None = None,
        *,
        data_dir: str | Path | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout: float = 90.0,
        script_path: str | Path | None = None,
        pass_data_dir_flag: bool = True,
        include_plugin_data_env: bool = True,
        raw_args_json: str | None = None,
    ) -> CliResult:
        eff_dir = plugin_data_dir if data_dir is None else data_dir
        return run_cli_tool(
            tool_name=tool_name,
            args_dict=args_dict,
            data_dir=eff_dir,
            env_overrides=env_overrides,
            timeout=timeout,
            script_path=script_path,
            pass_data_dir_flag=pass_data_dir_flag,
            include_plugin_data_env=include_plugin_data_env,
            raw_args_json=raw_args_json,
        )

    return _invoke


@pytest.fixture()
def mcp_stdio_client_factory(
    plugin_data_dir: Path,
) -> Iterator[Callable[..., McpStdioClient]]:
    """Factory creating managed ``McpStdioClient`` sessions cleaned up automatically on teardown."""
    opened: list[McpStdioClient] = []

    def _create(
        *,
        data_dir: str | Path | None = None,
        script_path: str | Path | None = None,
        env_overrides: dict[str, str] | None = None,
        auto_initialize: bool = True,
        startup_timeout: float = 30.0,
    ) -> McpStdioClient:
        client = McpStdioClient(
            data_dir=data_dir or plugin_data_dir,
            script_path=script_path,
            env_overrides=env_overrides,
            auto_initialize=auto_initialize,
            startup_timeout=startup_timeout,
        )
        client.start()
        opened.append(client)
        return client

    yield _create

    for client in reversed(opened):
        client.close()


@pytest.fixture()
def safety_hook_runner(
    plugin_data_dir: Path,
) -> Callable[..., tuple[int, dict[str, Any] | None, str, str]]:
    """Convenience callable invoking ``pre_print_safety_hook.py`` against ``plugin_data_dir``."""

    def _invoke(
        stdin_payload: dict[str, Any] | list[Any] | str | bytes,
        *,
        data_dir: str | Path | None = None,
        cwd: str | Path | None = None,
        env_overrides: dict[str, str] | None = None,
        script_path: str | Path | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, dict[str, Any] | None, str, str]:
        return run_safety_hook(
            stdin_payload=stdin_payload,
            data_dir=data_dir or plugin_data_dir,
            cwd=cwd,
            env_overrides=env_overrides,
            script_path=script_path,
            timeout=timeout,
        )

    return _invoke
