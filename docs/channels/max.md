# Connect a MAX bot

The program answers people in private dialogs with your bot in the MAX messenger. Code words, flows and the inbox work as in
the other channels, with the differences listed below.

The facts were read in the documentation of MAX on 22 December 2026. Nothing was tested with a live bot yet: the tests of
this channel run on a fake network. The last section lists what is still open.

## Read this first

- **Only a verified Russian business can create a bot.** MAX accepts legal entities, sole traders and self-employed people
  who are residents of Russia. Private persons and non-residents cannot pass the verification.
  [Source](https://dev.max.ru/docs/maxbusiness/connection)
- **Mass messages need a contract with MAX.** The rules forbid advertising, marketing and any other mass messages through
  the API unless a contract with MAX allows them, "regardless of the technical possibility". The same sentence covers
  service messages, messages about payments and login codes. The program therefore has no broadcasts and no sequences for
  MAX until you set `mailings_allowed`, see [Broadcasts and sequences](#broadcasts-and-sequences).
  [Requirements, 1.5](https://dev.max.ru/docs/legal/requirements)
- **Contests and promotions need a separate approval by MAX.** This includes giveaways.
  [Requirements, 5.1](https://dev.max.ru/docs/legal/requirements)
- **You are responsible for personal data.** You need a legal basis, a published privacy policy and a way to delete the data
  of a person who asks for it. [Rules, section 4](https://dev.max.ru/docs/legal/rules)
- MAX may block a bot at any time and without an explanation. [Rules, 5.1.5](https://dev.max.ru/docs/legal/rules)

## 1. Create the bot

1. Open the [MAX platform for partners](https://business.max.ru/self) and register with a phone number.
2. Create a profile and verify it through Gosuslugi. Organisations and sole traders can also use T-Business ID or Alfa ID.
3. Open the section with chat bots (**Чат-боты**) and press **Создать**. You need a name, a description and a logo of
   500 x 500 pixels. An organisation or a sole trader can have five bots, a self-employed person two.
4. Wait for the moderation, which takes up to 48 hours on working days. Every later change of the name, the description or
   the logo is checked again. The bot gets its username by itself, for example `id1234567890_bot`, and you cannot change it.
5. After the moderation open **⋮ → Настройки** next to the bot and copy the token. Treat it like a password.

Sources: [creating a bot](https://dev.max.ru/docs/chatbots/bots-create/create),
[managing a bot](https://dev.max.ru/docs/chatbots/bots-create/manage).

Use a separate bot for this program. If a second program has its own webhook for the same bot, both may answer people. The
log warns about this at the start.

## 2. Write the two secrets

| File | Content |
|---|---|
| `access_token` | The token of the bot |
| `verify_token` | A random string that you make up. MAX sends it with every event, and that is how the bot knows that an event is genuine. 24-256 characters: Latin letters, digits and `-`. A shorter one is refused at the start, because whoever guesses it can invent events. |

```sh
mkdir -m 700 credentials
openssl rand -hex 32 > credentials/verify_token
nano credentials/access_token
```

There is no `app_secret` in MAX: `deploy/install.sh` creates an empty file for the systemd unit by itself. With Docker, the
user with the id 10001 must be able to read the folder: `chown -R 10001:10001 credentials`.

## 3. Write account.toml

```toml
name = "shop-max"
channel = "max"
account_id = "1"                                # the number of the bot, see below
username = "id1234567890_bot"
public_url = "https://bot.example.com/max"      # MAX sends events to this address with /webhook at the end
listen_port = 8701

[max]
subscribe_chat = -70801090403050                # optional, see "Ask for a subscription"
# mailings_allowed = true                       # only with a contract, see "Broadcasts and sequences"

[limits]
sends_min_gap_s = 0.5                           # at most 2 messages per second
dms_per_hour = 0                                # 0 means no limit

[control]
port = 8702                                     # the panel
```

MAX does not show the number of the bot anywhere. Leave `account_id = "1"` and run this command, which sends no messages:

```sh
dmtrigger check-meta --account account.toml --secrets credentials
```

It prints `the access token belongs to the bot 229229229`. Write this number into `account_id` and run the command again.
Now it answers `"ok": true`.

With Docker, also set `listen_host = "0.0.0.0"` at the top and add `host = "0.0.0.0"` and
`static_dir = "/app/webui/dist"` under `[control]`.

Put a web server with HTTPS in front of the port. [Caddy](https://caddyserver.com/) does it with three lines:

```
bot.example.com {
    reverse_proxy 127.0.0.1:8701
}
```

MAX only sends to port 443, so `public_url` must not name a port. The certificate must come from a trusted authority or from
the Russian Ministry of Digital Development, and the server must send the whole chain. Self-signed certificates are refused.
[Source](https://dev.max.ru/docs-api/methods/POST/subscriptions)

## 4. Start

```sh
dmtrigger serve --account account.toml --secrets credentials
```

At every start the program first asks MAX which bot the token belongs to. Nothing is sent before MAX has confirmed that it is
the bot in `account_id`. If MAX does not answer, the program asks again every minute, and the messages wait.

After that the program registers the address for events by itself. MAX removes the address when it could not reach it
for 8 hours, and it tells nobody. The program therefore looks every hour whether the address is still registered.

Publish a flow with a keyword in the panel, write the keyword to your bot, and the answer should arrive at once.

## The certificate of MAX

The API of MAX uses a certificate of the Russian Ministry of Digital Development, which computers outside of Russia do not
trust ([source](https://dev.max.ru/docs-api)). The program brings this root certificate along, so you do not have to install
anything. It is used for the connection to MAX only and for nothing else on your server. You can compare it in
`src/dmtrigger/channels/max_ca.py` with the
[fingerprint that MAX publishes](https://github.com/max-messenger/max-agents-skill/blob/main/references/tls-trust.md).
It is valid until 27 February 2032.

## How people enter a chat

- **They write a word.** Flows with a keyword and code words work as in the other channels.
- **They open the bot and press Start.** The program treats this like the word `start`, so a flow with this keyword
  answers it.
- **They follow a link.** `https://max.ru/id1234567890_bot?start=summer` starts the flow whose link trigger has the ref
  `summer`. It also works for somebody who already has a dialog with the bot. MAX drops a ref with more than 128
  characters, so a flow with a longer one is not published. The program accepts Latin letters, digits, `_`, `-` and `=`.
  [Source](https://dev.max.ru/docs/chatbots/bots-coding/prepare)
- An opened bot is not a typed message. It never becomes the answer to a question that is still open, and a link never counts
  as a code word.

People have no usernames in MAX, so use the first name in your texts.

The bot answers in private dialogs only. It ignores group chats, channels, other bots and edited messages. MAX lets a bot
answer comments under the posts of a channel, but the program does not use this.

## Who may be written to

A person has to open the bot first. The documentation names no time limit after that, so the program sets none. When the
person stops the bot or deletes the dialog, MAX reports it. The program then cancels everything that was still planned for
this person and sends nothing until they start the bot again or write to it. This does not change their consent. Somebody
who writes `STOP` receives nothing more, also after a new start. For mass messages see the next section.

## Broadcasts and sequences

Without a contract with MAX you may not send mass messages, so the program refuses them: a broadcast cannot be started, a
sequence cannot be turned on, nobody can be added to one, and a flow that adds people to a sequence cannot be published. The
panel does not show these pages.

Set `mailings_allowed = true` under `[max]` and restart only when both are true:

- You have a contract with MAX that allows mass messages through the API, and what you want to send is covered by it.
- The people who get the messages have agreed to them.

The program sends broadcasts and sequences only to people whose consent is recorded: by the action "Mark as agreed to get
messages" of a flow, by hand in the field "Consent" of the contact, or through the API. Nobody else can be added to a
sequence, and a flow stops at an action that tries it. So let the flow ask, and record the consent before that action.

If you remove the line later, broadcasts and sequences that are still waiting do not go out. Each one is closed when its next
message is due, with the reason `mailings_not_allowed`. A paused broadcast stays paused and cannot be continued.

Flows that a person starts are not affected, and their messages after a pause go out as usual. This does not decide whether
MAX counts such a message as a service message: keep to what the person asked for.

A flow can also be started for a person: by a tag or a field value that you set in the panel or through the API, by an event
of another system, or by the API itself. Without a contract this works only within 24 hours after the person's last message
or press. Later the program refuses it with `mailings_not_allowed`. The tag or the value is saved anyway, and the panel says
that the flow did not start. A flow
that started in time and then waited for days ends before its next message, unless the person has written or pressed
something since. You can always answer by hand in the inbox. The 24 hours are a rule of this program, MAX names
no number.
[Requirements, 1.5](https://dev.max.ru/docs/legal/requirements)

## Ask for a subscription

With `subscribe_chat` the bot can check whether a person is in your channel or group chat.

1. Start the bot, and then add it to the channel. The log says `the bot was added to the channel -70801090403050`: this is
   the number you need. MAX shows it nowhere else. For a group chat, first allow this in the settings of the bot.
2. Make the bot an **administrator** of the channel. Without this MAX does not answer the question.
3. Write the number into `subscribe_chat` and restart the program.
4. Use the condition `contact.is_follower` in a flow. For code words, set `follow_gate = true` under `[limits]`.

When MAX gives no answer, the status is unknown. A flow then takes the same way as for a person who has not subscribed, and
the log says `subscription unknown`. [Source](https://dev.max.ru/docs-api/methods/GET/chats/-chatId-/members)

## What messages look like

- Every button is on its own row under the message. Quick replies are the same kind of button.
- Cards become one message: all the images, then the texts below each other, then all the buttons. With several cards each
  button starts with the title of its card.
- MAX downloads an image from its address, so the address must be public.
- Longer text is cut.

MAX can show a list of commands when a person types `/`. The program does not set this list, and it has no other menu here.

## Limits

| What | Limit | Source |
|---|---|---|
| Requests to the API | 30 per second | [Events](https://dev.max.ru/docs-api/use-cases/event-notifications) |
| Messages in one dialog | 2 per second | [Messages](https://dev.max.ru/docs-api/methods/POST/messages) |
| Answers to presses in one dialog | 2 per second | [Answers](https://dev.max.ru/docs-api/methods/POST/answers) |
| Text of a message | 4000 characters | [Messages](https://dev.max.ru/docs-api/methods/POST/messages) |
| Attachments of a message, the buttons count as one | 12 | [Messages](https://dev.max.ru/docs-api/methods/POST/messages) |
| Rows of buttons | 30 | [Buttons](https://dev.max.ru/docs-api/use-cases/sending-messages/keyboard) |
| Text of a button | 128 characters, about 20 are visible | [Messages](https://dev.max.ru/docs-api/methods/POST/messages) |
| Data behind a button | 1024 characters | [Messages](https://dev.max.ru/docs-api/methods/POST/messages) |
| Link of a button | 2048 characters | [Buttons](https://dev.max.ru/docs-api/use-cases/sending-messages/keyboard) |
| Image | 50 MB and 7680 x 7680 pixels | [Attachments](https://dev.max.ru/docs-api/use-cases/sending-messages/attachment-types) |
| Answer to an event | HTTP 200 within 30 seconds, then up to 10 repeats from 60 seconds on | [Webhook](https://dev.max.ru/docs-api/methods/POST/subscriptions) |

When a bot is too fast, MAX answers with the code 429 and does not promise to say how long to wait. The program then pauses
all sending for about 15 minutes. With `sends_min_gap_s = 0.5` it stays below the limit of a dialog; a smaller number can
lead to this pause when a flow sends several messages in a row.

## What the program does with the answers of MAX

| Answer | Outcome |
|---|---|
| 200 with the id of the message | sent |
| 400 with the code `attachment.not.ready` | not sent, tried again after 30, 60, 90 and 120 seconds |
| other 400, 403, 404, 405 | refused for good; 403 means that the person stopped the bot |
| 401 | the token is dead, all sending stops |
| 429 | all sending pauses |
| 5xx, no answer, anything else | unclear, never sent again. MAX has no key against duplicates |

## When something does not work

| What you see | What it means |
|---|---|
| `the access token belongs to the bot ...` | `account_id` is another number, and nothing is sent. Write the number from the log into it and restart |
| `webhook not registered` | MAX does not accept the address. Check HTTPS, the certificate and its chain |
| `webhook with bad signature rejected` | The request did not come from MAX, or `verify_token` was changed without a restart |
| `MAX dropped the webhook` | Your server could not be reached for 8 hours. The program has registered it again |
| Nothing arrives | Open `https://bot.example.com/max/health`, it must answer `ok` |
| All sending has stopped | The token was replaced or revoked. Put the new one into `access_token` and restart |

## Not verified live

- The whole way with a real bot: registration, events, buttons, images and links.
- Whether a time limit for messages exists after all. Some articles of other companies mention 24 hours and approved
  templates. The documentation of MAX and its API know neither.
- How MAX counts 4000 characters. The program counts in the strictest way, in which an emoji is two characters.
- Whether MAX loads an image from an address at once, and what it answers when the address does not work.
- Whether the empty answer to a press stops the progress sign on the button. The examples of MAX's own library do it so.
- When MAX reports that a person has stopped the bot, and that it always reports the new start.
- Whether `callback_id` is new for every press. The program adds the time of the press, so both cases work.
- Whether registering the same address twice is always accepted.
- The complete list of error codes. MAX publishes none.
- The documentation page allows letters, digits and `-` in `verify_token`, the published schema also `_`. The program
  takes the stricter rule.
