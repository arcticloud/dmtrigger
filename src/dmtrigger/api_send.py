"""Idempotent contact sends and explicit starts of published flows."""
from __future__ import annotations

import hashlib
import json

from . import analytics, mailings
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import _api_error, _reject_unknown_query
from .contacts import ContactError, _check_id, opted_out
from .delivery import enqueue
from .flow_runs import _check_flow_id, start
from .inbox import _check_request_id, is_paused
from .sequence_delivery import _linked_message, _window_deadline, render_text
from .sequences import SequenceError, _validate_message, _validation_error


def _send(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset())
        contact_id = _check_id(req.params["contact_id"])
        request_id = _check_request_id(req.headers.get("Idempotency-Key"))
        raw = req.json()
        if isinstance(raw, dict) and raw.keys() == {"flow_id"}:
            intent = {"flow_id": _check_flow_id(raw["flow_id"])}
        else:
            errors = []
            intent = _validate_message(errors, "", raw)
            if errors:
                raise _validation_error(errors)
        key = "contact_send:" + contact_id + ":" + request_id
        fingerprint = hashlib.sha256(json.dumps(intent, sort_keys=True).encode("ascii")).hexdigest()
        with req.store.tx() as c:
            previous = c.execute("SELECT meta FROM events WHERE event_key=?", (key,)).fetchone()
            if previous is not None:
                saved = json.loads(previous[0])
                if saved["fingerprint"] != fingerprint:
                    raise ContactError("conflict", "Idempotency-Key already belongs to a different request")
                return json_ok(saved["result"], status=202)
            contact = c.execute("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                                (contact_id,)).fetchone()
            if contact is None:
                raise ContactError("not_found", "Contact not found")
            if opted_out(c, contact_id) or is_paused(c, contact_id, now=req.now):
                raise ContactError("conflict", "Contact is not eligible for automation")
            mailings.check_start(c, contact_id, now=req.now)
            deadline = _window_deadline(c, contact_id, req.now)
            if "flow_id" in intent:
                flow_id = intent["flow_id"]
                run_id = start(c, flow_id=flow_id, contact_id=contact_id, now=req.now, outside=True,
                               event={"id": "api:" + hashlib.sha256(key.encode()).hexdigest(),
                                      "type": "api", "at": req.now, "contact_id": contact_id})
                if run_id is None:
                    raise ContactError("conflict", "Flow is not published or cannot start")
                result = {"run_id": run_id}
                analytics.record(c, analytics.RUN_STARTED, at=req.now, flow_id=flow_id,
                                 contact_id=contact_id, meta=result, event_key=f"run:{run_id}:started")
            else:
                buttons = [{**button, "type": "web_url"} for button in intent.get("buttons", [])]
                text = render_text(c, contact_id, intent["text"], now=req.now)
                job_id = enqueue(c, "send_dm", contact_id=contact_id, due_at=req.now, now=req.now,
                                 deadline_at=deadline, dedupe_key=key,
                                 params={"author_type": "automation", "buttons": buttons, "text": text})
                _linked_message(c, contact_id=contact_id, job_id=job_id, text=text, now=req.now)
                result = {"job_id": job_id}
            analytics.record(c, "contact_send", at=req.now, contact_id=contact_id, event_key=key,
                             meta={"fingerprint": fingerprint, "result": result})
    except ContactError as exc:
        raise _api_error(exc) from None
    except mailings.Refused as exc:
        raise APIError(409, exc.code, str(exc)) from None
    except SequenceError as exc:
        raise APIError(409 if exc.code == "conflict" else 422, exc.code, str(exc)) from None
    req.wake()
    return json_ok(result, status=202)


def contact_send_route() -> Route:
    return Route("POST", "/api/v1/contacts/{contact_id}/send", "write", _send)
