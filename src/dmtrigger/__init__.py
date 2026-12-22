"""dmtrigger: Instagram comment keyword -> private reply -> button -> follow check -> material.

One process per Instagram account (systemd template dmtrigger@<account>), own SQLite file, own Meta app secrets.
Rules: exactly one message after a
comment, no link and no delay before it, 20 random greetings, pauses only after the button press.
"""
