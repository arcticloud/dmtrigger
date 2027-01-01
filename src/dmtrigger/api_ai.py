"""REST routes for AI answers: what is set up, the line that a bot answers, and a box to try a question."""
from __future__ import annotations

import threading

from . import ai_answers
from .api import APIError, Request, Response, Route, json_ok
from .flow_spec import AI_INSTRUCTIONS_MAX

AI_PATH = "/api/v1/ai"
QUESTION_MAX = 1_000


def _check_query(req: Request) -> None:
    if req.query:
        raise APIError(422, "invalid_query", "unknown query parameter")


def _text(payload: dict, key: str, cap: int) -> str:
    value = payload.get(key, "")
    if not isinstance(value, str) or len(value) > cap:
        message = f"{key} must be a string of at most {cap} characters"
        raise APIError(422, "invalid_ai_request", message, [{"path": "/" + key, "message": message}])
    return value


def ai_routes(answers: ai_answers.Answers | None = None) -> tuple[Route, ...]:
    """`answers` is None while account.toml has no table [ai]."""
    trying = threading.Lock()

    def view(req: Request) -> Response:
        _check_query(req)
        settings = answers.model.settings if answers is not None else None
        with req.store.tx() as c:
            notice, used = ai_answers.notice(c), ai_answers.used_today(c, req.now)
        return json_ok({
            "configured": settings is not None,
            "provider": settings.provider if settings else None,
            "model": settings.model if settings else None,
            "has_key": answers is not None and answers.model.has_key,
            "daily_limit": settings.daily_limit if settings else None,
            "used_today": used,
            "notice": notice,
        })

    def save_notice(req: Request) -> Response:
        _check_query(req)
        try:
            return json_ok(ai_answers.save_notice(req.store, req.json()))
        except ai_answers.NoticeError as exc:
            raise APIError(422, "invalid_ai_request", str(exc), exc.details) from None

    def test(req: Request) -> Response:
        _check_query(req)
        payload = req.json()
        if not isinstance(payload, dict) or payload.keys() - {"question", "instructions"}:
            raise APIError(422, "invalid_ai_request", "allowed keys: question, instructions")
        question = _text(payload, "question", QUESTION_MAX)
        instructions = _text(payload, "instructions", AI_INSTRUCTIONS_MAX)
        if not question.strip():
            raise APIError(422, "invalid_ai_request", "question is empty", [{"path": "/question", "message": "empty"}])
        if answers is None:
            raise APIError(409, "ai_not_configured", "no AI model is set up in account.toml")
        if not trying.acquire(blocking=False):
            raise APIError(409, "ai_busy", "another question is being answered")
        try:
            reply = answers.ask(question, instructions)
        finally:
            trying.release()
        return json_ok({"exit": reply.exit, "answer": reply.text or None, "reason": reply.reason or None,
                        "http_status": reply.status, "pieces": list(reply.pieces)})

    return (Route("GET", AI_PATH, "read", view), Route("PUT", AI_PATH + "/notice", "write", save_notice, log="settings"),
            Route("POST", AI_PATH + "/test", "write", test))
