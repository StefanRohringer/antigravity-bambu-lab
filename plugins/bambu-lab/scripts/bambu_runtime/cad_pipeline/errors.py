"""Structured domain exceptions for M2 CAD, Blender, normalization, and printability QA."""

from __future__ import annotations


class CadPipelineError(RuntimeError):
    """Structured error carrying a machine-readable `error_code` for `--cli` and MCP error reporting."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
