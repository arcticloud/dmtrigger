# Channels

One instance serves one account of one messenger. `channel` in `account.toml` picks it; without the line it is Instagram.
Queue, flows, code words, inbox, broadcasts, sequences, analytics and the panel are shared and know nothing about it.

```toml
name = "shop-tg"
channel = "telegram"          # telegram | messenger | whatsapp | tiktok | vk | max | web
account_id = "123456789"      # our account there, see the page of the channel in docs/channels/
public_url = "https://bot.example.com/tg"
listen_port = 8711

[telegram]                    # settings of this channel only, checked by its class
```

`track_links = true` above the table counts who opens the link buttons of flows, in every messenger. It needs
`public_url`: the button leads to `<public_url>/r/...`, and the web server has to pass this path on too. The
calendar address of the bookings needs the same for `<public_url>/bookings/feed/...`.

Several accounts can share one panel, also when they belong to different messengers. "Several accounts in one panel" in
[meta-setup.md](meta-setup.md) shows how.

Secrets are files as before: `access_token`, `verify_token` and, where the channel signs with one, `app_secret`. A channel
with `needs_secrets = False` has none of them.

`web` is no messenger: the chat stands on the owner's own site, and this server keeps the messages. Its public side is
`webchat.py`, the script for the site `webchat.js`, the guide [channels/web.md](channels/web.md).

## What a channel implements (`src/dmtrigger/channels/base.py`)

- `verify`, `handshake`: does the webhook really come from the messenger. Fails closed. Compare with `hmac.compare_digest`.
- `parse`: webhook body -> `Comment`, `DirectText`, `Postback`, `ReferralOpen`, `BotStopped`. Only for our account, never our own
  messages. Unknown shapes are ignored, never guessed. Message ids must be stable: they are what removes duplicates.
- A person who forbids messages in the messenger itself: `parse` returns `events.Permission`, which cancels what is
  planned for them. The channel remembers it in `accept` and refuses later sends; it is kept apart from our STOP (VK).
  A person who only pressed Start or followed a link has typed nothing: such a `DirectText` says so in `opened`.
  If a webhook does not show in which chat a button was pressed, the `Postback` is not `private`: then it only counts for a
  button that was sent to exactly this person.
  `BotStopped` cancels everything planned for the person until they write or start the bot again. It is no STOP: their
  consent stays as it is.
- `accept`: called in the transaction of the engine once an event counts. Only here may a channel write down something about
  a person: `parse` runs before it is known whether the event is new, late or from before an erasure.
- A refusal that proves that the person has stopped or blocked the bot: `Result(stopped=True)`. It works like a
  `BotStopped` that was lost on the way.
- `still_wanted()`: ask it before a second call for the same message.
- `dm_text`, `dm_buttons`, `dm_image`, `dm_quick_replies`, `dm_cards`, with comments also `private_reply_button` and
  `comment_reply`: **one call to the messenger each**. If the messenger cannot show something in one message, it is
  shown in a simpler way (a link inside the text, a numbered list), not in two calls: the queue knows the outcome of one.
- `choices_max`: how many quick replies fit under one message; a longer list of times comes in pages.
- `link_room`: only where links are written into the text. The length that surely fits in one message; a counted link that
  would make the message longer than that stays direct.
- `card_links`: only where the buttons of all cards share one message. The links that find no place as buttons go into the
  text, and publishing refuses a flow whose links can never fit.
- `ref_max`: how many characters the ref of a `chat_link` may have. A flow with a longer one is not published, and the panel
  does not build such a link.
- `hide_comment` with `can_hide_comments = True`: hide a comment under a post or show it again. The queue may repeat it.
- `allows_mailings`: `False` where the rules forbid mass messages or nothing reaches a person who has left. Broadcasts and
  sequences are then refused everywhere, and those planned earlier are closed right before their next send
  (`mailings.py`). A flow that the person starts is not affected. One that the API, the panel or another system starts,
  for example by adding a tag, needs a message or a press of the person from the last 24 hours where
  `mailings_need_consent` is set (`mailings.check_start`). In the chat on a site it simply waits for the visitor.
- `mailings_need_consent`: `True` where a sequence may only go to people whose consent is recorded. Broadcasts need it
  everywhere.
- `site_chat`: what the panel shows about a chat on the owner's site; `None` everywhere else.
- `classify`: answer -> `Result`.
- `stored`: only when a webhook carries a secret in its body, which must not get into the database (VK).
- `confirm`, `accepted`: only when the messenger checks the address with a POST or expects a certain answer (VK).
- `send_key` is there for a messenger with an idempotency key: it is the same in every attempt of one job.
- `ready`: `False` holds the queue, for example until it is known whose token it is (VK, MAX) or while a token is renewed (TikTok).
  `request(..., early=True)` is for the call that settles it.
- `follows_us`, `token_health`, `start` (register the webhook; repeated after `start_every` seconds if that is set),
  `received` (acknowledge a press), `caption`.

| outcome | meaning | what the core does |
|---|---|---|
| `ok` | accepted | goes on |
| `rate_limit` | refused, too fast | pauses the account; exactly `retry_after` seconds when given, else 15 minutes |
| `retry` | surely not sent | up to 5 attempts |
| `unconfirmed` | may have been delivered | never sent again: a missed message beats a duplicate |
| `permanent` | refused for good | this send fails |
| `token` | the token is dead | everything stops, the owner is told |
| `thread_refused` | Instagram's block of new conversations | not for other channels |
| `too_long` | the links alone do not fit into one message, so nothing was sent | this send fails |
| `not_allowed` | a private answer to a comment: this person does not accept messages from us | the reply under the comment is still sent |

Ids: a contact id is at most 25 digits. Everything else goes through `channels/refs.py`: `contact_id()` makes such an id
and remembers the address, `address()` gives it back at a send, `shorten()`/`expand()` do the same for button payloads.

Never log or store: tokens, URLs with tokens, message texts, error texts of the messenger. Codes only.

Tests run the whole instance on a fake network: `tests/channel_env.py`, an example in `tests/test_channels.py`.
