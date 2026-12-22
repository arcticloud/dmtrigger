"""Read-only observability REST routes: analytics, detailed health and Prometheus metrics.

Routes are injected through ``dmtrigger.api.make_server(..., routes=observability_routes())``
and reuse the transport for Bearer auth, query parsing and JSON framing. The public
liveness endpoint ``/health`` remains in the transport and is intentionally separate
from the authenticated ``/api/v1/health``.

Detailed health and ``/metrics`` share one snapshot reader that runs all queries in a
single Store transaction. Metrics expose only fixed numeric gauges derived from that
snapshot, never raw rows, tokens, contact identifiers, errors or payloads.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from . import analytics
from .api import Request, Response, Route, json_ok
from .api_contacts import _api_error, _reject_unknown_query
from .contacts import ContactError
from .store import Store

ANALYTICS_PATH = "/api/v1/analytics/overview"
TIMESERIES_PATH = "/api/v1/analytics/timeseries"
HEALTH_PATH = "/api/v1/health"
METRICS_PATH = "/metrics"

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

DEFAULT_WINDOW_SECONDS = 7 * 86400
JOB_STATUSES = (
    "pending",
    "sending",
    "done",
    "failed",
    "unconfirmed",
    "cancelled",
    "expired",
)

_ANALYTICS_QUERY_KEYS = frozenset(("from", "to"))
_TIMESERIES_QUERY_KEYS = _ANALYTICS_QUERY_KEYS | {"bucket", "tz_offset_min"}
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_NUMBER_RE = re.compile(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_INTEGER_RE = re.compile(r"-?[0-9]{1,4}")
_STATE_KEYS = ("token_blocked", "pause_all_until", "pause_private_until")


def _parse_timestamp(raw: object, name: str) -> float:
    if not isinstance(raw, str) or _NUMBER_RE.fullmatch(raw) is None:
        raise ContactError("invalid_contact", f"{name} must be a finite Unix timestamp")
    try:
        value = float(raw)
    except (OverflowError, ValueError):
        raise ContactError("invalid_contact", f"{name} must be a finite Unix timestamp") from None
    if not math.isfinite(value):
        raise ContactError("invalid_contact", f"{name} must be a finite Unix timestamp")
    return value


def period_from_query(req: Request) -> tuple[float, float]:
    """Return (since, until) from ``from``/``to``; the default is the last 7 days."""
    until = (
        _parse_timestamp(req.query["to"], "to")
        if "to" in req.query
        else float(req.now)
    )
    since = (
        _parse_timestamp(req.query["from"], "from")
        if "from" in req.query
        else until - DEFAULT_WINDOW_SECONDS
    )
    return since, until


def _analytics_timeseries(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _TIMESERIES_QUERY_KEYS)
        since, until = period_from_query(req)
        raw_offset = req.query.get("tz_offset_min", "0")
        if _INTEGER_RE.fullmatch(raw_offset) is None:
            raise ContactError("invalid_contact", "tz_offset_min must be an integer number of minutes")
        return json_ok(analytics.timeseries(
            req.store, since=since, until=until, bucket=req.query.get("bucket", "day"),
            tz_offset_min=int(raw_offset),
        ))
    except ContactError as exc:
        raise _api_error(exc) from None


def _analytics_overview(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _ANALYTICS_QUERY_KEYS)
        since, until = period_from_query(req)
        data = analytics.overview(req.store, since=since, until=until)
        return json_ok(data)
    except ContactError as exc:
        raise _api_error(exc) from None


def _state_timestamp(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    return value


def _optional_timestamp(value: object) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return value


def _decode_state(raw: object) -> object:
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _health_snapshot(db: Store) -> dict[str, Any]:
    """Read the complete Health resource from one consistent Store snapshot."""
    placeholders = ", ".join("?" for _ in _STATE_KEYS)
    with db.tx() as c:
        state_rows = c.execute(
            f"SELECT key, value FROM account_state WHERE key IN ({placeholders})",
            _STATE_KEYS,
        ).fetchall()
        state = {
            str(row["key"]): _decode_state(row["value"])
            for row in state_rows
        }
        job_rows = c.execute(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status ORDER BY status ASC"
        ).fetchall()
        jobs = {str(row["status"]): int(row["n"]) for row in job_rows}
        last_row = c.execute("SELECT MAX(received_at) AS t FROM inbox").fetchone()
        last_webhook_at = _optional_timestamp(last_row["t"]) if last_row is not None else None
    return {
        "token_blocked": bool(state.get("token_blocked", False)),
        "pause_all_until": _state_timestamp(state.get("pause_all_until", 0)),
        "pause_private_until": _state_timestamp(state.get("pause_private_until", 0)),
        "jobs": jobs,
        "last_webhook_at": last_webhook_at,
    }


def _detailed_health(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        return json_ok(_health_snapshot(req.store))
    except ContactError as exc:
        raise _api_error(exc) from None


def _metric_number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "0"
    if isinstance(value, float) and not math.isfinite(value):
        return "0"
    return str(value)


def _render_metrics(health: dict[str, Any]) -> bytes:
    jobs = health["jobs"]
    lines = [
        "# HELP dmtrigger_jobs_by_status Number of jobs by persisted status.",
        "# TYPE dmtrigger_jobs_by_status gauge",
    ]
    for status in JOB_STATUSES:
        count = jobs.get(status, 0)
        if isinstance(count, bool) or not isinstance(count, int):
            count = 0
        lines.append(f'dmtrigger_jobs_by_status{{status="{status}"}} {count}')
    lines.extend(
        [
            "# HELP dmtrigger_token_blocked Whether the access token is blocked (1 blocked, 0 not blocked).",
            "# TYPE dmtrigger_token_blocked gauge",
            f"dmtrigger_token_blocked {1 if health['token_blocked'] else 0}",
            "# HELP dmtrigger_pause_all_until Unix timestamp until all sends are paused, 0 when unpaused.",
            "# TYPE dmtrigger_pause_all_until gauge",
            f"dmtrigger_pause_all_until {_metric_number(health['pause_all_until'])}",
            "# HELP dmtrigger_pause_private_until Unix timestamp until private replies are paused, 0 when unpaused.",
            "# TYPE dmtrigger_pause_private_until gauge",
            f"dmtrigger_pause_private_until {_metric_number(health['pause_private_until'])}",
            "# HELP dmtrigger_last_webhook_at Unix timestamp of the last received webhook, 0 when absent.",
            "# TYPE dmtrigger_last_webhook_at gauge",
        ]
    )
    last_webhook = health["last_webhook_at"]
    lines.append(
        "dmtrigger_last_webhook_at "
        + _metric_number(0 if last_webhook is None else last_webhook)
    )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _metrics(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        health = _health_snapshot(req.store)
        return Response(200, _render_metrics(health), PROMETHEUS_CONTENT_TYPE)
    except ContactError as exc:
        raise _api_error(exc) from None


def observability_routes() -> tuple[Route, ...]:
    return (
        Route("GET", ANALYTICS_PATH, "read", _analytics_overview),
        Route("GET", TIMESERIES_PATH, "read", _analytics_timeseries),
        Route("GET", HEALTH_PATH, "read", _detailed_health),
        Route("GET", METRICS_PATH, "read", _metrics),
    )
