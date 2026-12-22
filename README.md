# DMtrigger

[Русская версия](README.ru.md)

Somebody comments "guide" under your reel, and a second later the guide is in their direct messages. DMtrigger does this
for your Instagram account, and it runs on your own server. It uses the official Instagram API from Meta.

It is a free, open source alternative to services like ManyChat. You do not pay per contact, and the contacts and
conversations stay in a database on your server.

![The flow builder](docs/images/builder.webp)

## What it can do

**Start a conversation** from a comment under a post, reel or live video, a word in direct messages, a story reply or
mention, the first message a person sends, a link with a label, an ad, the chat menu, or a request from your own program.

**Lead it** with a visual builder. A flow can send text, pictures, cards and buttons, ask a question and save the answer,
check whether the person follows you, wait, split people into groups, add tags and call your own API. You can play the
whole conversation in a test phone before anybody sees it.

**Keep it going** with broadcasts and sequences. DMtrigger sends them only to people Instagram lets you write to, and it
stops when a person asks to stop.

**Step in yourself.** All conversations are in one inbox. Once you answer, automation pauses for that person.

**See what works.** Every step in the builder shows how many people reached it and how many tapped the button.

The panel is in English and Russian, dark and light, and opens on a phone too. Flows are edited on a computer.

| Inbox | Test phone |
|---|---|
| ![Inbox](docs/images/inbox.webp) | ![Test phone](docs/images/test-phone.webp) |

## Try it without Instagram

The demo fills the panel with a made-up week of comments and conversations. It needs no account and sends nothing.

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

## Before you rely on it

This is version 0.1. Answers to comments with a code word, buttons and links have been running on real accounts. The
visual builder, broadcasts, sequences, the chat menu and login through the panel are covered by automated tests, but
they are new. Try a flow on a second account before you announce it to your audience.

DMtrigger follows Meta's limits: one private reply per comment, and messages only within 24 hours after the person wrote
or tapped a button. If the program is interrupted in the middle of a send, it does not repeat that message, so nobody
gets it twice.

Instagram only for now. Other messengers are planned.

## Documentation

- [Connect your Instagram account](docs/meta-setup.md)
- [Meta App Review](docs/app-review.md), if you connect accounts of other people
- [Flow format](docs/flow-schema.md) and [API](docs/openapi.yaml)
- [How Meta's API behaves](docs/meta-protocol.md)
- [What is stored and how to delete it](PRIVACY.md)
- [Security and how to report a problem](SECURITY.md)
- [How to contribute](CONTRIBUTING.md)

## Licence

[GNU AGPL-3.0](LICENSE). You may use, study and change DMtrigger, and sell services based on it. If other people use your
changed version over a network, offer them its source code. If that does not suit your product, ask about a commercial
licence at [nikpopovai@proton.me](mailto:nikpopovai@proton.me).

DMtrigger is not made by, connected to or endorsed by Meta, Instagram or ManyChat. Their names belong to their owners.
