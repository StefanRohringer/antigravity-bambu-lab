"""Unified MockBambuP2SHarness binding ephemeral loopback ports for all 5 Bambu Lab protocols."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.e2e.mock_bambu_harness.camera_and_ssdp import (
    DEFAULT_TEST_JPEG_BYTES,
    MockBambuSSDPServer,
    MockRTSPSCameraServer,
    MockTLS6000CameraServer,
)
from tests.e2e.mock_bambu_harness.ftps_server import MockImplicitFTPSServer
from tests.e2e.mock_bambu_harness.mqtt_broker import MockBambuMQTTBroker
from tests.e2e.mock_bambu_harness.tls_certs import EphemeralTLSCert, generate_ephemeral_tls_cert

_TLS_6000_MODEL_TOKENS = frozenset({
    "bambu lab p1s",
    "p1s",
    "c12",
    "bambu lab p1p",
    "p1p",
    "c11",
    "bambu lab a1",
    "a1",
    "n2s",
    "bambu lab a1 mini",
    "a1 mini",
    "n1",
})


class MockBambuP2SHarness:
    """Context manager managing Implicit FTPS, TLS MQTT, RTSPS, TLS-6000 Camera, and UDP SSDP."""

    def __init__(
        self,
        *,
        serial: str = "01P00A451800123",
        access_code: str = "A7K9P2Q4",
        printer_model: str = "Bambu Lab P2S",
        model_id: str = "N7",
        printer_name: str = "Workshop P2S",
        connect_mode: str = "lan",
        developer_mode: bool = True,
        require_ftps_session_reuse: bool = True,
        cloud_chroot_locked: bool = False,
        jpeg_bytes: bytes = DEFAULT_TEST_JPEG_BYTES,
    ) -> None:
        self.serial = serial
        self.access_code = access_code
        self.printer_model = printer_model
        self.model_id = model_id
        self.printer_name = printer_name
        self.connect_mode = connect_mode
        self._developer_mode = developer_mode
        self._require_ftps_session_reuse = require_ftps_session_reuse
        self._cloud_chroot_locked = cloud_chroot_locked
        self._jpeg_bytes = jpeg_bytes

        self._tls_cert: EphemeralTLSCert | None = None
        self.ftps: MockImplicitFTPSServer | None = None
        self.mqtt: MockBambuMQTTBroker | None = None
        self.rtsps: MockRTSPSCameraServer | None = None
        self.tls6000: MockTLS6000CameraServer | None = None
        self.ssdp: MockBambuSSDPServer | None = None

        self.ftps_port: int = 0
        self.mqtt_port: int = 0
        self.rtsps_port: int = 0
        self.tls6000_port: int = 0
        self.ssdp_port: int = 0
        self._started = False

    @property
    def cert_path(self) -> Path:
        if self._tls_cert is None:
            raise RuntimeError("MockBambuP2SHarness has not been started")
        return self._tls_cert.cert_path

    @property
    def key_path(self) -> Path:
        if self._tls_cert is None:
            raise RuntimeError("MockBambuP2SHarness has not been started")
        return self._tls_cert.key_path

    @property
    def rtsps_camera_port(self) -> int:
        return self.rtsps_port

    @property
    def tls6000_camera_port(self) -> int:
        return self.tls6000_port

    @property
    def uploaded_files(self) -> dict[str, bytes]:
        return self.ftps.uploaded_files if self.ftps is not None else {}

    @property
    def received_requests(self) -> list[dict[str, Any]]:
        return self.mqtt.received_requests if self.mqtt is not None else []

    @property
    def received_project_files(self) -> list[dict[str, Any]]:
        return self.mqtt.received_project_files if self.mqtt is not None else []

    @property
    def received_controls(self) -> list[dict[str, Any]]:
        return self.mqtt.received_controls if self.mqtt is not None else []

    @property
    def unsigned_dropped_commands(self) -> list[dict[str, Any]]:
        return self.mqtt.unsigned_dropped_commands if self.mqtt is not None else []

    def start(self) -> MockBambuP2SHarness:
        """Generate ephemeral TLS cert and start all 5 protocol servers."""
        if self._started:
            return self
        self._tls_cert = generate_ephemeral_tls_cert(serial=self.serial)

        self.rtsps = MockRTSPSCameraServer(
            cert_path=self._tls_cert.cert_path,
            key_path=self._tls_cert.key_path,
            access_code=self.access_code,
            jpeg_bytes=self._jpeg_bytes,
        )
        self.rtsps_port = self.rtsps.start()

        self.tls6000 = MockTLS6000CameraServer(
            cert_path=self._tls_cert.cert_path,
            key_path=self._tls_cert.key_path,
            access_code=self.access_code,
            jpeg_bytes=self._jpeg_bytes,
        )
        self.tls6000_port = self.tls6000.start()

        self.ftps = MockImplicitFTPSServer(
            cert_path=self._tls_cert.cert_path,
            key_path=self._tls_cert.key_path,
            access_code=self.access_code,
            require_session_reuse=self._require_ftps_session_reuse,
            cloud_chroot_locked=self._cloud_chroot_locked,
        )
        self.ftps_port = self.ftps.start()

        self.mqtt = MockBambuMQTTBroker(
            cert_path=self._tls_cert.cert_path,
            key_path=self._tls_cert.key_path,
            serial=self.serial,
            access_code=self.access_code,
            rtsps_port=self.rtsps_port,
            developer_mode=self._developer_mode,
        )
        self.mqtt_port = self.mqtt.start()

        self.ssdp = MockBambuSSDPServer(
            serial=self.serial,
            printer_name=self.printer_name,
            model_id=self.model_id,
            connect_mode=self.connect_mode,
        )
        self.ssdp_port = self.ssdp.start()

        self._started = True
        return self

    def stop(self) -> None:
        """Stop all 5 protocol servers and clean up ephemeral TLS cert directory."""
        for srv in (self.ssdp, self.mqtt, self.ftps, self.tls6000, self.rtsps):
            if srv is not None:
                try:
                    srv.stop()
                except Exception:
                    pass
        self.ssdp = None
        self.mqtt = None
        self.ftps = None
        self.tls6000 = None
        self.rtsps = None

        if self._tls_cert is not None:
            self._tls_cert.cleanup()
            self._tls_cert = None
        self._started = False

    def close(self) -> None:
        """Alias for ``stop()``."""
        self.stop()

    def __enter__(self) -> MockBambuP2SHarness:
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # Configuration & Convenience Delegation Methods
    # ------------------------------------------------------------------

    def infer_camera_protocol(self, printer_model: str | None = None) -> str:
        target = (printer_model or self.printer_model).strip().lower()
        if target in _TLS_6000_MODEL_TOKENS:
            return "tls_6000"
        return "rtsps_322"

    def camera_port_for_protocol(self, camera_protocol: str | None = None) -> int:
        proto = camera_protocol or self.infer_camera_protocol()
        if proto == "tls_6000":
            return self.tls6000_port
        return self.rtsps_port

    def set_model(
        self,
        printer_model: str,
        model_id: str,
        printer_name: str | None = None,
    ) -> None:
        """Switch simulated printer model metadata across harness and SSDP responder."""
        self.printer_model = printer_model
        self.model_id = model_id
        if printer_name is not None:
            self.printer_name = printer_name
        if self.ssdp is not None:
            self.ssdp.model_id = model_id
            if printer_name is not None:
                self.ssdp.printer_name = printer_name

    def set_developer_mode(self, enabled: bool) -> None:
        self._developer_mode = enabled
        if self.mqtt is not None:
            self.mqtt.set_developer_mode(enabled)

    def set_ams_trays(self, trays: list[dict[str, Any]] | None, ams_id: int = 0) -> None:
        if self.mqtt is not None:
            self.mqtt.set_ams_trays(trays, ams_id=ams_id)

    def set_external_spool(
        self,
        tray_type: str | None = "PLA",
        color: str = "00AE42FF",
        remain: int = -1,
        nozzle_temp_min: int = 190,
        nozzle_temp_max: int = 240,
    ) -> None:
        if self.mqtt is not None:
            self.mqtt.set_external_spool(
                tray_type=tray_type,
                color=color,
                remain=remain,
                nozzle_temp_min=nozzle_temp_min,
                nozzle_temp_max=nozzle_temp_max,
            )

    def inject_hms_fault(self, attr: int, code: int) -> None:
        if self.mqtt is not None:
            self.mqtt.inject_hms_fault(attr, code)

    def clear_hms_faults(self) -> None:
        if self.mqtt is not None:
            self.mqtt.clear_hms_faults()

    def set_gcode_state(self, gcode_state: str, **kwargs: Any) -> None:
        if self.mqtt is not None:
            self.mqtt.set_gcode_state(gcode_state, **kwargs)

    def env_vars(
        self,
        camera_protocol: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Return environment variable overrides wiring plugin subprocesses to loopback ports."""
        cam_port = self.camera_port_for_protocol(camera_protocol)
        env = {
            "BAMBU_LAN_ACCESS_CODE": self.access_code,
            "BAMBU_FTPS_PORT": str(self.ftps_port),
            "BAMBU_MQTT_PORT": str(self.mqtt_port),
            "BAMBU_CAMERA_PORT": str(cam_port),
            "BAMBU_RTSPS_PORT": str(self.rtsps_port),
            "BAMBU_TLS_CAMERA_PORT": str(self.tls6000_port),
            "BAMBU_SSDP_PORT": str(self.ssdp_port),
        }
        if extra:
            env.update(extra)
        return env

    def configure_args(
        self,
        *,
        printer_id: str = "default",
        printer_model: str | None = None,
        transport_mode: str = "lan_direct",
        ams_enabled: bool = True,
        nozzle_diameter_mm: float = 0.4,
        access_code_env: str = "BAMBU_LAN_ACCESS_CODE",
        camera_protocol: str | None = None,
        include_ports: bool = True,
    ) -> dict[str, Any]:
        """Build ``bambu_configure_printer`` argument dict conforming to PROJECT.md § 4 #2."""
        eff_model = printer_model or self.printer_model
        proto = camera_protocol or self.infer_camera_protocol(eff_model)
        args: dict[str, Any] = {
            "printer_id": printer_id,
            "printer_model": eff_model,
            "transport_mode": transport_mode,
            "printer_ip": "127.0.0.1",
            "serial": self.serial,
            "access_code_env": access_code_env,
            "ams_enabled": ams_enabled,
            "nozzle_diameter_mm": nozzle_diameter_mm,
        }
        if include_ports:
            args["ftps_port"] = self.ftps_port
            args["mqtt_port"] = self.mqtt_port
            args["camera_port"] = self.camera_port_for_protocol(proto)
        return args

    def reset_recorded(self) -> None:
        """Reset all recorded uploads, MQTT packets, auth counters, and fault flags."""
        for srv in (self.ftps, self.mqtt, self.rtsps, self.tls6000, self.ssdp):
            if srv is not None:
                srv.reset_recorded()
