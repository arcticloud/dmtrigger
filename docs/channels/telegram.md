# Connect a Telegram bot

This guide takes you from nothing to a bot that answers people in private chats. You need a Telegram account, a server
and a domain name with HTTPS that points to this server. Telegram asks for no review and no business documents.

The facts about Telegram were checked against the [Bot API](https://core.telegram.org/bots/api) and the
[Bot FAQ](https://core.telegram.org/bots/faq) on 22 December 2026.

## 1. Create the bot

1. Open [@BotFather](https://t.me/BotFather) in Telegram and send `/newbot`.
2. Choose a name and then a username that ends in `bot`.
3. BotFather answers with a token such as `123456789:AAE...`. Treat it like a password: whoever has it controls the bot.

The number before the colon is the id of your bot. You need it in step 3.

Use a separate bot for this program. A bot has one webhook, so another program that uses the same bot stops receiving
messages.

## 2. Write the two secrets

The secrets are files in one folder, and each file holds nothing but the value.

| File | Content |
|---|---|
| `access_token` | The whole token from BotFather |
| `verify_token` | A random string that you make up. Telegram sends it with every message, and that is how the bot knows that a message is genuine. 24-256 characters: Latin letters, digits, `_` and `-`. A shorter one is refused at the start, because whoever guesses it can invent messages. |

```sh
mkdir -m 700 credentials
openssl rand -hex 32 > credentials/verify_token
nano credentials/access_token
```

There is no `app_secret` in Telegram: `deploy/install.sh` creates an empty file for the systemd unit by itself.
With Docker, the user with the id 10001 must be able
to read the folder: `chown -R 10001:10001 credentials`.

## 3. Write account.toml

```toml
name = "shop-tg"
channel = "telegram"
account_id = "123456789"                        # the number before the colon in the token
username = "my_shop_bot"
public_url = "https://bot.example.com/tg"       # Telegram sends events to this address with /webhook at the end
listen_port = 8701

[telegram]
subscribe_chat = "@my_channel"                  # optional, see "Ask for a subscription"

[limits]
sends_min_gap_s = 0.05                          # at most 20 messages per second
dms_per_hour = 0                                # 0 means no limit
campaign_dms_per_hour = 0                       # the same for broadcasts and sequences

[control]
port = 8702                                     # the panel
```

With Docker, also set `listen_host = "0.0.0.0"` at the top and add `host = "0.0.0.0"` and
`static_dir = "/app/webui/dist"` under `[control]`.

Put a web server with HTTPS in front of the port. This is the whole configuration for [Caddy](https://caddyserver.com/):

```
bot.example.com {
    reverse_proxy 127.0.0.1:8701
}
```

Telegram only sends to the ports 443, 80, 88 and 8443. Leave the port out of the address, and 443 is used.

## 4. Start

Check the token first. This command sends no messages, and it answers `"ok": true` when the token belongs to
`account_id`. It checks nothing while `dry_run = true`.

```sh
dmtrigger check-meta --account account.toml --secrets credentials
dmtrigger serve --account account.toml --secrets credentials
```

The program registers the webhook by itself at every start, so there is nothing to enter in Telegram. If this fails, the
log says `webhook not registered`, and the program tries again every minute. Without `public_url` it registers nothing.

Publish a flow with a keyword in the panel, write the keyword to your bot, and the answer should arrive at once.

## How people enter a chat

- **They write a word.** Flows with a keyword and code words work as in the other channels.
- **They open the bot and press Start.** Telegram sends the text `/start`. A flow with the keyword `start` answers it.
- **They follow a link.** `https://t.me/my_shop_bot?start=summer` starts the flow whose link trigger has the ref
  `summer`. A ref in Telegram has up to 64 characters: Latin letters, digits, `_` and `-`.
  A flow with a longer one is not published.
- An opened bot is not a typed message. It never becomes the answer to a question that is still open, and a link never counts
  as a code word.

A bot cannot write to a person first. Once a person has started the chat, there is no 24-hour window as in Instagram:
the bot may write until the person blocks it. Somebody who writes `STOP` receives nothing more.

The bot answers in private chats only. It ignores groups, channels, other bots and edited messages. Telegram has no
comment triggers here.

## Ask for a subscription

With `subscribe_chat` the bot can check whether a person is in your channel or group.

1. Add the bot to the channel as an **administrator**. It needs no special rights. Without this, Telegram does not
   promise an answer about other people.
2. Set `subscribe_chat` to `"@name"`, or to the id that starts with `-100` if the channel is private.
3. Use the condition `contact.is_follower` in a flow. For code words, set `follow_gate = true` under `[limits]`.

When Telegram gives no answer, the status is unknown. A flow then takes the same way as for a person who has not
subscribed, and the log says `subscription unknown`.

## What messages look like

- Every button is on its own row under the message. Quick replies are the same kind of button.
- One card with an image is a photo with a caption. Several cards become one message with the texts and all the buttons
  together, without the images, and each button starts with the title of its card.
- Telegram downloads an image from its address, so the address must be public. A photo may have at most 5 MB.
- A text has at most 4096 characters and a caption 1024. Longer text is cut.

## Limits

Telegram allows about 30 messages per second for one bot and about one per second in one chat. Short bursts in a chat are
tolerated. When a bot is too fast, Telegram says how many seconds to wait. The program then pauses all sending for exactly
that time and continues.

## When something does not work

| What you see | What it means |
|---|---|
| `access_token is not a token of this bot` at the start | `account_id` is not the number before the colon, or the token was copied incompletely |
| `webhook not registered` with code 400 | Telegram does not accept the address: it needs HTTPS, a certificate that is valid and one of the four ports |
| `webhook with bad signature rejected` | The request did not come from Telegram, or `verify_token` was changed without a restart |
| Nothing arrives | Open `https://bot.example.com/health`, it must answer `ok`. Then check that no other program uses the bot |
| All sending has stopped | The token was revoked in BotFather. Put the new one into `access_token` and restart |
| One person receives nothing | The person has blocked the bot |
