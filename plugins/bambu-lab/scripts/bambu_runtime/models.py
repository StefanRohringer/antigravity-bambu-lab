"""Shared Pydantic v2 data models and interface contracts for bambu-lab (M1-M5).

IMPORTANT INVARIANT:
This module MUST only import Python standard-library modules and `pydantic`
(preinstalled globally) so that `env_bootstrap.py` and `secret_store.py` execute
quickly without requiring `${PLUGIN_DATA}/venv`.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

try:
    from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

    HAS_PYDANTIC = True
except ModuleNotFoundError:  # pragma: no cover - exercised under bare-stdlib venv subprocesses
    HAS_PYDANTIC = False

    class ValidationError(ValueError):  # type: ignore[no-redef]
        """Pure-stdlib validation error matching Pydantic error semantics when `pydantic` is absent."""

    def ConfigDict(**kwargs: Any) -> dict[str, Any]:  # type: ignore[no-redef]  # noqa: N802
        return dict(kwargs)

    class _BeforeValidator:
        def __init__(self, func: Callable[[Any], Any]) -> None:
            self.func = func

    def BeforeValidator(func: Callable[[Any], Any]) -> Any:  # type: ignore[no-redef]  # noqa: N802
        return _BeforeValidator(func)

    _STDLIB_MISSING = object()

    class _FieldInfo:
        def __init__(
            self,
            *,
            default: Any = _STDLIB_MISSING,
            default_factory: Callable[[], Any] | None = None,
            annotation: str = "Any",
        ) -> None:
            self.default = default
            self.default_factory = default_factory
            self.annotation = annotation

        def is_required(self) -> bool:
            return self.default is _STDLIB_MISSING and self.default_factory is None

        def get_default(self) -> Any:
            if self.default_factory is not None:
                return self.default_factory()
            return copy.deepcopy(self.default)

    def Field(  # type: ignore[no-redef]  # noqa: N802
        *,
        default: Any = _STDLIB_MISSING,
        default_factory: Callable[[], Any] | None = None,
        **_: Any,
    ) -> Any:
        return _FieldInfo(default=default, default_factory=default_factory)

    def model_validator(*, mode: str = "after") -> Callable[[Any], Any]:  # type: ignore[no-redef]
        def _decorator(func: Any) -> Any:
            target = func.__func__ if isinstance(func, classmethod) else func
            setattr(target, "__bambu_validator_mode__", mode)
            return func

        return _decorator

    def _split_top_level_type_expr(expr: str, sep: str) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        depth_sq = 0
        depth_par = 0
        quote_ch: str | None = None
        i = 0
        n = len(expr)
        sep_len = len(sep)
        while i < n:
            ch = expr[i]
            if quote_ch is not None:
                buf.append(ch)
                if ch == quote_ch and (i == 0 or expr[i - 1] != "\\"):
                    quote_ch = None
                i += 1
                continue
            if ch in ("'", '"'):
                quote_ch = ch
                buf.append(ch)
                i += 1
                continue
            if ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq = max(0, depth_sq - 1)
            elif ch == "(":
                depth_par += 1
            elif ch == ")":
                depth_par = max(0, depth_par - 1)
            elif depth_sq == 0 and depth_par == 0 and expr[i : i + sep_len] == sep:
                parts.append("".join(buf))
                buf = []
                i += sep_len
                continue
            buf.append(ch)
            i += 1
        parts.append("".join(buf))
        return parts

    def _stdlib_coerce_value(ann_str: str, val: Any) -> Any:
        ann = ann_str.strip()
        if not ann or ann == "Any":
            return val

        if ann.startswith("Annotated[") and ann.endswith("]"):
            ann_parts = _split_top_level_type_expr(ann[10:-1], ",")
            inner_ann = ann_parts[0].strip()
            cur = val
            for meta_expr in ann_parts[1:]:
                m = re.fullmatch(r"BeforeValidator\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", meta_expr.strip())
                if m:
                    fn = globals().get(m.group(1))
                    if callable(fn):
                        try:
                            cur = fn(cur)
                        except (ValueError, TypeError, OverflowError) as exc:
                            raise ValidationError(str(exc)) from exc
            return _stdlib_coerce_value(inner_ann, cur)

        if ann == "StrPath":
            coerced_p = _pathlike_to_str(val)
            if not isinstance(coerced_p, str):
                raise ValidationError(f"Expected string path, got {type(coerced_p).__name__}")
            return coerced_p

        if ann == "CoercedStr":
            coerced_s = _coerce_str(val)
            if not isinstance(coerced_s, str):
                raise ValidationError(f"Expected string, got {type(coerced_s).__name__}")
            return coerced_s

        if ann == "CoercedInt":
            try:
                coerced_i = _coerce_int(val)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValidationError(str(exc)) from exc
            if isinstance(coerced_i, bool) or not isinstance(coerced_i, int):
                raise ValidationError(f"Expected integer, got {val!r}")
            return int(coerced_i)

        if ann == "TransportMode":
            if not isinstance(val, str) or val not in TRANSPORT_MODES:
                raise ValidationError(f"Expected one of {TRANSPORT_MODES}, got {val!r}")
            return val

        if ann == "ProjectFileUrlScheme":
            if not isinstance(val, str) or val not in ("ftp", "sdcard"):
                raise ValidationError(f"Expected 'ftp' or 'sdcard', got {val!r}")
            return val

        if ann == "CameraProtocol":
            if not isinstance(val, str) or val not in ("rtsps_322", "tls_6000"):
                raise ValidationError(f"Expected 'rtsps_322' or 'tls_6000', got {val!r}")
            return val

        if ann == "HmsSeverity":
            if not isinstance(val, str) or val not in ("fatal", "serious", "common", "info", "unknown"):
                raise ValidationError(f"Invalid HmsSeverity {val!r}")
            return val

        union_branches = _split_top_level_type_expr(ann, "|")
        if len(union_branches) > 1:
            trimmed = [b.strip() for b in union_branches]
            if "None" in trimmed and val is None:
                return None
            last_err: ValidationError | None = None
            for branch in trimmed:
                if branch == "None":
                    continue
                try:
                    return _stdlib_coerce_value(branch, val)
                except ValidationError as exc:
                    last_err = exc
            raise last_err or ValidationError(f"Value {val!r} did not match union {ann}")

        if ann.startswith("Literal[") and ann.endswith("]"):
            raw_lits = _split_top_level_type_expr(ann[8:-1], ",")
            allowed_lits = {item.strip().strip("'\"") for item in raw_lits if item.strip()}
            if not isinstance(val, str) or val not in allowed_lits:
                raise ValidationError(f"Expected Literal in {sorted(allowed_lits)}, got {val!r}")
            return val

        if ann == "None":
            if val is None:
                return None
            raise ValidationError(f"Expected None, got {val!r}")

        if ann == "Path":
            if isinstance(val, Path):
                return val
            if not isinstance(val, bool) and isinstance(val, (str, os.PathLike)):
                return Path(os.fspath(val))
            raise ValidationError(f"Expected Path or str, got {type(val).__name__}")

        if ann == "bool":
            if isinstance(val, bool):
                return val
            if isinstance(val, int) and val in (0, 1):
                return bool(val)
            if isinstance(val, str) and val.strip().lower() in ("true", "false", "1", "0"):
                return val.strip().lower() in ("true", "1")
            raise ValidationError(f"Expected bool, got {val!r}")

        if ann == "int":
            if _is_bool_like(val) or isinstance(val, bool):
                raise ValidationError("Boolean value is not a valid integer")
            if isinstance(val, int):
                return int(val)
            if isinstance(val, float):
                if not math.isfinite(val) or not val.is_integer():
                    raise ValidationError(f"Expected integer, got {val!r}")
                return int(val)
            if isinstance(val, str) and val.strip():
                try:
                    return int(val.strip())
                except ValueError as exc:
                    raise ValidationError(f"Expected integer, got {val!r}") from exc
            raise ValidationError(f"Expected integer, got {val!r}")

        if ann == "float":
            if _is_bool_like(val) or isinstance(val, bool):
                raise ValidationError("Boolean value is not a valid float")
            if isinstance(val, (int, float, str)):
                try:
                    f = float(val)
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValidationError(f"Expected finite float, got {val!r}") from exc
                if not math.isfinite(f):
                    raise ValidationError(f"Non-finite float {val!r} is not allowed")
                return f
            raise ValidationError(f"Expected float, got {val!r}")

        if ann == "str":
            if isinstance(val, str):
                return val
            raise ValidationError(f"Expected str, got {type(val).__name__}")

        if ann.startswith("list[") and ann.endswith("]"):
            if not isinstance(val, (list, tuple)):
                raise ValidationError(f"Expected list, got {type(val).__name__}")
            inner = ann[5:-1].strip()
            return [_stdlib_coerce_value(inner, item) for item in val]

        if ann.startswith("tuple[") and ann.endswith("]"):
            if not isinstance(val, (list, tuple)):
                raise ValidationError(f"Expected tuple/list, got {type(val).__name__}")
            elem_types = [t.strip() for t in _split_top_level_type_expr(ann[6:-1], ",")]
            if len(elem_types) == 2 and elem_types[1] == "...":
                return tuple(_stdlib_coerce_value(elem_types[0], item) for item in val)
            if len(val) != len(elem_types):
                raise ValidationError(f"Expected {len(elem_types)}-tuple, got length {len(val)}")
            return tuple(_stdlib_coerce_value(et, item) for et, item in zip(elem_types, val))

        if ann.startswith("dict[") and ann.endswith("]"):
            if not isinstance(val, Mapping):
                raise ValidationError(f"Expected dict, got {type(val).__name__}")
            kv = [t.strip() for t in _split_top_level_type_expr(ann[5:-1], ",")]
            kt, vt = (kv[0], kv[1]) if len(kv) == 2 else ("Any", "Any")
            return {_stdlib_coerce_value(kt, k): _stdlib_coerce_value(vt, v) for k, v in val.items()}

        target_cls = globals().get(ann)
        if isinstance(target_cls, type) and issubclass(target_cls, BaseModel):
            if isinstance(val, target_cls):
                return val
            if isinstance(val, Mapping):
                return target_cls.model_validate(val)
            raise ValidationError(f"Expected {ann}, got {type(val).__name__}")

        return val

    def _stdlib_dump_node(node: Any, *, json_mode: bool) -> Any:
        if isinstance(node, BaseModel):
            return node.model_dump(mode="json" if json_mode else "python")
        if json_mode and isinstance(node, os.PathLike):
            return os.fspath(node)
        if isinstance(node, float):
            if json_mode and not math.isfinite(node):
                raise ValidationError(f"Non-finite float {node!r} cannot be serialized to JSON")
            return node
        if isinstance(node, Mapping):
            if json_mode:
                return {str(_stdlib_dump_node(k, json_mode=True)): _stdlib_dump_node(v, json_mode=True) for k, v in node.items()}
            return {k: _stdlib_dump_node(v, json_mode=False) for k, v in node.items()}
        if isinstance(node, list):
            return [_stdlib_dump_node(x, json_mode=json_mode) for x in node]
        if isinstance(node, tuple):
            items = [_stdlib_dump_node(x, json_mode=json_mode) for x in node]
            return items if json_mode else tuple(items)
        if isinstance(node, (set, frozenset)):
            items = [_stdlib_dump_node(x, json_mode=json_mode) for x in node]
            return items if json_mode else type(node)(items)
        return node

    class _StdlibModelMeta(type):
        def __new__(mcls, name: str, bases: tuple[type, ...], namespace: dict[str, Any]) -> Any:
            cls = super().__new__(mcls, name, bases, namespace)
            fields: dict[str, _FieldInfo] = {}
            before_vals: list[str] = []
            after_vals: list[str] = []
            for base in reversed(cls.__mro__):
                base_anns = base.__dict__.get("__annotations__", {})
                for fname, fann in base_anns.items():
                    if fname in ("model_config", "model_fields") or fname.startswith("_"):
                        continue
                    ann_str = fann if isinstance(fann, str) else getattr(fann, "__name__", "Any")
                    if fname in base.__dict__:
                        raw_default = base.__dict__[fname]
                        if isinstance(raw_default, _FieldInfo):
                            fields[fname] = _FieldInfo(
                                default=raw_default.default,
                                default_factory=raw_default.default_factory,
                                annotation=ann_str,
                            )
                        else:
                            fields[fname] = _FieldInfo(default=raw_default, annotation=ann_str)
                    elif fname not in fields:
                        fields[fname] = _FieldInfo(annotation=ann_str)
                for attr_name, attr_obj in base.__dict__.items():
                    raw_fn = attr_obj.__func__ if isinstance(attr_obj, classmethod) else attr_obj
                    v_mode = getattr(raw_fn, "__bambu_validator_mode__", None)
                    if v_mode == "before" and attr_name not in before_vals:
                        before_vals.append(attr_name)
                    elif v_mode == "after" and attr_name not in after_vals:
                        after_vals.append(attr_name)
            for fname in list(namespace.keys()):
                if fname in fields and isinstance(namespace[fname], _FieldInfo):
                    delattr(cls, fname)
            cls.model_fields = fields  # type: ignore[attr-defined]
            cls._stdlib_before_validators = tuple(before_vals)  # type: ignore[attr-defined]
            cls._stdlib_after_validators = tuple(after_vals)  # type: ignore[attr-defined]
            return cls

    class BaseModel(metaclass=_StdlibModelMeta):  # type: ignore[no-redef]
        """Pure-stdlib Pydantic v2-compatible model base when `pydantic` is not installed."""

        model_fields: dict[str, _FieldInfo] = {}
        _stdlib_before_validators: tuple[str, ...] = ()
        _stdlib_after_validators: tuple[str, ...] = ()

        def __init__(self, **data: Any) -> None:
            raw: Any = dict(data)
            for b_name in self._stdlib_before_validators:
                try:
                    raw = getattr(type(self), b_name)(raw)
                except ValidationError:
                    raise
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValidationError(str(exc)) from exc
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Expected mapping for {type(self).__name__}, got {type(raw).__name__}")
            raw_dict = dict(raw)

            fset = {k for k in raw_dict if k in self.model_fields}
            object.__setattr__(self, "model_fields_set", fset)

            for fname, finfo in self.model_fields.items():
                if fname in raw_dict:
                    coerced = _stdlib_coerce_value(finfo.annotation, raw_dict[fname])
                else:
                    if finfo.is_required():
                        raise ValidationError(f"Missing required field '{fname}' on {type(self).__name__}")
                    coerced = _stdlib_coerce_value(finfo.annotation, finfo.get_default())
                object.__setattr__(self, fname, coerced)

            extra_dict: dict[str, Any] = {}
            for k, v in raw_dict.items():
                if k not in self.model_fields:
                    extra_dict[str(k)] = v
                    if not hasattr(type(self), str(k)):
                        object.__setattr__(self, str(k), v)
            object.__setattr__(self, "__pydantic_extra__", extra_dict)

            for a_name in self._stdlib_after_validators:
                try:
                    getattr(self, a_name)()
                except ValidationError:
                    raise
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValidationError(str(exc)) from exc

        @classmethod
        def model_validate(cls, obj: Any) -> Any:
            if isinstance(obj, cls):
                return cls(**obj.model_dump())
            if isinstance(obj, Mapping):
                return cls(**dict(obj))
            raise ValidationError(f"{cls.__name__}.model_validate expected dict, got {type(obj).__name__}")

        @classmethod
        def model_validate_json(cls, raw_json: str | bytes | bytearray) -> Any:
            try:
                text = raw_json.decode("utf-8") if isinstance(raw_json, (bytes, bytearray)) else raw_json
                parsed = json.loads(
                    text,
                    parse_constant=lambda c: (_ for _ in ()).throw(ValidationError(f"Non-finite JSON constant {c}")),
                )
            except ValidationError:
                raise
            except Exception as exc:
                raise ValidationError(f"Invalid JSON for {cls.__name__}: {exc}") from exc
            return cls.model_validate(parsed)

        def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
            json_mode = mode == "json"
            out: dict[str, Any] = {}
            for fname in self.model_fields:
                out[fname] = _stdlib_dump_node(getattr(self, fname), json_mode=json_mode)
            extra = getattr(self, "__pydantic_extra__", None) or {}
            for ek, ev in extra.items():
                out[str(ek)] = _stdlib_dump_node(ev, json_mode=json_mode)
            return out

        def model_dump_json(self, *, indent: int | None = None) -> str:
            dumped = self.model_dump(mode="json")
            try:
                return json.dumps(dumped, indent=indent, allow_nan=False)
            except ValueError as exc:
                raise ValidationError(f"Non-finite value in {type(self).__name__} JSON dump") from exc

        def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Any:
            base = self.model_dump(mode="python")
            if deep:
                base = copy.deepcopy(base)
            if update:
                base.update(dict(update))
            return type(self).model_validate(base)

        def __eq__(self, other: object) -> bool:
            if type(self) is not type(other):
                return False
            other_m: Any = other
            for fname in self.model_fields:
                if getattr(self, fname) != getattr(other_m, fname):
                    return False
            return getattr(self, "__pydantic_extra__", {}) == getattr(other_m, "__pydantic_extra__", {})

        def __repr__(self) -> str:
            parts = [f"{k}={getattr(self, k)!r}" for k in self.model_fields]
            for ek, ev in (getattr(self, "__pydantic_extra__", None) or {}).items():
                parts.append(f"{ek}={ev!r}")
            return f"{type(self).__name__}({', '.join(parts)})"

# ---------------------------------------------------------------------------
# Canonical Constants & Enumerations
# ---------------------------------------------------------------------------

DEFAULT_PRINTER_ID: str = "default"
DEFAULT_PRINTER_MODEL: str = "Bambu Lab P2S"
DEFAULT_PRINTER_MODEL_ID: str = "N7"
REDACTED_PLACEHOLDER: str = "[REDACTED]"
EXTERNAL_SPOOL_TRAY_ID: int = 254

PRINTABILITY_CHECK_IDS: tuple[str, ...] = (
    "non_empty_clean",
    "manifold_watertight",
    "positive_volume",
    "unit_scale_sanity",
    "build_envelope_fit",
    "bed_adhesion_stability",
    "overhang_and_bridges",
    "min_wall_thickness",
    "assembly_clearance",
    "multicolor_3mf_extruders",
)

FORENSIC_3MF_CHECK_IDS: tuple[str, ...] = (
    "zip_and_required_entries",
    "gcode_md5_integrity",
    "xml_metadata_sanitization",
    "weight_and_filament_metrics",
    "printer_model_and_nozzle_match",
    "build_volume_and_outside_flag",
    "mesh_manifold_and_flow_plausibility",
    "thermal_and_bed_safety_bounds",
    "plate_preview_thumbnail",
    "gcode_start_end_completeness",
)

PART_INTENT_ARCHETYPES: tuple[str, ...] = (
    "draft",
    "standard",
    "structural",
    "fine_detail",
    "flexible_tpu",
    "high_temp_engineering",
    "watertight_container",
    "multi_color_batch",
)

TRANSPORT_MODES: tuple[str, ...] = (
    "lan_direct",
    "local_bridge",
    "offline_3mf",
    "cloud_readonly",
)

SLICER_BACKENDS: tuple[str, ...] = (
    "bambu_studio_cli",
    "orca_slicer_cli",
    "builtin_planar_slicer",
)

GCODE_STATES: tuple[str, ...] = (
    "IDLE",
    "PREPARE",
    "RUNNING",
    "PAUSE",
    "FINISH",
    "FAILED",
    "OFFLINE",
)

MODEL_NAME_TO_ID: dict[str, str] = {
    "bambu lab p2s": "N7",
    "p2s": "N7",
    "n7": "N7",
    "bambu lab x1 carbon": "BL-P001",
    "bambu lab x1c": "BL-P001",
    "x1 carbon": "BL-P001",
    "x1c": "BL-P001",
    "bl-p001": "BL-P001",
    "bambu lab x1": "BL-P002",
    "x1": "BL-P002",
    "bl-p002": "BL-P002",
    "bambu lab x1e": "C13",
    "x1e": "C13",
    "c13": "C13",
    "bambu lab p1s": "C12",
    "p1s": "C12",
    "c12": "C12",
    "bambu lab p1p": "C11",
    "p1p": "C11",
    "c11": "C11",
    "bambu lab a1": "N2S",
    "a1": "N2S",
    "n2s": "N2S",
    "bambu lab a1 mini": "N1",
    "a1 mini": "N1",
    "a1mini": "N1",
    "n1": "N1",
    "bambu lab h2s": "O1S",
    "h2s": "O1S",
    "o1s": "O1S",
    "bambu lab h2d": "O1D",
    "bambu lab h2d pro": "O1D",
    "h2d": "O1D",
    "h2d pro": "O1D",
    "o1d": "O1D",
}

_SORTED_MODEL_PREFIXES: tuple[tuple[str, str], ...] = tuple(
    sorted(
        ((k, v) for k, v in MODEL_NAME_TO_ID.items() if len(k) >= 3),
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
)

FORBIDDEN_RAW_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "access_code",
        "lan_access_code",
        "bambu_lan_access_code",
        "bridge_token",
        "bambu_bridge_token",
        "cloud_token",
        "bambu_cloud_token",
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "bearer_token",
        "token",
        "authorization",
        "proxy-authorization",
        "proxy_authorization",
        "x-api-key",
        "x_api_key",
        "x-auth-token",
        "x_auth_token",
    }
)

_PRESERVED_NON_SECRET_KEY_NAMES: frozenset[str] = frozenset(
    {
        "access_code_env",
        "bridge_token_env",
        "cloud_token_env",
        "has_access_code",
        "has_bridge_token",
        "has_cloud_token",
        "has_vaulted_access_code",
        "has_vaulted_bridge_token",
        "has_vaulted_cloud_token",
        "secret_configured",
    }
)

_SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    "_access_code",
    "_secret",
    "_password",
    "_passwd",
    "_token",
    "_apikey",
    "_api_key",
    "_auth",
)

_BRACKETED_IPV6_RE = re.compile(r"^\[([^\]]+)\](?::([0-9]+))?$")


def _is_ascii_digits(s: str) -> bool:
    """Return True iff non-empty string `s` consists strictly of ASCII decimal digits 0-9."""
    return bool(s) and s.isascii() and s.isdigit()


def is_sensitive_secret_key(field_name: str) -> bool:
    """Return True if `field_name` denotes a raw credential/secret key rather than safe metadata."""
    raw = field_name.strip().lower()
    if not raw:
        return False
    norm = re.sub(r"[-\s]+", "_", raw)
    if (
        raw in _PRESERVED_NON_SECRET_KEY_NAMES
        or norm in _PRESERVED_NON_SECRET_KEY_NAMES
        or norm.endswith("_env")
        or norm.startswith("has_")
        or norm.endswith("_configured")
    ):
        return False
    if raw in FORBIDDEN_RAW_SECRET_KEYS or norm in FORBIDDEN_RAW_SECRET_KEYS:
        return True
    if norm.endswith(_SENSITIVE_KEY_SUFFIXES):
        return True
    return False


def _scrub_nested_model_secrets(node: Any) -> Any:
    """Recursively redact sensitive credential keys inside nested dicts/lists on configuration models."""
    if isinstance(node, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in node.items():
            if isinstance(k, str) and is_sensitive_secret_key(k):
                cleaned[k] = REDACTED_PLACEHOLDER if v not in (None, "") else v
            else:
                cleaned[k] = _scrub_nested_model_secrets(v)
        return cleaned
    if isinstance(node, list):
        return [_scrub_nested_model_secrets(x) for x in node]
    if isinstance(node, tuple):
        return tuple(_scrub_nested_model_secrets(x) for x in node)
    if isinstance(node, (set, frozenset)):
        return [_scrub_nested_model_secrets(x) for x in node]
    return node

TransportMode = Literal["lan_direct", "local_bridge", "offline_3mf", "cloud_readonly"]
ProjectFileUrlScheme = Literal["ftp", "sdcard"]
CameraProtocol = Literal["rtsps_322", "tls_6000"]
HmsSeverity = Literal["fatal", "serious", "common", "info", "unknown"]


# ---------------------------------------------------------------------------
# Pure Utility & Coercion Functions
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    """Return current UTC timestamp as ISO-8601 string ending with 'Z'."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mask_serial(serial: str | None) -> str:
    """Return zero-leak masked printer serial number (e.g. '01P***456')."""
    if not serial or not serial.strip():
        return "[UNCONFIGURED]"
    s = serial.strip()
    if s.startswith("[") and s.endswith("]"):
        return s
    if "*" in s:
        return s
    if len(s) <= 6:
        return "***"
    return f"{s[:3]}***{s[-3:]}"


def infer_printer_model_id(
    printer_model_or_id: str,
    fallback: str = DEFAULT_PRINTER_MODEL_ID,
) -> str:
    """Resolve canonical Bambu model_id (e.g. 'N7', 'C12', 'BL-P001') from display name."""
    key = printer_model_or_id.strip().lower()
    if key in MODEL_NAME_TO_ID:
        return MODEL_NAME_TO_ID[key]
    for prefix, mid in _SORTED_MODEL_PREFIXES:
        if prefix in key:
            return mid
    return fallback


def _is_bool_like(v: object) -> bool:
    if isinstance(v, bool):
        return True
    cls = type(v)
    mod = getattr(cls, "__module__", "")
    if (mod == "numpy" or mod.startswith("numpy.")) and getattr(cls, "__name__", "") == "bool_":
        return True
    return False


def _unwrap_numpy_scalar(v: Any) -> Any:
    mod = getattr(type(v), "__module__", "")
    if (mod == "numpy" or mod.startswith("numpy.")) and hasattr(v, "item") and getattr(v, "ndim", 0) == 0:
        return v.item()
    return v


def format_duration_s(seconds: int | float) -> str:
    """Format duration in seconds into human-readable '1h 50m' / '12m 30s' / '45s'."""
    if _is_bool_like(seconds):
        raise ValueError("Boolean value is not a valid duration")
    seconds = _unwrap_numpy_scalar(seconds)
    if isinstance(seconds, bool):
        raise ValueError("Boolean value is not a valid duration")
    if isinstance(seconds, int):
        total = max(0, seconds)
    else:
        try:
            sec_f = float(seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Duration must be a finite number, got {seconds!r}") from exc
        if not math.isfinite(sec_f):
            raise ValueError(f"Duration must be a finite number, got {seconds!r}")
        total = max(0, int(round(sec_f)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s" if secs else f"{minutes}m"
    return f"{secs}s"


def parse_weight_grams(val: Any) -> Any:
    """Parse float/int or compact '41g' / '41,5 g' weight string into finite float grams."""
    if val is None:
        return None
    if _is_bool_like(val):
        raise ValueError("Boolean value is not a valid weight")
    val = _unwrap_numpy_scalar(val)
    if isinstance(val, bool):
        raise ValueError("Boolean value is not a valid weight")
    if isinstance(val, (int, float)):
        try:
            f = float(val)
        except OverflowError as exc:
            raise ValueError("Weight must be a finite number") from exc
        if not math.isfinite(f):
            raise ValueError("Weight must be a finite number")
        return f
    if isinstance(val, str):
        s = val.strip().lower().replace(",", ".")
        if not s:
            return None
        s = re.sub(r"\s*(grams?|gramm|g)$", "", s).strip()
        try:
            f = float(s)
        except OverflowError as exc:
            raise ValueError("Weight must be a finite number") from exc
        except ValueError:
            return val
        if not math.isfinite(f):
            raise ValueError("Weight must be a finite number")
        return f
    return val


def parse_duration_seconds(val: str | int | float | None) -> int | None:
    """Parse compact / natural duration ('1h50', '0h35', '1h 50m', '45m', '90s', '01:50', or minutes float) to seconds."""
    if val is None:
        return None
    if _is_bool_like(val):
        raise ValueError("Boolean value is not a valid duration")
    val = _unwrap_numpy_scalar(val)
    if isinstance(val, bool):
        raise ValueError("Boolean value is not a valid duration")
    if isinstance(val, (int, float)):
        try:
            f = float(val)
        except OverflowError as exc:
            raise ValueError("Duration must be a finite number") from exc
        if not math.isfinite(f):
            raise ValueError("Duration must be a finite number")
        total_sec = f * 60.0
        if not math.isfinite(total_sec):
            raise ValueError("Duration must be a finite number")
        return int(round(total_sec))
    if isinstance(val, str):
        s = val.strip().lower().replace(",", ".")
        if not s:
            return None
        colon_parts = s.split(":")
        if len(colon_parts) in (2, 3) and all(_is_ascii_digits(p.strip()) for p in colon_parts):
            nums = [int(p.strip()) for p in colon_parts]
            total_colon = nums[0] * 3600 + nums[1] * 60 + (nums[2] if len(nums) == 3 else 0)
            try:
                f_col = float(total_colon)
            except OverflowError as exc:
                raise ValueError("Duration must be a finite number") from exc
            if not math.isfinite(f_col):
                raise ValueError("Duration must be a finite number")
            return total_colon
        hm_bare = re.fullmatch(r"(\d+(?:\.\d+)?)\s*h\s*(\d+(?:\.\d+)?)", s)
        if hm_bare:
            h_val = float(hm_bare.group(1))
            m_val = float(hm_bare.group(2))
            total_hm = h_val * 3600.0 + m_val * 60.0
            if not (math.isfinite(h_val) and math.isfinite(m_val) and math.isfinite(total_hm)):
                raise ValueError("Duration must be a finite number")
            return int(round(total_hm))
        tokens = re.findall(
            r"(\d+(?:\.\d+)?)\s*(h(?:ours?|rs?)?|m(?:in(?:utes?|s)?)?|s(?:ec(?:onds?|s)?)?)",
            s,
        )
        if tokens and "".join(f"{n}{u}" for n, u in tokens) == re.sub(r"\s+", "", s):
            total = 0.0
            for num_s, unit in tokens:
                v = float(num_s)
                if not math.isfinite(v):
                    raise ValueError("Duration must be a finite number")
                if unit.startswith("h"):
                    total += v * 3600.0
                elif unit.startswith("m"):
                    total += v * 60.0
                else:
                    total += v
            if not math.isfinite(total):
                raise ValueError("Duration must be a finite number")
            return int(round(total))
        try:
            f_str = float(s)
        except OverflowError as exc:
            raise ValueError("Duration must be a finite number") from exc
        total_min_sec = f_str * 60.0
        if not (math.isfinite(f_str) and math.isfinite(total_min_sec)):
            raise ValueError("Duration must be a finite number")
        return int(round(total_min_sec))
    raise ValueError(f"Unsupported duration value: {val!r}")


def _pathlike_to_str(v: object) -> object:
    if isinstance(v, os.PathLike):
        return os.fspath(v)
    return v


def _coerce_str(v: object) -> object:
    if isinstance(v, os.PathLike):
        return os.fspath(v)
    if isinstance(v, (int, float, bool)):
        return str(v)
    return v


def _coerce_int(v: object) -> object:
    if _is_bool_like(v):
        raise ValueError("Boolean value is not a valid integer")
    mod = getattr(type(v), "__module__", "")
    if (mod == "numpy" or mod.startswith("numpy.")) and hasattr(v, "item") and getattr(v, "ndim", 0) == 0:
        v = v.item()
        if isinstance(v, bool):
            raise ValueError("Boolean value is not a valid integer")
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("Non-finite float is not a valid integer")
        return int(round(v))
    if isinstance(v, str):
        s = v.strip()
        if s:
            try:
                return int(s)
            except ValueError:
                try:
                    f = float(s)
                except (ValueError, OverflowError):
                    return v
                if not math.isfinite(f):
                    raise ValueError("Non-finite float is not a valid integer")
                return int(round(f))
    return v


def _coerce_str_list(v: object) -> object:
    if v is None:
        return []
    if isinstance(v, str):
        s = v.strip()
        return [s] if s else []
    return v


def _sanitize_numpy_values(v: Any) -> Any:
    """Convert numpy scalars/ndarrays (including dict keys and sets) to Python builtins without importing numpy."""
    if isinstance(v, BaseModel):
        return v
    mod = getattr(type(v), "__module__", "")
    if mod == "numpy" or mod.startswith("numpy."):
        if hasattr(v, "item") and getattr(v, "ndim", 0) == 0:
            return v.item()
        if hasattr(v, "tolist"):
            return _sanitize_numpy_values(v.tolist())
        if hasattr(v, "item"):
            return v.item()
    if isinstance(v, dict):
        return {_sanitize_numpy_values(k): _sanitize_numpy_values(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_sanitize_numpy_values(x) for x in v]
    if isinstance(v, tuple):
        if hasattr(v, "_fields"):
            return type(v)(*(_sanitize_numpy_values(x) for x in v))
        return tuple(_sanitize_numpy_values(x) for x in v)
    if isinstance(v, (set, frozenset)):
        return [_sanitize_numpy_values(x) for x in v]
    return v


StrPath = Annotated[str, BeforeValidator(_pathlike_to_str)]
CoercedStr = Annotated[str, BeforeValidator(_coerce_str)]
CoercedInt = Annotated[int, BeforeValidator(_coerce_int)]


# ---------------------------------------------------------------------------
# Base Contract Model
# ---------------------------------------------------------------------------


class BambuBaseModel(BaseModel):
    """Shared Pydantic v2 base model across M1-M5."""

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
        allow_inf_nan=False,
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_scientific_scalars(cls, data: Any) -> Any:
        return _sanitize_numpy_values(data)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-ready Python dict (Path -> str, tuple -> list)."""
        return self.model_dump(mode="json")

    def to_json(self, indent: int | None = 2) -> str:
        """Serialize to JSON text."""
        return self.model_dump_json(indent=indent)


# ---------------------------------------------------------------------------
# 1. Environment & Storage Layout (PROJECT.md §1)
# ---------------------------------------------------------------------------


class PluginPaths(BambuBaseModel):
    """Immutable PLUGIN_ROOT and mutable PLUGIN_DATA filesystem layout."""

    plugin_root: Path
    data_dir: Path
    venv_dir: Path
    secrets_dir: Path
    receipts_dir: Path
    work_dir: Path
    export_dir: Path
    history_file: Path
    printer_config_file: Path

    @model_validator(mode="before")
    @classmethod
    def _populate_default_subpaths(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw_dd = data.get("data_dir")
            if isinstance(raw_dd, (str, os.PathLike)):
                d = Path(raw_dd)
                out = dict(data)
                out.setdefault("venv_dir", d / "venv")
                out.setdefault("secrets_dir", d / "secrets")
                out.setdefault("receipts_dir", d / "receipts")
                out.setdefault("work_dir", d / "work")
                out.setdefault("export_dir", d / "druckdateien")
                out.setdefault("history_file", d / "print_history.jsonl")
                out.setdefault("printer_config_file", d / "printers.json")
                return out
        return data

    @property
    def bin_dir(self) -> Path:
        """Directory under PLUGIN_DATA searched for user-local CAD/Blender/Slicer binaries."""
        return self.data_dir / "bin"

    @classmethod
    def from_roots(cls, plugin_root: str | Path, data_dir: str | Path) -> PluginPaths:
        """Construct canonical PluginPaths from plugin_root and data_dir."""
        return cls(plugin_root=Path(plugin_root), data_dir=Path(data_dir))


# ---------------------------------------------------------------------------
# 2. Fleet Hardware Specification (PROJECT.md §2)
# ---------------------------------------------------------------------------


class PrinterModelSpec(BambuBaseModel):
    """Hardware envelope, preset defaults, and protocol capabilities for a Bambu model."""

    model_id: str
    canonical_name: str
    default_machine_preset: str
    default_process_preset: str
    default_filament_preset: str
    build_volume_mm: tuple[float, float, float] = (256.0, 256.0, 256.0)
    bed_exclude_zones_mm: list[tuple[float, float, float, float]] = Field(default_factory=list)
    supported_nozzles_mm: list[float] = Field(default_factory=lambda: [0.2, 0.4, 0.6, 0.8])
    default_bed_type: str = "Textured PEI Plate"
    unsupported_bed_types: list[str] = Field(default_factory=list)
    project_file_url_scheme: ProjectFileUrlScheme = "ftp"
    camera_protocol: CameraProtocol = "rtsps_322"
    uses_ams_mapping2: bool = True
    uses_integer_cali_flags: bool = True


# ---------------------------------------------------------------------------
# 3. CAD Normalization & 10-Point Printability QA (PROJECT.md §2 — M2)
# ---------------------------------------------------------------------------


class PrintabilityCheckItem(BambuBaseModel):
    """Single check item inside the 10-point geometric & bed-fit QA gate."""

    check_id: str
    name: str
    passed: bool
    value: Any = None
    threshold: CoercedStr = ""
    remediation_applied: str | None = None
    message: str = ""


class PrintabilityReport(BambuBaseModel):
    """Complete 10-point geometric, manifold, overhang, and bed-fit QA report."""

    passed: bool
    watertight: bool = False
    is_winding_consistent: bool = False
    volume_mm3: float = 0.0
    bbox_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    bed_contact_area_mm2: float = 0.0
    slenderness_ratio: float = 0.0
    overhang_area_ratio: float = 0.0
    max_overhang_vert_deg: float = 0.0
    floating_islands_count: CoercedInt = 0
    min_wall_thickness_mm: float = 0.0
    unit_scale_suspect: bool = False
    recommended_brim: bool = False
    recommended_supports: bool = False
    recommended_arachne: bool = False
    checks: list[PrintabilityCheckItem] = Field(default_factory=list)


class NormalizedModelArtifact(BambuBaseModel):
    """Normalized millimeter 3D artifact + 10-point QA + 6-panel visual contact sheet."""

    canonical_stl_path: StrPath
    canonical_3mf_path: StrPath
    step_path: StrPath | None = None
    source_format: str = "stl"
    part_name: str = "part"
    quantity: CoercedInt = 1
    printer_model: str = DEFAULT_PRINTER_MODEL
    auto_oriented: bool = False
    auto_repaired: bool = False
    printability: PrintabilityReport
    contact_sheet_png_path: StrPath = ""
    viewer_mesh_b64: str = ""


# ---------------------------------------------------------------------------
# 4. Slicing, 10-Point 3MF Forensics & Cryptographic Receipt (PROJECT.md §2 — M3)
# ---------------------------------------------------------------------------


class FilamentSlotRequirement(BambuBaseModel):
    """Per-slot filament usage and thermal bounds extracted from a sliced .gcode.3mf."""

    project_slot_1based: CoercedInt = 1
    filament_id: str = "GFA00"
    filament_type: str = "PLA"
    color_hex: str = "#00AE42"
    used_g: float = 0.0
    used_m: float = 0.0
    nozzle_temp_c: CoercedInt = 220
    bed_temp_c: CoercedInt = 55


class ForensicSliceReceipt(BambuBaseModel):
    """Cryptographic receipt persisted at ${PLUGIN_DATA}/receipts/<slice_sha256>.json."""

    slice_sha256: str
    gcode_3mf_path: StrPath
    gcode_md5: str
    plate_index: CoercedInt = 1
    printer_model: str = DEFAULT_PRINTER_MODEL
    printer_model_id: str = DEFAULT_PRINTER_MODEL_ID
    nozzle_diameter_mm: float = 0.4
    bed_type: str = "Textured PEI Plate"
    part_intent: str = "standard"
    slicer_backend_used: str = "builtin_planar_slicer"
    estimated_time_s: CoercedInt = 0
    estimated_weight_g: float = 0.0
    max_z_height_mm: float = 0.0
    bbox_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    support_used: bool = False
    brim_used: bool = False
    filaments: list[FilamentSlotRequirement] = Field(default_factory=list)
    preview_png_path: StrPath = ""
    workarounds_applied: list[str] = Field(default_factory=list)
    checks_passed: bool = False
    check_results: list[dict[str, Any]] = Field(default_factory=list)
    verified_at_utc: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _normalize_digests(self) -> ForensicSliceReceipt:
        self.slice_sha256 = self.slice_sha256.strip().lower()
        self.gcode_md5 = self.gcode_md5.strip().upper()
        return self

    @property
    def formatted_duration(self) -> str:
        return format_duration_s(self.estimated_time_s)


class SliceAuditResult(BambuBaseModel):
    """Result of bambu_auto_slice_and_audit, exposing both nested `receipt` and top-level convenience fields."""

    passed: bool = True
    checks_passed: bool = True
    receipt: ForensicSliceReceipt
    receipt_path: StrPath = ""
    slice_sha256: str = ""
    gcode_3mf_path: StrPath = ""
    preview_png_path: StrPath = ""
    printer_model: str = DEFAULT_PRINTER_MODEL
    printer_model_id: str = DEFAULT_PRINTER_MODEL_ID
    part_intent: str = "standard"
    slicer_backend_used: str = "builtin_planar_slicer"
    estimated_time_s: CoercedInt = 0
    estimated_weight_g: float = 0.0
    max_z_height_mm: float = 0.0
    bbox_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    support_used: bool = False
    brim_used: bool = False
    filaments: list[FilamentSlotRequirement] = Field(default_factory=list)
    workarounds_applied: list[str] = Field(default_factory=list)
    check_results: list[dict[str, Any]] = Field(default_factory=list)
    flattened_profiles: dict[str, Any] = Field(default_factory=dict)
    applied_overrides: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    summary: str = ""

    @model_validator(mode="after")
    def _sync_fields_from_receipt(self) -> SliceAuditResult:
        r = self.receipt
        fset = self.model_fields_set
        if "passed" not in fset:
            self.passed = r.checks_passed
        if "checks_passed" not in fset:
            self.checks_passed = r.checks_passed
        for attr in (
            "slice_sha256",
            "gcode_3mf_path",
            "preview_png_path",
            "printer_model",
            "printer_model_id",
            "part_intent",
            "slicer_backend_used",
            "estimated_time_s",
            "estimated_weight_g",
            "max_z_height_mm",
            "bbox_mm",
            "support_used",
            "brim_used",
            "filaments",
            "workarounds_applied",
            "check_results",
        ):
            if attr not in fset:
                setattr(self, attr, getattr(r, attr))
        if not self.summary:
            self.summary = (
                f"{r.printer_model} [{r.part_intent}]: {r.estimated_weight_g:.2f}g, "
                f"{format_duration_s(r.estimated_time_s)}, checks_passed={r.checks_passed}"
            )
        return self


# ---------------------------------------------------------------------------
# 5. Printer Telemetry, Configuration, Dispatch & Outcome Calibration (M1/M4/M5)
# ---------------------------------------------------------------------------


class AmsTrayState(BambuBaseModel):
    """Live state of a single AMS slot or external spool holder (`vt_tray` = 254)."""

    ams_id: CoercedInt = 0
    slot_id: CoercedInt = 0
    global_tray_id: CoercedInt = 0
    tray_type: str = ""
    color_hex: str = "#FFFFFF"
    remain_pct: CoercedInt = -1
    nozzle_temp_min: CoercedInt = 190
    nozzle_temp_max: CoercedInt = 240

    @model_validator(mode="after")
    def _derive_global_tray_id(self) -> AmsTrayState:
        if "global_tray_id" not in self.model_fields_set:
            if self.ams_id >= EXTERNAL_SPOOL_TRAY_ID:
                self.global_tray_id = EXTERNAL_SPOOL_TRAY_ID
            elif self.ams_id >= 0 and self.slot_id >= 0:
                self.global_tray_id = self.ams_id * 4 + self.slot_id
        return self


class HmsFault(BambuBaseModel):
    """Decoded 64-bit Bambu Health Management System (HMS) diagnostic code."""

    hms_code: str
    severity: HmsSeverity = "unknown"
    module: str = "unknown"
    wiki_url: str = ""

    @model_validator(mode="after")
    def _populate_default_wiki_url(self) -> HmsFault:
        if self.hms_code and not self.wiki_url:
            self.wiki_url = f"https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/{self.hms_code}"
        return self


class PrinterLiveState(BambuBaseModel):
    """Normalized printer telemetry across lan_direct, local_bridge, offline_3mf, and cloud_readonly."""

    printer_id: str = DEFAULT_PRINTER_ID
    connected: bool = False
    transport_mode: TransportMode = "offline_3mf"
    printer_name: str = DEFAULT_PRINTER_MODEL
    printer_model: str = DEFAULT_PRINTER_MODEL
    model_id: str = DEFAULT_PRINTER_MODEL_ID
    serial_masked: str = "[UNCONFIGURED]"
    gcode_state: str = "OFFLINE"
    stage_code: CoercedInt = -1
    stage_name: str = "offline"
    progress_pct: CoercedInt = 0
    remaining_minutes: CoercedInt = 0
    current_layer: CoercedInt = 0
    total_layers: CoercedInt = 0
    nozzle_temp_c: float = 0.0
    nozzle_target_c: float = 0.0
    bed_temp_c: float = 0.0
    bed_target_c: float = 0.0
    chamber_temp_c: float = 0.0
    developer_mode_ready: bool = False
    signature_required: bool = False
    sdcard_present: bool | None = None
    ams_trays: list[AmsTrayState] = Field(default_factory=list)
    external_spool: AmsTrayState | None = None
    hms_faults: list[HmsFault] = Field(default_factory=list)
    guidance_message: str | None = None


class PrinterConfig(BambuBaseModel):
    """Zero-leak printer profile stored in ${PLUGIN_DATA}/printers.json (never holds raw secrets)."""

    printer_id: str = DEFAULT_PRINTER_ID
    printer_model: str = DEFAULT_PRINTER_MODEL
    model_id: str = DEFAULT_PRINTER_MODEL_ID
    transport_mode: TransportMode = "offline_3mf"
    printer_ip: str | None = None
    serial: str | None = None
    access_code_env: str = "BAMBU_LAN_ACCESS_CODE"
    bridge_url: str | None = None
    bridge_token_env: str = "BAMBU_BRIDGE_TOKEN"
    cloud_token_env: str = "BAMBU_CLOUD_TOKEN"
    cloud_region: Literal["us", "cn"] = "us"
    export_dir: StrPath | None = None
    ams_enabled: bool = True
    nozzle_diameter_mm: float = 0.4
    bed_type: str = "Textured PEI Plate"
    ftps_port: CoercedInt | None = None
    mqtt_port: CoercedInt | None = None
    camera_port: CoercedInt | None = None
    has_vaulted_access_code: bool = False
    has_vaulted_bridge_token: bool = False
    has_vaulted_cloud_token: bool = False

    @model_validator(mode="before")
    @classmethod
    def _strip_raw_secrets(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {
                k: _scrub_nested_model_secrets(v)
                for k, v in data.items()
                if not is_sensitive_secret_key(str(k))
            }
        return data

    @model_validator(mode="after")
    def _infer_fleet_model_id(self) -> PrinterConfig:
        if "model_id" not in self.model_fields_set:
            self.model_id = infer_printer_model_id(self.printer_model, fallback=DEFAULT_PRINTER_MODEL_ID)
        return self

    @property
    def serial_masked(self) -> str:
        return mask_serial(self.serial)

    def effective_host(self) -> str | None:
        """Return hostname/IP stripped of optional ':port' suffix (including bracketed IPv6 `[::1]:18883`)."""
        if not self.printer_ip:
            return None
        raw = self.printer_ip.strip()
        v6_match = _BRACKETED_IPV6_RE.fullmatch(raw)
        if v6_match:
            return v6_match.group(1)
        if raw.count(":") == 1 and not raw.startswith("["):
            host, port_s = raw.rsplit(":", 1)
            if _is_ascii_digits(port_s):
                return host
        return raw

    def _port_from_printer_ip(self) -> int | None:
        if not self.printer_ip:
            return None
        raw = self.printer_ip.strip()
        v6_match = _BRACKETED_IPV6_RE.fullmatch(raw)
        if v6_match:
            port_s = v6_match.group(2)
            if port_s and _is_ascii_digits(port_s):
                return int(port_s)
            return None
        if raw.count(":") == 1 and not raw.startswith("["):
            _, port_s = raw.rsplit(":", 1)
            if _is_ascii_digits(port_s):
                return int(port_s)
        return None

    def effective_ftps_port(self, default_port: int = 990) -> int:
        if self.ftps_port is not None:
            return int(self.ftps_port)
        env_val = os.environ.get("BAMBU_FTPS_PORT", "").strip()
        if _is_ascii_digits(env_val):
            return int(env_val)
        return default_port

    def effective_mqtt_port(self, default_port: int = 8883) -> int:
        if self.mqtt_port is not None:
            return int(self.mqtt_port)
        env_val = os.environ.get("BAMBU_MQTT_PORT", "").strip()
        if _is_ascii_digits(env_val):
            return int(env_val)
        ip_port = self._port_from_printer_ip()
        if ip_port is not None:
            return ip_port
        return default_port

    def effective_camera_port(self, default_port: int = 322) -> int:
        if self.camera_port is not None:
            return int(self.camera_port)
        env_val = os.environ.get("BAMBU_CAMERA_PORT", "").strip()
        if _is_ascii_digits(env_val):
            return int(env_val)
        return default_port

    def to_redacted_dict(self) -> dict[str, Any]:
        """Return safe dictionary for public tool outputs with masked serial and zero raw secrets."""
        d = _scrub_nested_model_secrets(self.to_dict())
        raw_serial = d.pop("serial", None)
        if "serial_masked" not in d or d["serial_masked"] == "[UNCONFIGURED]":
            d["serial_masked"] = mask_serial(raw_serial) if raw_serial else d.get("serial_masked", "[UNCONFIGURED]")
        for k in list(d.keys()):
            if is_sensitive_secret_key(str(k)):
                d[k] = REDACTED_PLACEHOLDER
        return d


class DiscoveredPrinter(BambuBaseModel):
    """SSDP-discovered Bambu printer entry returned by bambu_discover_printers."""

    ip: str
    serial_masked: str
    name: str = ""
    model_id: str = ""
    printer_model: str = ""
    connect_mode: str = "lan"
    firmware_version: str = ""


class PrintDispatchOptions(BambuBaseModel):
    """Validated options for bambu_start_print across lan_direct, local_bridge, and offline_3mf."""

    slice_sha256: str
    printer_id: str = DEFAULT_PRINTER_ID
    use_ams: bool = True
    ams_slot_mapping: list[CoercedInt] | None = None
    bed_leveling: bool = True
    flow_cali: bool = True
    timelapse: bool = False
    human_confirmed: bool = False
    vibration_cali: bool = False
    layer_inspect: bool = True
    plate_index: CoercedInt = 1
    bed_type: str = "auto"
    part_id: str | None = None
    export_dir: StrPath | None = None

    @model_validator(mode="after")
    def _normalize_sha(self) -> PrintDispatchOptions:
        self.slice_sha256 = self.slice_sha256.strip().lower()
        return self


class PrintJobResult(BambuBaseModel):
    """Outcome of bambu_start_print job dispatch or Air-Gap export."""

    job_id: str
    dispatched: bool
    transport_mode: TransportMode = "offline_3mf"
    printer_id: str = DEFAULT_PRINTER_ID
    printer_model: str = DEFAULT_PRINTER_MODEL
    model_id: str = DEFAULT_PRINTER_MODEL_ID
    slice_sha256: str = ""
    remote_path_or_export_path: StrPath = ""
    project_file_url: str | None = None
    ams_mapping: list[int] | str | None = None
    ams_mapping2: list[dict[str, int]] | None = None
    use_ams: bool = True
    status: str = "dispatched"
    message: str = ""
    started_at_utc: str = Field(default_factory=utc_now_iso)


class PrintOutcomeRecord(BambuBaseModel):
    """Empirical print feedback record (`gedruckt ok/fehl <weight> <time>`) persisted in print_history.jsonl."""

    job_id: str
    status: str
    succeeded: bool = True
    recorded_at_utc: str = Field(default_factory=utc_now_iso)
    slice_sha256: str | None = None
    printer_id: str = DEFAULT_PRINTER_ID
    printer_model: str = DEFAULT_PRINTER_MODEL
    filament_type: str = "PLA"
    estimated_weight_g: float | None = None
    actual_weight_g: Annotated[float | None, BeforeValidator(parse_weight_grams)] = None
    weight_calibration_factor: float = 1.0
    estimated_time_s: CoercedInt | None = None
    actual_time_s: CoercedInt | None = None
    actual_duration_str: str | None = None
    time_calibration_factor: float = 1.0
    failure_mode: str | None = None
    dimensional_delta_mm: float | None = None
    remediation_advice: Annotated[list[str], BeforeValidator(_coerce_str_list)] = Field(default_factory=list)
    remediation_summary: str = ""
    recommended_overrides: dict[str, Any] = Field(default_factory=dict)
    history_file_path: StrPath | None = None

    @model_validator(mode="after")
    def _derive_calibration_and_status(self) -> PrintOutcomeRecord:
        fset = self.model_fields_set
        norm_status = self.status.strip().lower()
        if "succeeded" not in fset:
            self.succeeded = norm_status in {"ok", "success", "passed", "good", "done", "completed"}
        if self.actual_time_s is None and self.actual_duration_str:
            try:
                self.actual_time_s = parse_duration_seconds(self.actual_duration_str)
            except (ValueError, OverflowError):
                pass
        if (
            "weight_calibration_factor" not in fset
            and self.actual_weight_g is not None
            and self.estimated_weight_g is not None
            and self.estimated_weight_g > 0
        ):
            try:
                ratio_w = self.actual_weight_g / self.estimated_weight_g
            except OverflowError as exc:
                raise ValueError("Computed weight_calibration_factor must be finite") from exc
            if not math.isfinite(ratio_w):
                raise ValueError("Computed weight_calibration_factor must be finite")
            self.weight_calibration_factor = round(ratio_w, 4)
        if (
            "time_calibration_factor" not in fset
            and self.actual_time_s is not None
            and self.estimated_time_s is not None
            and self.estimated_time_s > 0
        ):
            try:
                ratio_t = self.actual_time_s / self.estimated_time_s
            except OverflowError as exc:
                raise ValueError("Computed time_calibration_factor must be finite") from exc
            if not math.isfinite(ratio_t):
                raise ValueError("Computed time_calibration_factor must be finite")
            self.time_calibration_factor = round(ratio_t, 4)
        if not math.isfinite(self.weight_calibration_factor) or not math.isfinite(self.time_calibration_factor):
            raise ValueError("Calibration factors must be finite numbers")
        if not self.remediation_summary and self.remediation_advice:
            self.remediation_summary = "; ".join(self.remediation_advice)
        return self


__all__ = [
    "AmsTrayState",
    "BambuBaseModel",
    "CameraProtocol",
    "CoercedInt",
    "CoercedStr",
    "DEFAULT_PRINTER_ID",
    "DEFAULT_PRINTER_MODEL",
    "DEFAULT_PRINTER_MODEL_ID",
    "DiscoveredPrinter",
    "EXTERNAL_SPOOL_TRAY_ID",
    "FORBIDDEN_RAW_SECRET_KEYS",
    "FORENSIC_3MF_CHECK_IDS",
    "FilamentSlotRequirement",
    "ForensicSliceReceipt",
    "GCODE_STATES",
    "HAS_PYDANTIC",
    "HmsFault",
    "HmsSeverity",
    "MODEL_NAME_TO_ID",
    "NormalizedModelArtifact",
    "PART_INTENT_ARCHETYPES",
    "PRINTABILITY_CHECK_IDS",
    "PluginPaths",
    "PrintDispatchOptions",
    "PrintJobResult",
    "PrintOutcomeRecord",
    "PrintabilityCheckItem",
    "PrintabilityReport",
    "PrinterConfig",
    "PrinterLiveState",
    "PrinterModelSpec",
    "ProjectFileUrlScheme",
    "REDACTED_PLACEHOLDER",
    "SLICER_BACKENDS",
    "SliceAuditResult",
    "StrPath",
    "TRANSPORT_MODES",
    "TransportMode",
    "ValidationError",
    "format_duration_s",
    "infer_printer_model_id",
    "is_sensitive_secret_key",
    "mask_serial",
    "parse_duration_seconds",
    "parse_weight_grams",
    "utc_now_iso",
]
