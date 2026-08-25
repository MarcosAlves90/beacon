"""Configuration parsing, validation and precedence for Beacon."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import repository

_DEFAULT_STATUS_CODES = tuple(range(200, 300))
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

@dataclass(frozen=True)
class Settings:
    upstream_url: str | None
    bearer_token: str | None
    host: str
    port: int
    debug: bool
    no_ui: bool
    daily_call_limit: int | None
    daily_call_limit_blocking: bool
    refresh_interval: float
    read_timeout: float = 600.0
    debug_dir: Path = Path.cwd() / "beacon-debug"
    counted_status_codes: tuple[int, ...] = _DEFAULT_STATUS_CODES
    monthly_call_limit: int | None = None
    daily_token_limit: int | None = None
    monthly_token_limit: int | None = None
    monthly_cost_limit: float | None = None
    reporting_timezone: str = "UTC"
    retention_days: int | None = 90
    model_pricing: dict[str, dict[str, float]] = field(default_factory=dict)
    alert_budget_threshold: int = 80
    alert_error_rate_threshold: int = 20
    alert_p95_ms: int = 10_000
    allow_remote: bool = False
    access_token: str | None = None
    inbound_auth_required: bool | None = None
    upstream_allowlist: tuple[str, ...] = ()


_RUNTIME_CONFIG_KEYS = frozenset(
    {
        "counted_status_codes",
        "monthly_call_limit",
        "read_timeout",
        "refresh_interval",
        "daily_call_limit",
        "daily_call_limit_blocking",
        "debug",
        "debug_dir",
        "daily_token_limit",
        "monthly_token_limit",
        "monthly_cost_limit",
        "reporting_timezone",
        "retention_days",
        "model_pricing",
        "alert_budget_threshold",
        "alert_error_rate_threshold",
        "alert_p95_ms",
    }
)

_LIMIT_OVERRIDE_KEYS = frozenset(
    {
        "daily_call_limit",
        "monthly_call_limit",
        "daily_token_limit",
        "monthly_token_limit",
        "retention_days",
        "alert_budget_threshold",
        "alert_error_rate_threshold",
        "alert_p95_ms",
    }
)
_PERCENTAGE_OVERRIDE_KEYS = frozenset({"alert_budget_threshold", "alert_error_rate_threshold"})


def _bool_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_positive_float(raw: str | None, _name: str, fallback: float) -> float:
    try:
        value = float(raw) if raw is not None else fallback
    except (TypeError, ValueError):
        return fallback
    return value if value > 0 else fallback


def _parse_optional_float(raw: str | None, fallback: float | None = None) -> float | None:
    if raw is None or not str(raw).strip():
        return fallback
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    return value if value >= 0 else fallback


def _parse_limit(raw: str | None, fallback: int | None) -> int | None:
    if raw is None or not str(raw).strip():
        return fallback
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return fallback
    return value if value >= 0 else fallback


def _parse_bool(raw: str | None, fallback: bool) -> bool:
    if raw is None:
        return fallback
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return fallback


def _parse_status_codes(raw: str | None, fallback: tuple[int, ...]) -> tuple[int, ...]:
    if raw is None or not raw.strip():
        return fallback
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return fallback
    if not isinstance(values, list) or not values:
        return fallback
    try:
        codes = tuple(sorted({int(value) for value in values}))
    except (TypeError, ValueError):
        return fallback
    if any(code < 100 or code > 599 for code in codes):
        return fallback
    return codes


def _parse_status_codes_input(value: Any) -> tuple[int, ...]:
    if isinstance(value, str):
        values = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, list):
        values = value
    else:
        raise ValueError("counted_status_codes must be a comma-separated list")
    if not values:
        raise ValueError("counted_status_codes must include at least one status")
    try:
        codes = tuple(sorted({int(item) for item in values}))
    except (TypeError, ValueError) as exc:
        raise ValueError("counted_status_codes must contain integers") from exc
    if any(code < 100 or code > 599 for code in codes):
        raise ValueError("counted_status_codes must be between 100 and 599")
    return codes



def _parse_status_codes_env(raw: str | None, fallback: tuple[int, ...]) -> tuple[int, ...]:
    if raw is None or not raw.strip():
        return fallback
    try:
        return _parse_status_codes_input(raw)
    except ValueError:
        return _parse_status_codes(raw, fallback)

def _parse_pricing(raw: str | None, fallback: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    if raw is None or not raw.strip():
        return fallback
    try:
        value = json.loads(raw)
        return _validate_pricing(value)
    except (TypeError, ValueError):
        return fallback


def _validate_model_prices(model: Any, prices: Any) -> tuple[str, dict[str, float]]:
    if not isinstance(model, str) or not model.strip() or not isinstance(prices, dict):
        raise ValueError("model_pricing entries must map model names to price objects")
    allowed = {"input_per_million", "output_per_million", "cache_read_per_million", "cache_write_per_million"}
    entry: dict[str, float] = {}
    for key, raw in prices.items():
        if key not in allowed:
            raise ValueError(f"unsupported pricing field: {key}")
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be numeric") from exc
        if number < 0:
            raise ValueError(f"{key} must be non-negative")
        entry[key] = number
    return model.strip(), entry


def _validate_pricing(value: Any) -> dict[str, dict[str, float]]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("model_pricing must be a JSON object")
    normalized: dict[str, dict[str, float]] = {}
    for model, prices in value.items():
        name, entry = _validate_model_prices(model, prices)
        normalized[name] = entry
    return normalized


def _validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("reporting_timezone must be a valid IANA timezone") from exc
    return value


def _valid_upstream_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
    )


def _upstream_allowed(value: str, allowlist: tuple[str, ...]) -> bool:
    if not _valid_upstream_url(value):
        return False
    if not allowlist:
        return True
    host = (urlsplit(value).hostname or "").lower()
    return host in {item.lower() for item in allowlist}


def _apply_runtime_overrides(settings: Settings, overrides: dict[str, str]) -> Settings:
    timezone_name = overrides.get("reporting_timezone", settings.reporting_timezone)
    try:
        timezone_name = _validate_timezone(timezone_name)
    except ValueError:
        timezone_name = settings.reporting_timezone
    return cast(Settings, replace(
        settings,
        read_timeout=_parse_positive_float(overrides.get("read_timeout"), "read_timeout", settings.read_timeout),
        refresh_interval=_parse_positive_float(overrides.get("refresh_interval"), "refresh_interval", settings.refresh_interval),
        daily_call_limit=_parse_limit(overrides.get("daily_call_limit"), settings.daily_call_limit),
        monthly_call_limit=_parse_limit(overrides.get("monthly_call_limit"), settings.monthly_call_limit),
        daily_token_limit=_parse_limit(overrides.get("daily_token_limit"), settings.daily_token_limit),
        monthly_token_limit=_parse_limit(overrides.get("monthly_token_limit"), settings.monthly_token_limit),
        monthly_cost_limit=_parse_optional_float(overrides.get("monthly_cost_limit"), settings.monthly_cost_limit),
        daily_call_limit_blocking=_parse_bool(overrides.get("daily_call_limit_blocking"), settings.daily_call_limit_blocking),
        debug=_parse_bool(overrides.get("debug"), settings.debug),
        debug_dir=Path(overrides.get("debug_dir", str(settings.debug_dir))).expanduser(),
        counted_status_codes=_parse_status_codes(overrides.get("counted_status_codes"), settings.counted_status_codes),
        reporting_timezone=timezone_name,
        retention_days=_parse_limit(overrides.get("retention_days"), settings.retention_days),
        model_pricing=_parse_pricing(overrides.get("model_pricing"), settings.model_pricing),
        alert_budget_threshold=_parse_limit(overrides.get("alert_budget_threshold"), settings.alert_budget_threshold) or 0,
        alert_error_rate_threshold=_parse_limit(overrides.get("alert_error_rate_threshold"), settings.alert_error_rate_threshold) or 0,
        alert_p95_ms=_parse_limit(overrides.get("alert_p95_ms"), settings.alert_p95_ms) or 0,
    ))


def _environment_runtime_settings(settings: Settings) -> Settings:
    timezone_name = os.getenv("BEACON_REPORTING_TIMEZONE", "UTC").strip() or "UTC"
    try:
        timezone_name = _validate_timezone(timezone_name)
    except ValueError:
        timezone_name = "UTC"
    upstream = os.getenv("BEACON_UPSTREAM_URL", settings.upstream_url or "").strip().rstrip("/")
    return cast(Settings, replace(
        settings,
        upstream_url=upstream,
        read_timeout=_parse_positive_float(os.getenv("BEACON_READ_TIMEOUT"), "read_timeout", 600),
        refresh_interval=_parse_positive_float(os.getenv("BEACON_UI_REFRESH_INTERVAL"), "refresh_interval", 1.0),
        daily_call_limit=_parse_limit(os.getenv("BEACON_DAILY_CALL_LIMIT"), None),
        monthly_call_limit=_parse_limit(os.getenv("BEACON_MONTHLY_CALL_LIMIT"), None),
        daily_token_limit=_parse_limit(os.getenv("BEACON_DAILY_TOKEN_LIMIT"), None),
        monthly_token_limit=_parse_limit(os.getenv("BEACON_MONTHLY_TOKEN_LIMIT"), None),
        monthly_cost_limit=_parse_optional_float(os.getenv("BEACON_MONTHLY_COST_LIMIT"), None),
        daily_call_limit_blocking=_bool_env("BEACON_DAILY_CALL_LIMIT_BLOCKING"),
        debug=_bool_env("BEACON_DEBUG"),
        debug_dir=Path(os.getenv("BEACON_DEBUG_DIR", Path.cwd() / "beacon-debug")).expanduser(),
        counted_status_codes=_parse_status_codes_env(os.getenv("BEACON_COUNTED_STATUS_CODES"), _DEFAULT_STATUS_CODES),
        reporting_timezone=timezone_name,
        retention_days=_parse_limit(os.getenv("BEACON_RETENTION_DAYS"), 90),
        model_pricing=_parse_pricing(os.getenv("BEACON_MODEL_PRICING"), {}),
        alert_budget_threshold=_parse_limit(os.getenv("BEACON_ALERT_BUDGET_THRESHOLD"), 80) or 0,
        alert_error_rate_threshold=_parse_limit(os.getenv("BEACON_ALERT_ERROR_RATE_THRESHOLD"), 20) or 0,
        alert_p95_ms=_parse_limit(os.getenv("BEACON_ALERT_P95_MS"), 10_000) or 0,
    ))


def _serialize_limit_override(key: str, value: Any) -> str:
    parsed = _parse_limit(str(value), None)
    if parsed is None:
        raise ValueError(f"{key} must be a non-negative integer")
    if key in _PERCENTAGE_OVERRIDE_KEYS and parsed > 100:
        raise ValueError(f"{key} must be between 0 and 100")
    return str(parsed)


def _serialize_cost_override(value: Any) -> str:
    parsed = _parse_optional_float(str(value), None)
    if parsed is None:
        raise ValueError("monthly_cost_limit must be a non-negative number")
    return str(parsed)


def _serialize_positive_float_override(key: str, value: Any) -> str:
    parsed = _parse_positive_float(str(value), key, 0)
    if parsed <= 0:
        raise ValueError(f"{key} must be greater than zero")
    return str(int(parsed)) if parsed.is_integer() else str(parsed)


def _serialize_bool_override(key: str, value: Any) -> str:
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be boolean")
    return "true" if value else "false"


def _serialize_runtime_override(key: str, value: Any) -> str | None:
    if value is None:
        return None
    if key == "counted_status_codes":
        return json.dumps(list(_parse_status_codes_input(value)))
    if key in _LIMIT_OVERRIDE_KEYS:
        return _serialize_limit_override(key, value)
    if key == "monthly_cost_limit":
        return _serialize_cost_override(value)
    if key in {"read_timeout", "refresh_interval"}:
        return _serialize_positive_float_override(key, value)
    if key in {"daily_call_limit_blocking", "debug"}:
        return _serialize_bool_override(key, value)
    if key == "debug_dir":
        path = str(value).strip()
        if not path:
            raise ValueError("debug_dir must not be empty")
        return path
    if key == "reporting_timezone":
        return _validate_timezone(str(value).strip())
    if key == "model_pricing":
        pricing = json.loads(value) if isinstance(value, str) else value
        return json.dumps(_validate_pricing(pricing), sort_keys=True)
    raise ValueError(f"Unsupported configuration key: {key}")


def _read_port() -> int:
    raw = os.getenv("BEACON_PORT", "9099")
    try:
        port = int(raw)
    except ValueError as exc:
        raise SystemExit(f"Error: BEACON_PORT is invalid: {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise SystemExit(f"Error: BEACON_PORT is outside the valid range: {port}")
    return port


def _read_upstream_environment() -> tuple[str, str, tuple[str, ...]]:
    upstream = os.getenv("BEACON_UPSTREAM_URL", "").strip().rstrip("/")
    token = os.getenv("BEACON_BEARER_TOKEN", "").strip()
    configured_allowlist = tuple(filter(None, (part.strip() for part in os.getenv("BEACON_UPSTREAM_ALLOWLIST", "").split(","))))
    default_host = (urlsplit(upstream).hostname or "").lower() if upstream else ""
    allowlist = configured_allowlist or ((default_host,) if default_host else ())
    if not upstream:
        raise SystemExit("Error: BEACON_UPSTREAM_URL is missing. Copy .env.example and fill it in.")
    if not _upstream_allowed(upstream, allowlist):
        raise SystemExit(f"Error: BEACON_UPSTREAM_URL is invalid or not allowlisted: {upstream!r}")
    if not token:
        raise SystemExit("Error: BEACON_BEARER_TOKEN is missing. Copy .env.example and fill it in.")
    return upstream, token, allowlist


def _read_inbound_auth_mode(host: str, access_token: str | None) -> bool | None:
    raw = os.getenv("BEACON_INBOUND_AUTH", "auto").strip().lower() or "auto"
    if raw not in {"auto", "required", "disabled"}:
        raise SystemExit("Error: BEACON_INBOUND_AUTH must be one of: auto, required, disabled")
    required = None if raw == "auto" else raw == "required"
    effective_required = host not in _LOOPBACK_HOSTS if required is None else required
    if effective_required and not access_token:
        raise SystemExit("Error: inbound authentication requires BEACON_ACCESS_TOKEN")
    return required


def _inbound_auth_required(settings: Settings) -> bool:
    if settings.inbound_auth_required is not None:
        return settings.inbound_auth_required
    return settings.host not in _LOOPBACK_HOSTS


def _read_bind_environment() -> tuple[str, bool, str | None, bool | None]:
    host = os.getenv("BEACON_HOST", "127.0.0.1").strip() or "127.0.0.1"
    allow_remote = _bool_env("BEACON_ALLOW_REMOTE")
    access_token = os.getenv("BEACON_ACCESS_TOKEN", "").strip() or None
    if host not in _LOOPBACK_HOSTS and not allow_remote:
        raise SystemExit("Error: non-loopback BEACON_HOST requires BEACON_ALLOW_REMOTE=true")
    inbound_auth_required = _read_inbound_auth_mode(host, access_token)
    return host, allow_remote, access_token, inbound_auth_required


def _read_reporting_timezone() -> str:
    timezone_name = os.getenv("BEACON_REPORTING_TIMEZONE", "UTC").strip() or "UTC"
    try:
        return _validate_timezone(timezone_name)
    except ValueError as exc:
        raise SystemExit(f"Error: {exc}") from exc


def _load_settings(no_ui: bool = False) -> Settings:
    repository.init()
    overrides = repository.get_config_overrides()
    upstream, token, allowlist = _read_upstream_environment()
    host, allow_remote, access_token, inbound_auth_required = _read_bind_environment()
    timezone_name = _read_reporting_timezone()
    settings = Settings(
        upstream_url=upstream,
        bearer_token=token,
        host=host,
        port=_read_port(),
        debug=_bool_env("BEACON_DEBUG"),
        no_ui=no_ui,
        daily_call_limit=_parse_limit(os.getenv("BEACON_DAILY_CALL_LIMIT"), None),
        daily_call_limit_blocking=_bool_env("BEACON_DAILY_CALL_LIMIT_BLOCKING"),
        refresh_interval=_parse_positive_float(os.getenv("BEACON_UI_REFRESH_INTERVAL"), "refresh_interval", 1.0),
        read_timeout=_parse_positive_float(os.getenv("BEACON_READ_TIMEOUT"), "read_timeout", 600),
        debug_dir=Path(os.getenv("BEACON_DEBUG_DIR", Path.cwd() / "beacon-debug")).expanduser(),
        counted_status_codes=_parse_status_codes_env(os.getenv("BEACON_COUNTED_STATUS_CODES"), _DEFAULT_STATUS_CODES),
        monthly_call_limit=_parse_limit(os.getenv("BEACON_MONTHLY_CALL_LIMIT"), None),
        daily_token_limit=_parse_limit(os.getenv("BEACON_DAILY_TOKEN_LIMIT"), None),
        monthly_token_limit=_parse_limit(os.getenv("BEACON_MONTHLY_TOKEN_LIMIT"), None),
        monthly_cost_limit=_parse_optional_float(os.getenv("BEACON_MONTHLY_COST_LIMIT"), None),
        reporting_timezone=timezone_name,
        retention_days=_parse_limit(os.getenv("BEACON_RETENTION_DAYS"), 90),
        model_pricing=_parse_pricing(os.getenv("BEACON_MODEL_PRICING"), {}),
        alert_budget_threshold=_parse_limit(os.getenv("BEACON_ALERT_BUDGET_THRESHOLD"), 80) or 0,
        alert_error_rate_threshold=_parse_limit(os.getenv("BEACON_ALERT_ERROR_RATE_THRESHOLD"), 20) or 0,
        alert_p95_ms=_parse_limit(os.getenv("BEACON_ALERT_P95_MS"), 10_000) or 0,
        allow_remote=allow_remote,
        access_token=access_token,
        inbound_auth_required=inbound_auth_required,
        upstream_allowlist=allowlist,
    )
    return _apply_runtime_overrides(settings, overrides)
