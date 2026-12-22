"""The owner's texts for AI answers, and a plain word search that finds the pieces about a question.

The texts hold no data about people, so erasing a person or changing the account keeps them.
"""
from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Iterable
from typing import Any

from .inbox import _BIDI_CONTROLS
from .store import Store

TITLE_CAP = 120
BODY_CAP = 10_000
MAX_TEXTS = 200
PIECES_CHARS = 6_000              # all pieces for one question together
_PIECE_CHARS = 1_200
_SHORT = 200                      # a heading or a question goes together with the paragraph below it
_KEYS = ("title", "body")


class KnowledgeError(ValueError):
    def __init__(self, message: str, *, status: int = 422, code: str = "invalid_knowledge", path: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = [] if path is None else [{"path": path, "message": message}]


def _check(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise KnowledgeError(f"{name} must be a string", path="/" + name)
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    allowed, cap = ("\n\t", BODY_CAP) if name == "body" else ("", TITLE_CAP)
    if any(ch in _BIDI_CONTROLS or (unicodedata.category(ch) in ("Cc", "Cs") and ch not in allowed) for ch in text):
        raise KnowledgeError(f"{name} contains characters that cannot be used", path="/" + name)
    if not 1 <= len(text) <= cap:
        raise KnowledgeError(f"{name} must be 1 to {cap} characters", path="/" + name)
    return text


def _check_payload(payload: object, *, partial: bool) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise KnowledgeError("request body must be an object", path="")
    for key in payload:
        if key not in _KEYS:
            raise KnowledgeError("unknown field", path="/" + str(key).replace("~", "~0").replace("/", "~1"))
    if partial and not payload:
        raise KnowledgeError("nothing to change", path="")
    for key in () if partial else _KEYS:
        if key not in payload:
            raise KnowledgeError("missing required field", path="/" + key)
    return {key: _check(key, value) for key, value in payload.items()}


def _not_found() -> KnowledgeError:
    return KnowledgeError("text not found", status=404, code="not_found")


def list_texts(db: Store) -> list[dict[str, Any]]:
    return [dict(row) for row in db.q("SELECT id, title, body, updated_at FROM knowledge ORDER BY casefold(title), id")]


def create_text(db: Store, payload: object, *, now: float) -> dict[str, Any]:
    values = _check_payload(payload, partial=False)
    with db.tx() as c:
        if c.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0] >= MAX_TEXTS:
            raise KnowledgeError(f"at most {MAX_TEXTS} texts are allowed", path="")
        text_id = c.execute("INSERT INTO knowledge (title, body, updated_at) VALUES (?, ?, ?)",
                            (values["title"], values["body"], now)).lastrowid
    return {"id": text_id, **values, "updated_at": now}


def update_text(db: Store, text_id: int, payload: object, *, now: float) -> dict[str, Any]:
    values = _check_payload(payload, partial=True)
    with db.tx() as c:
        row: sqlite3.Row | None = c.execute("SELECT id, title, body FROM knowledge WHERE id = ?", (text_id,)).fetchone()
        if row is None:
            raise _not_found()
        changed = {**dict(row), **values, "updated_at": now}
        c.execute("UPDATE knowledge SET title = :title, body = :body, updated_at = :updated_at WHERE id = :id", changed)
    return changed


def delete_text(db: Store, text_id: int) -> None:
    with db.tx() as c:
        if not c.execute("DELETE FROM knowledge WHERE id = ?", (text_id,)).rowcount:
            raise _not_found()


# ---------- search ----------

_WORD = re.compile(r"[^\W_]+")
_CYRILLIC = re.compile("[а-я]")
# Longest first: one ending is cut off, and at least three letters stay.
_ENDINGS_RU = tuple(sorted((
    "иями ями ами ого его ому ему ыми ими ией иях иям ая яя ое ее ые ие ый ий ой ей ую юю ию ия ии ом ем ам ям "
    "ах ях ых их ов ев ать ить еть ть ет ит ют ут ат ят ете ите ла ло ли а я о е ы и у ю ь й"
).split(), key=len, reverse=True))
_ENDINGS_EN = ("ings", "ing", "ies", "ed", "es", "s", "e", "y")
# Words that say nothing about the subject: a piece that shares only them with a question is not about it.
_STOP = frozenset((
    "a an the i me my we our you your he she it its they them this that these those is am are was were be been do "
    "does did have has had can could will would should may might must of in on at to for from by with about as and or "
    "but if not no so than then there here what which who whom when where why how much many any some please hi hello "
    "hey thanks thank tell want need get got let just also very "
    "и в во не что он она оно они на я с со как а то все так его но да ты к у же вы за бы по только ее мне меня вас "
    "вам ваш ваша ваши мы нас нам наш из от о об для до при или ни ли если уже еще когда где куда кто чем чего почему "
    "зачем сколько какой какая какие какое это этот эта эти тут там есть был будет можно может надо нужно очень "
    "просто пожалуйста привет здравствуйте спасибо подскажите скажите хочу "
).split())


def _stem(word: str) -> str:
    for ending in _ENDINGS_RU if _CYRILLIC.search(word) else _ENDINGS_EN:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)]
    return word


def words(text: str) -> list[str]:
    return [_stem(word) for word in _WORD.findall(text.lower().replace("ё", "е")) if word not in _STOP]


def _split(body: str) -> list[str]:
    """Paragraphs, the short ones joined with what follows and the long ones cut between sentences."""
    parts: list[str] = []
    for paragraph in re.split(r"\n\s*\n", body):
        paragraph = paragraph.strip()
        while len(paragraph) > _PIECE_CHARS:
            cut = max(paragraph.rfind(mark, _PIECE_CHARS // 2, _PIECE_CHARS) for mark in ("\n", ". ", "! ", "? ", " "))
            cut = cut + 1 if cut > 0 else _PIECE_CHARS
            parts.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph and parts and len(parts[-1]) < _SHORT:
            parts[-1] += "\n\n" + paragraph
        elif paragraph:
            parts.append(paragraph)
    return parts


def search(texts: Iterable[Any], question: str) -> list[dict[str, Any]]:
    """Pieces that share a meaningful word with the question, the best first (BM25), at most PIECES_CHARS together."""
    asked = set(words(question))
    if not asked:
        return []
    pieces = [(row["id"], row["title"], part, Counter(words(f"{row['title']} {part}")))
              for row in texts for part in _split(row["body"])]
    if not pieces:
        return []
    average = sum(counts.total() for *_, counts in pieces) / len(pieces) or 1
    rarity = {word: math.log(1 + (len(pieces) - n + 0.5) / (n + 0.5))
              for word in asked if (n := sum(word in counts for *_, counts in pieces))}

    def score(counts: Counter) -> float:
        length = 1.2 * (0.25 + 0.75 * counts.total() / average)
        return sum(weight * counts[word] * 2.2 / (counts[word] + length) for word, weight in rarity.items())

    ranked = sorted(((score(counts), -at, text_id, title, part)
                     for at, (text_id, title, part, counts) in enumerate(pieces)), reverse=True)
    found, left = [], PIECES_CHARS
    for value, _, text_id, title, part in ranked:
        if value <= 0 or len(title) + len(part) > left:
            break
        left -= len(title) + len(part)
        found.append({"knowledge_id": text_id, "title": title, "text": part})
    return found
