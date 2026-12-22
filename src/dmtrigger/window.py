"""How long after a person's last message or press the channel lets us write to them.

The engine writes the window of its channel to the database at start, so code that only has a connection can ask for it.
"""
from __future__ import annotations

import json

DAY = 86400.0
DM_WINDOW = DAY - 300                       # Meta: 24 h after the user's last action, five minutes of margin
NO_WINDOW = 3650 * DAY                      # a channel without a window: far enough, and still a finite deadline
STATE_KEY = "dm_window"


def dm_window(c) -> float:
    row = c.execute("SELECT value FROM account_state WHERE key=?", (STATE_KEY,)).fetchone()
    return float(json.loads(row[0])) if row else DM_WINDOW
