# Put a chat on your own site

This guide puts a small chat window on the pages of your site. Visitors write in it, your flows answer, and you see the
conversations in the panel. There is no messenger behind it and nobody to register with: your own server keeps the
messages. You need a server, a domain name with HTTPS that points to it, and the right to edit the pages of your site.

## 1. Write account.toml

```toml
name = "shop-web"
channel = "web"
account_id = "shop-site"                        # a name you make up; keep it, the conversations belong to it
public_url = "https://bot.example.com/shop"     # where this program can be reached from outside
listen_port = 8711

[web]
allowed_origins = ["https://example.com", "https://www.example.com"]
title = "Example Shop"                          # optional, at most 40 characters
greeting = "Hello! How can we help you?"        # optional, at most 500 characters
color = "#1c6b52"                               # optional, black or white without it
privacy_url = "https://example.com/privacy"     # optional, a link under the text field

[limits]
sends_min_gap_s = 0                             # nobody limits your own server
dms_per_hour = 0

[control]
port = 8712                                     # the panel
```

`allowed_origins` are the sites where the chat works. Write each address exactly as the browser shows it: `https://`, small
letters, no path and no slash at the end. The address with `www` and the one without it are two sites. Plain `http://` is
allowed only for `localhost`. A domain in another alphabet is written in its `xn--` form.

The greeting is shown in the window before anybody has written. It is not a message of a flow.

There are no secrets. `deploy/install.sh` creates the three empty files the systemd unit asks for. If you start the program
by hand, give it an empty folder:

```sh
mkdir -m 700 credentials
dmtrigger serve --account account.toml --secrets credentials
```

## 2. Put a web server in front

This is the whole configuration for [Caddy](https://caddyserver.com/) when the domain also serves other things:

```
bot.example.com {
    handle_path /shop/* {
        reverse_proxy 127.0.0.1:8711 {
            request_buffers 16KiB
        }
    }
}
```

`request_buffers` makes Caddy wait for the whole message of a visitor before it calls the program. Turn on request buffering
in any other web server too, at least for `/chat/messages`: the program gives a message one second to arrive, and a visitor
with a slow connection would otherwise fail. In nginx `proxy_request_buffering` is on unless you turned it off.

The web server has to run **on the same machine**, because the program counts visitors by their address and believes only a
proxy on `127.0.0.1` when it names one. Behind a proxy somewhere else all visitors look like one person, and after five new
conversations in an hour the chat opens no more. The log then says `the proxy is not on this machine`.

The web server has to **overwrite** the header `X-Forwarded-For` with the address of the visitor. It must not add to the value
that came from outside or pass that value on, because a stranger can write any address there and get around the limits. Caddy
overwrites it by itself. In nginx write `proxy_set_header X-Forwarded-For $remote_addr;` and not
`$proxy_add_x_forwarded_for`.

- **Docker.** With published ports the program sees the address of the Docker network instead of `127.0.0.1`. Use
  `network_mode: host` for the container, remove `ports` and leave `listen_host` at `127.0.0.1`.
- **Cloudflare or another service in front of Caddy.** Tell Caddy whom to trust with `trusted_proxies`, and pass the real
  address on with `header_up X-Forwarded-For {client_ip}` inside `reverse_proxy`.

## 3. Put the line on your site

Open the settings in the panel and copy the line. It looks like this and belongs right before `</body>`:

```html
<script async src="https://bot.example.com/shop/chat.js"></script>
```

A round button appears in the lower right corner. Press "Try the chat" in the settings to see the chat before you touch
your site: the page `https://bot.example.com/shop/chat/preview` works even when `allowed_origins` is empty.

Publish a flow with a keyword and write the keyword in the chat. The answer should arrive at once.

The window follows the site. It is light on a light page and dark on a dark one, the text on your colour is white or black,
whichever is easier to read, and its own words are Russian on pages with `lang="ru"` and English on all others.

### If your site has a Content-Security-Policy

Allow the address of the bot in two places:

```
script-src https://bot.example.com; connect-src https://bot.example.com
```

Nothing else is needed for the window itself: it uses no inline styles and no inline scripts. Pictures in your flows come
from the addresses you gave them, so `img-src` has to allow those. A very old browser that cannot create style sheets from a
script would also need `style-src 'unsafe-inline'`; do not add it for that.

## How the chat behaves

- **It stays in one browser.** The conversation is there after a reload and in other tabs. Another device or a private
  window starts a new one. So does a browser whose visitor has not written for 30 days.
- **There is no time limit.** A flow may write after a week. A visitor who has left sees the message after coming back within
  30 days of the last message they wrote, and
  the button then shows how many are new. Nothing reaches a person who does not come back, so there are no broadcasts and no
  sequences in this channel. A tag, a field value, an event or an API call can start a flow at any time: the message waits
  in the chat.
- **Names are unknown.** The panel says "Site visitor" until you or a flow write a name into the contact. Texts with
  `{{contact.first_name}}` leave it out. There are no comments, no menu and no subscription check.
- **`STOP` works here too.** Somebody who writes this word gets no more automatic messages. The panel cannot undo it, the
  field "Consent" shows it. Only the visitor can come back, by writing `START`.
- **A message arrives once.** When the connection breaks, the visitor sees "Send again", and a repeat never makes a second
  message.
- An open window gets an answer at once, a closed one looks every half a minute, a hidden tab does not ask at all.

## What is stored and for how long

The chat sets no cookies, takes no fingerprint of the browser and asks nobody but your server. The browser keeps two things
in `localStorage`: a random key of the conversation and the number of the last message it has shown.

The server keeps the messages, the times and a hash of the key, not the key itself. It never writes down an address: the
addresses for the limits are only in memory and are gone after a restart.

- A visitor who never wrote is forgotten after 15 minutes when the next conversation is opened, and after a day at the latest.
- The key in the browser stops working 30 days after the last message of the visitor. The browser then cannot read the old
  conversation any more, and you still see it in the panel.
- The others are forgotten after `retention_days` without a message, 365 by default.
- "Delete forever" in the panel removes the conversation, and the key in the browser stops working at once.

Say in your privacy policy that the site has such a chat, and put its address into `privacy_url`.

## Safety and limits

The program answers a page only if the page belongs to one of the allowed sites. Be clear about what this gives you: it
stops **pages of other sites**, because a browser always tells the truth about the page. It does not stop **programs**: a
script can claim to be any site. Everybody can write to a public chat, as to any form on a site. That is what the limits
are for:

| What | Limit |
|---|---|
| New conversations from one address | 5 per hour; for IPv6 a whole `/64` network counts as one address |
| New conversations from one network | 50 per hour; a network is a `/48` of IPv6 or a `/24` of IPv4 |
| Conversations of one address that are going on | 20 in which somebody wrote within the last day |
| Messages in one conversation | 20 per minute and 300 per day |
| Messages from one address, in all its conversations | 400 per hour, and 800 per hour for the network around it |
| Messages of all visitors together | 2 000 per hour |
| Conversations in which the visitor has not written yet | 2 000 at the same time, each for 15 minutes |
| One message | 1 000 characters, and 16 KB for the whole request |
| Messages that are still arriving | 1 of one visitor, 2 of one address, 4 of all, and 1 second for each |
| Browsers that wait for an answer at the same time | 12, of them 3 of one address; the others ask every few seconds, so their answer comes a little later |

A company or a mobile network can put many people behind one address. Its sixth visitor in an hour then reads that the chat
is busy.

**Bookings wait for you.** Nobody knows who a visitor of a site is, so a booking from this chat always waits for your
confirmation, also when the service confirms by itself. A service takes at most 6 new bookings an hour from people, or as many
as one time has seats. After that people read that nothing is free, and you get an alert.

**In a giveaway every browser is a participant.** One person can take part many times with private windows. The answer of a draw
and of its preview in the API names the number of such participants in `web_visitors`.

**Other scripts on the page can read the chat.** The key of the conversation is in the `localStorage` of your site, and the
window is a part of the page. Every script you put there, such as an advertising or statistics tag, can read the
conversation and write in the name of the visitor. Put the chat only on pages whose scripts you trust, and do not ask in it
for passwords, card numbers or other secrets.

Do not treat what a visitor writes as proof of who they are.

## When something does not work

| What you see | What it means |
|---|---|
| No button on the page | The line is missing, or the site has a Content-Security-Policy without the address of the bot. The console of the browser names the reason |
| "The message was not sent" on every try | The site is not in `allowed_origins`, letter for letter. In the network view of the browser the answer is 403 |
| "The chat is busy now" for everybody | All visitors count as one address, see step 2 |
| Messages arrive, but nobody answers | No published flow has this keyword, or `dry_run = true` |
| `web.allowed_origins must hold addresses like ...` at the start | An address has a path, a capital letter, a slash at the end or `http://` |
| `follow_gate has to be off` at the start | Remove `follow_gate` from `[limits]`: a visitor of a site follows nobody |
