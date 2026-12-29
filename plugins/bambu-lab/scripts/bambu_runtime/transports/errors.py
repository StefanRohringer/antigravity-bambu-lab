"""Structured domain exceptions for M4 printer discovery, FTPS, MQTT, camera, local bridge, and Air-Gap exports."""

from __future__ import annotations


class TransportError(RuntimeError):
    """Structured error carrying `error_code` and `message` (scrubbed of secrets at the boundary)."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
