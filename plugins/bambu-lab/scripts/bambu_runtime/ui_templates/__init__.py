"""Zero-CDN CSP-compliant Generative UI & SEP-1865 MCP App HTML templates (`<= 420px`)."""

from __future__ import annotations

import importlib
from typing import Any

from .errors import UiRenderError

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "render_plate_viewer_3d_html": (".plate_viewer", "render_plate_viewer_3d_html"),
    "render_sep1865_studio_viewer_resource": (".plate_viewer", "render_sep1865_studio_viewer_resource"),
    "render_safety_approval_card_html": (".safety_card", "render_safety_approval_card_html"),
    "render_sep1865_safety_card_resource": (".safety_card", "render_sep1865_safety_card_resource"),
    "render_ui_preview": (".safety_card", "render_ui_preview"),
}

__all__ = [
    "UiRenderError",
    "render_plate_viewer_3d_html",
    "render_safety_approval_card_html",
    "render_sep1865_safety_card_resource",
    "render_sep1865_studio_viewer_resource",
    "render_ui_preview",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(target[0], __name__)
    val = getattr(mod, target[1])
    globals()[name] = val
    return val
