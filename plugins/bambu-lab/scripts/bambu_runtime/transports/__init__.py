"""M4 Multi-Transport Bambu Lab Connectivity (SSDP, Implicit FTPS :990, TLS MQTT :8883, Camera :322/:6000, Local Bridge, Air-Gap & Calibration)."""

from __future__ import annotations

from .camera_client import (
    capture_printer_camera_snapshot,
    capture_rtsps_322_jpeg_snapshot,
    capture_tls_6000_jpeg_snapshot,
)
from .errors import TransportError
from .ftps_client import BambuImplicitFTP_TLS, sanitize_remote_3mf_filename, upload_gcode_3mf_via_ftps
from .mqtt_client import (
    BambuMqttSession,
    MQTT_SIGNATURE_REQUIRED_BIT,
    build_control_print_mqtt_command,
    build_project_file_mqtt_command,
    decode_hms_faults,
    deep_merge_bambu_state,
    parse_mqtt_print_dict_to_live_state,
    validate_ams_and_printer_preflight,
)
from .offline_and_outcomes import (
    capture_camera_snapshot_for_printer,
    configure_printer_profile,
    control_active_print,
    export_offline_3mf_bundle,
    get_printer_live_state,
    load_verified_receipt,
    record_empirical_print_outcome,
    start_verified_print,
)
from .ssdp_discovery import (
    discover_bambu_printers,
    extract_bambu_serial_from_der_cert,
    infer_model_from_serial,
    probe_bambu_tls_printer,
)

__all__ = [
    "BambuImplicitFTP_TLS",
    "BambuMqttSession",
    "MQTT_SIGNATURE_REQUIRED_BIT",
    "TransportError",
    "build_control_print_mqtt_command",
    "build_project_file_mqtt_command",
    "capture_camera_snapshot_for_printer",
    "capture_printer_camera_snapshot",
    "capture_rtsps_322_jpeg_snapshot",
    "capture_tls_6000_jpeg_snapshot",
    "configure_printer_profile",
    "control_active_print",
    "decode_hms_faults",
    "deep_merge_bambu_state",
    "discover_bambu_printers",
    "export_offline_3mf_bundle",
    "extract_bambu_serial_from_der_cert",
    "get_printer_live_state",
    "infer_model_from_serial",
    "load_verified_receipt",
    "parse_mqtt_print_dict_to_live_state",
    "probe_bambu_tls_printer",
    "record_empirical_print_outcome",
    "sanitize_remote_3mf_filename",
    "start_verified_print",
    "upload_gcode_3mf_via_ftps",
    "validate_ams_and_printer_preflight",
]
