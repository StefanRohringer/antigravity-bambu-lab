"""Structured domain exceptions for M3 profile flattening, slicing, and `.gcode.3mf` forensics."""

from __future__ import annotations


class SlicerPipelineError(RuntimeError):
    """Structured error carrying `error_code` and `message` for `--cli` and MCP responses."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
