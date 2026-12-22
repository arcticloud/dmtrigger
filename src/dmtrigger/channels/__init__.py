"""The messengers an account can live in. One instance serves one account of one channel.

``channel`` in account.toml picks the class. Everything above it (queue, flows, inbox, broadcasts) is shared.
"""
from __future__ import annotations

import json
import logging
from importlib import import_module

from ..config import Account, Secrets
from ..erasure import has_account_data
from ..store import Store
from .base import Channel, Transport

OWNER_KEY = "channel_account"
CLASSES = {
    "instagram": ("dmtrigger.meta", "Graph"),
    "telegram": ("dmtrigger.channels.telegram", "Telegram"),
    "messenger": ("dmtrigger.channels.messenger", "Messenger"),
    "whatsapp": ("dmtrigger.channels.whatsapp", "WhatsApp"),
    "tiktok": ("dmtrigger.channels.tiktok", "TikTok"),
    "vk": ("dmtrigger.channels.vk", "VK"),
    "max": ("dmtrigger.channels.max", "Max"),
    "web": ("dmtrigger.channels.web", "Web"),
}


def claim_database(store: Store, account: Account) -> None:
    """People and queued messages belong to one account of one messenger. Another one must not inherit them.

    An Instagram account may change while running, connection.py takes care of that; here it only must not get the
    database of another messenger, or the other way round.
    """
    owner = store.get_state(OWNER_KEY)
    wanted = None if account.channel == "instagram" else [account.channel, account.ig_user_id]
    if owner == wanted:
        return
    if owner is not None or has_account_data(store):
        raise RuntimeError(f"{store.path} belongs to another account: use a new state directory for this one")
    with store.tx() as c:
        store.set_state(c, OWNER_KEY, wanted)


def channel_class(name: str) -> type[Channel]:
    module, cls = CLASSES[name]
    return getattr(import_module(module), cls)


def dry_transport(cls: type[Channel]) -> Transport:
    """Logs instead of sending and answers with the channel's own idea of success."""
    def transport(method, url, headers, body):
        # never the URL: some channels carry the token in it
        logging.getLogger("dmtrigger.dry").info("DRY %s %s", cls.name, method)
        return 200, {}, json.dumps(cls.DRY).encode()
    return transport


def make_channel(account: Account, secrets: Secrets, transport: Transport | None = None) -> Channel:
    cls = channel_class(account.channel)
    if transport is None and account.dry_run:
        transport = dry_transport(cls)
    return cls(account, secrets, transport)
