[![DM Trigger, the free alternative to ManyChat](docs/images/hero.webp)](#try-it-without-instagram)

# DM Trigger

[Versión en español](docs/README.es.md) · [Русская версия](README.ru.md) · [Ready scenarios](#sixteen-ready-scenarios) · [Try the demo](#try-it-without-instagram) ·
[Set it up](#set-it-up-for-your-account)

Somebody comments "guide" under your reel, and a second later the guide is in their direct messages. DM Trigger does this
for your Instagram account, and it runs on your own server. It uses the official Instagram API from Meta.

It is a free, open source alternative to services like ManyChat. You do not pay per contact, and the contacts and
conversations stay in a database on your server.

![A comment under a reel, the answer in direct messages, the contact card](docs/images/how.webp)

## Where it answers

| Place | What it does there | How to connect |
|---|---|---|
| **Instagram** | Comments, stories, live videos and direct messages | [Guide](docs/meta-setup.md) |
| **Telegram** | A private chat with your bot, with a check whether the person follows your channel | [Guide](docs/channels/telegram.md) |
| **Messenger** | Comments under the posts of your Facebook Page and its messages | [Guide](docs/channels/messenger.md) |
| **WhatsApp** | Messages to your business number, through the official Cloud API | [Guide](docs/channels/whatsapp.md) |
| **Your website** | A small chat window that you add with one line | [Guide](docs/channels/web.md) |

The scenarios, the inbox and the panel are the same everywhere, and several accounts can share one panel. TikTok, VK and
MAX are written too, but nobody has tried them on a live account yet: [TikTok](docs/channels/tiktok.md),
[VK](docs/channels/vk.md), [MAX](docs/channels/max.md).

## Sixteen ready scenarios

You do not have to build a conversation from an empty page. Pick a scenario, write your own word and links, and read the
whole conversation before it goes live. When a person writes your code word, the bot picks one of twenty greetings, so a
thousand people do not get the same message.

![Four scenarios: a guide, a price, a promo code and a quiz](docs/images/scenes.webp)

![All sixteen scenarios with their code words](docs/images/all.webp)

<details>
<summary><b>What each of them does</b></summary>

| Scenario | What happens |
|---|---|
| **Guide from a comment** | Someone comments a word, gets your guide, and two hours later you learn where they are with it. |
| **Gift for followers** | The bot checks the follow and gives the gift to followers. Others are asked to follow and checked again. |
| **Two-question quiz** | Two quick questions, then a pick that fits the answers. You see the answers on the contact. |
| **Salon booking** | The client picks a service and a time, leaves a phone number, and you get the request. |
| **Price request** | Answers “how much?” under posts and in DMs and spots the people who need it now. |
| **Waitlist with an email** | Collects emails before a launch. The bot checks the address and asks to fix a typo. |
| **Promo code from a story** | Someone replies to your story with a word, gets a code and a reminder before it ends. |
| **Restaurant table** | The guest writes a word, the bot asks for the party size, time and phone and passes it on. |
| **Three-product shop window** | Shows products as cards with prices and helps with the size right in the chat. |
| **Free lesson, then the course** | Gives the first lesson, checks in three hours later, then tells about the course. |
| **Application for coaching** | Three questions before a call. A good fit gets your calendar, the rest get a smaller first step. |
| **Property viewing** | Sends the floor plan and price, asks what the place is for, and books a viewing. |
| **Giveaway for followers** | Checks the follow, enters the person and gives you a ready list by tag. |
| **Thanks for a mention** | Someone mentions you in a story, and the bot thanks them with a gift. |
| **Code word in a live video** | Viewers write a word during your live video and get the link while you talk. |
| **First message menu** | A new person writes to you and sees what you can help with. Personal questions reach you. |

</details>

## From a scenario to a test in half a minute

![Pick a scenario, write a word, see it on the board and play the conversation](docs/images/walk.webp)

## Change anything with a mouse

A scenario is a chain of cards. A card can send text, pictures and buttons, ask a question and save the answer, check
whether the person follows you, wait, split people into groups, add tags or call your own API. Every card shows how many
people reached it and how many tapped the button.

![The flow builder](docs/images/builder.webp)

A conversation can start from a comment under a post, reel or live video, a word in direct messages, a story reply or
mention, the first message a person sends, a link with a label, an ad, the chat menu, or a request from your own program.

## Give a link for one word

Often a whole scenario is more than you need: people write a word, get a message with a button, and then the link. That is
what the **Words** page is for. You write the word, the greetings and the link, and switch the word on. The list shows how
many people started and how many got the link, and you can switch a word off without deleting it.

![The list of code words and the check of a draft before it is published](docs/images/words.webp)

Before you publish a change to a word or a scenario, the panel shows what will be different: which links are new, which
are gone, and how every text reads now and after the change.

## Test it, then step in yourself

Play the whole conversation in a test phone before anybody sees it. When real people write, all of them are in one inbox,
and once you answer, automation pauses for that person. You can also write first, with broadcasts and sequences.
DM Trigger sends them only to people Instagram lets you write to, and it stops when a person asks to stop.

![The inbox and the test phone](docs/images/panel.webp)

The panel is in English and Russian, dark and light, and opens on a phone too. Flows are edited on a computer.

## Several accounts and a team

If you have more than one account, or someone helps you with the messages, each person can sign in with their own e-mail. They get a code in a
letter and see only the accounts you opened for them. For every account you choose what the person may do: everything, change
flows, only answer people, or only look.

![The inbox of one account and the list of accounts of one person](docs/images/accounts.webp)

Every account runs separately with its own database, so when one of them stops, the others go on answering. In the settings you see who
changed what. To set this up you need a domain and a service that sends the letters: [the guide](docs/profile.md) has the
steps. With one account you can skip all this and use an access key.

## Ask your AI agent to build it

DM Trigger has its own MCP server, and it is part of the free version. Claude Code, Codex and other agents can use it to
build a scenario for you.

![A request to the agent, the draft it made and the published scenario](docs/images/agent.webp)

Create a key in the panel settings. With the kind **AI agent** the agent only prepares drafts, and you publish them in the panel. With
**Change flows and broadcasts** it can also publish after you agree. Save the key to a file and connect the agent:

```sh
claude mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token   # Claude Code
codex mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token    # Codex
agy mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token      # Antigravity
```

Then write to it the way you would write to a person: "Send my spring guide for the word spring, here is the link". The
agent prepares a draft and shows you the conversation people will see. It has no tools for reading your contacts or
conversations. The order of work is described in [skills/dm-funnels](skills/dm-funnels/SKILL.md).

If the bot runs on a server, the agent can connect to the address of your panel, and then nothing has to be installed on
your computer. One connection is enough for all your accounts: [how to connect an agent](docs/agents.md).

## Try it without Instagram

The demo fills the panel with a made-up week of comments and conversations. It needs no account and sends nothing.

With the ready image:

```sh
docker run --rm -p 127.0.0.1:8702:8702 ghcr.io/arcticloud/dmtrigger:1.1 demo --host 0.0.0.0 --static /app/webui/dist
```

Or build it yourself:

```sh
git clone https://github.com/arcticloud/dmtrigger.git
cd dmtrigger
docker build --tag dmtrigger .
docker run --rm -p 127.0.0.1:8702:8702 dmtrigger demo --host 0.0.0.0 --static /app/webui/dist
```

The command prints a link with a key. Open it in a browser.

Without Docker you need Python 3.12+ and Node.js 20+:

```sh
python -m pip install .
npm --prefix webui ci && npm --prefix webui run build
dmtrigger demo
```

## Set it up for your account

You need a professional Instagram account, a server with Docker and a domain with HTTPS. You also create your own app in
the Meta dashboard. For an account you own, Meta does not ask for App Review.

```sh
docker compose run --rm init          # asks a few questions, writes account.toml and credentials/
docker compose up -d --build
docker compose exec dmtrigger dmtrigger --socket /run/dmtrigger/admin.sock token create owner --scope admin
```

Then open `http://127.0.0.1:8702`, enter the key and connect Instagram in Settings.
[The setup guide](docs/meta-setup.md) goes through every step, with the buttons to press in the Meta dashboard. Do not
open port 8702 to the internet: the panel is meant for you only.

If you would rather have it done for you, write to [nikpopovai@proton.me](mailto:nikpopovai@proton.me) or [open a request](../../issues/new?template=setup.yml).
Setup costs $299. The software itself stays free.

## Update from version 1.0

In the folder where you installed the bot, stop it and copy the database, then get the new code and build it again. The copy
holds private conversations, so keep it in a safe place:

```sh
docker compose stop
docker compose cp dmtrigger:/var/lib/dmtrigger ./backup-1.0
git pull
docker compose up -d --build
```

The bot adds what is missing to the database when it starts. Your flows, words and contacts stay as they are.

## What people see about DM Trigger

The first message a person gets from your bot ends with the line “Answered by DM Trigger”. Each person sees it once, and
it has no link. This is how other people learn about the free program. To turn it off, set `signature = false` in
`account.toml` and restart the bot.

## Before you rely on it

This is version 1.1. Answers to comments with a code word, buttons and links have been running on real accounts. We have used the
Words page, several accounts and sign-in by e-mail on our own accounts since the end of December 2026. The visual builder,
broadcasts, sequences, the chat menu and login through the panel are covered by automated tests, but they are new. Try a flow on a second account before you announce it to your audience.

DM Trigger follows Meta's limits: one private reply per comment, and messages only within 24 hours after the person wrote
or tapped a button. If the program is interrupted in the middle of a send, it does not repeat that message, so nobody
gets it twice.

Telegram, Messenger, WhatsApp and the website chat were tried live in December 2026. AI answers and payments in the chat are
covered by automated tests only.

## Documentation

- [Connect your Instagram account](docs/meta-setup.md) or [another place](docs/channels.md)
- [Several accounts and sign-in by e-mail](docs/profile.md)
- [Connect an AI agent](docs/agents.md)
- [Answers by AI](docs/ai-answers.md) and [payments in the chat](docs/payments.md)
- [Meta App Review](docs/app-review.md), if you connect accounts of other people
- [Flow format](docs/flow-schema.md) and [API](docs/openapi.yaml)
- [How Meta's API behaves](docs/meta-protocol.md)
- [What is stored and how to delete it](PRIVACY.md)
- [Security and how to report a problem](SECURITY.md)
- [How to contribute](CONTRIBUTING.md)

## Licence

[GNU AGPL-3.0](LICENSE). You may use, study and change DM Trigger, and sell services based on it. If other people use your
changed version over a network, offer them its source code. If that does not suit your product, ask about a commercial
licence at [nikpopovai@proton.me](mailto:nikpopovai@proton.me).

The ready scenarios and the agent skill are under the MIT licence, so you can use them anywhere.

DM Trigger is not made by, connected to or endorsed by Meta, Instagram or ManyChat. Their names belong to their owners.

The people in the pictures are generated, they are not real customers.
