"""Whether the messenger lets us write to many people on our own initiative: broadcasts and sequences.

The engine writes the answer of its channel to the database at start, like the window (window.py). A flow the person
started is not a mailing, and its later messages after a pause belong to it. A flow that somebody else starts for them
is one where the rules of the messenger ask for consent, unless they wrote to us within the last day: check_start.
"""
from __future__ import annotations

from .window import DAY

STATE_KEY = "mailings_off"
CONSENT_KEY = "mailings_need_consent"
CODE = "mailings_not_allowed"
MESSAGE = ("broadcasts and sequences are not possible here: this messenger does not allow them without a contract or "
           "cannot reach people who have left; the guide of the channel says more")
START_MESSAGE = ("this person has not written in the last 24 hours, and this messenger does not allow automatic messages "
                 "they did not ask for; the guide of the channel says more")


class Refused(Exception):
    """Nothing may start for this person from outside now."""
    code = CODE

    def __init__(self):
        super().__init__(START_MESSAGE)


def allowed(c) -> bool:
    return not _is_set(c, STATE_KEY)


def consent_missing(c, contact_id: str) -> bool:
    """True when sequences need a recorded consent here and this person has not given it. Broadcasts always need it."""
    return _is_set(c, CONSENT_KEY) and not c.execute(
        "SELECT 1 FROM contact_optins WHERE contact_id=? AND optin='in'", (contact_id,)).fetchone()


def _is_set(c, key: str) -> bool:
    return bool(c.execute("SELECT 1 FROM account_state WHERE key=? AND value='true'", (key,)).fetchone())


def may_write(c, contact_id: str, *, now: float) -> bool:
    """Whether a flow that somebody else started for this person may write to them now. It is asked again before every
    message, because the flow may have waited for days."""
    if allowed(c) or not _is_set(c, CONSENT_KEY):    # a chat of our own has no rules: the message waits there
        return True
    row = c.execute("SELECT last_user_action_at FROM contacts WHERE igsid=?", (contact_id,)).fetchone()
    return row is not None and row[0] is not None and now - row[0] < DAY


def check_start(c, contact_id: str, *, now: float) -> None:
    """Refuse what the API, the panel or another system starts for a person who has been silent for a day."""
    if not may_write(c, contact_id, now=now):
        raise Refused
