"""Lightweight pure-stdlib error definitions for Bambu Lab UI templates."""

from __future__ import annotations


class UiRenderError(RuntimeError):
    """Structured error raised on invalid UI preview parameters or CSP violations."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
