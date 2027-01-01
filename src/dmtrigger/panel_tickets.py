"""What the panels of several accounts tell each other. They are separate processes that share nothing but ``panel_secret``.

A ticket takes a person from one panel to another. The first one writes who comes, in which role and with which key, signs
it, and the browser carries it over; the second one checks it without asking the first. A notice says that such a key was
closed, and goes from server to server.

``<purpose>.<payload>.<signature>``: the payload is base64url JSON, the signature is HMAC-SHA256 over
``<purpose>.<payload>`` as sent, so none of them passes as another. The third kind asks for the photo of the account.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

TICKET_S = 60
CLOCK_SKEW_S = 30       # accounts may run on different computers, and the clock of the one that signs may be ahead
MAX_LEN = 24 * 1024     # 51 addresses of config.PANEL_ADDRESS_MAX and the longest name need about 19,000
TICKET, NOTICE, PHOTO = "v1", "closed1", "photo1"
_TEXTS = {TICKET: ("issuer", "audience", "name", "role", "nonce"), NOTICE: ("issuer", "audience"),
          PHOTO: ("issuer", "audience")}


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _signature(secret: str, signed: str) -> str:
    return _encode(hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest())


def _sign(secret: str, purpose: str, said: dict) -> str:
    signed = f"{purpose}.{_encode(json.dumps(said, ensure_ascii=False, separators=(',', ':')).encode())}"
    return f"{signed}.{_signature(secret, signed)}"


def issue(secret: str, *, issuer: str, key: int, audience: str, name: str, role: str, now: float,
          accounts: list[str] | None = None) -> str:
    """``issuer`` and ``audience``: the addresses of the two panels. ``key``: the id of the key in the first one.
    ``accounts``: the panel addresses the key is limited to, None for all."""
    return _sign(secret, TICKET, {"issuer": issuer, "key": key, "audience": audience, "name": name, "role": role,
                                  "accounts": accounts, "exp": now + TICKET_S, "nonce": secrets.token_urlsafe(16)})


def notice(secret: str, *, issuer: str, key: int, audience: str, now: float, purpose: str = NOTICE) -> str:
    return _sign(secret, purpose, {"issuer": issuer, "key": key, "audience": audience, "exp": now + TICKET_S})


def check(secret: str, ticket: object, *, audience: str, now: float, purpose: str = TICKET) -> tuple[dict | None, str]:
    """What the ticket says, or None and the reason for the log. Nothing is read out of it before the signature fits."""
    if not secret or not audience:
        return None, "this account has no panel_secret or no panel_url"
    if not isinstance(ticket, str) or len(ticket) > MAX_LEN or not ticket.isascii():
        return None, "not a ticket"
    signed, _, signature = ticket.rpartition(".")
    if not hmac.compare_digest(_signature(secret, signed).encode(), signature.encode()):
        return None, "wrong signature, every account needs the same panel_secret"
    version, _, payload = signed.partition(".")
    if version != purpose:
        return None, "unknown version"
    try:
        said = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        texts = [said[key] for key in _TEXTS[purpose]]
        exp, key = said["exp"], said["key"]
        accounts = said.get("accounts")         # absent from a panel of an older version: all
    except (ValueError, KeyError, TypeError):
        return None, "unreadable"
    if not all(isinstance(text, str) and text for text in texts) or type(exp) not in (int, float) \
            or type(key) is not int or not 0 < key < 1 << 63:
        return None, "unreadable"
    if accounts is not None and not (isinstance(accounts, list) and all(isinstance(a, str) for a in accounts)):
        return None, "unreadable"
    if said["audience"] != audience:
        return None, "it is for another address, compare panel_url with the lists of the other accounts"
    if not now < exp:                       # also when the other clock is behind: a ticket never lives longer
        return None, "expired"
    if exp > now + TICKET_S + CLOCK_SKEW_S:
        return None, "the clocks of the two panels differ"
    return {**said, "accounts": accounts}, ""
