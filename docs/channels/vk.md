# Connect a VK community

This guide takes you from nothing to a bot that answers the messages of your VK community and the comments under its
posts. You need a community that you manage, a server and a domain name with HTTPS that points to this server. VK asks
for no review.

The facts about VK were checked in its documentation on 22 December 2026, and every limit has a link to its page.
**Nothing here has been run against the live service yet.** The last section lists what the documentation leaves open.

## 1. Prepare the community

1. Open **Manage > Messages** and switch on the **messages of the community**.
2. In **Messages > Bot settings** switch on the **bot features**, otherwise buttons are refused
   ([quick start](https://dev.vk.ru/ru/api/bots/getting-started)). Here you can also add a **Start** button.
3. Open comments under the posts, if the bot has to answer there.
4. Note the number of the community. It is shown under **Manage > Additional > API usage**.

## 2. Create an access key

1. Open **Manage > Additional > API usage > Access keys** and press **Create key**.
2. Allow the management of the community and its messages. If the list offers the wall, allow it too: the replies under
   comments need it.
3. Confirm in the VK app or by SMS, and copy the key.

The key has no expiry date and stops working when somebody deletes it in the same place
([community key](https://dev.vk.ru/ru/api/access-token/community-token/in-community-settings)). Whoever has it can write
in the name of the community.

## 3. Write the two secrets

The secrets are files in one folder, and each file holds nothing but the value.

| File | Content |
|---|---|
| `access_token` | The access key |
| `verify_token` | A random string that you make up. VK repeats it in every event, and that is how the bot knows that an event is genuine. 24-50 characters: Latin letters, digits, `_` and `-` ([upper limit](https://dev.vk.ru/ru/method/groups.addCallbackServer)). A shorter one is refused at the start, because whoever guesses it can invent events. |

```sh
mkdir -m 700 credentials
openssl rand -hex 20 > credentials/verify_token
nano credentials/access_token
```

There is no `app_secret` in VK: `deploy/install.sh` creates an empty file for the systemd unit by itself. With Docker,
the user with the id 10001 must be able to read the folder: `chown -R 10001:10001 credentials`.

## 4. Write account.toml

```toml
name = "shop-vk"
channel = "vk"
account_id = "700100"                           # the number of the community, without a minus
username = "my_shop"                            # the short name from the address vk.com/my_shop
public_url = "https://bot.example.com/vk"
listen_port = 8701

[limits]
sends_min_gap_s = 0.1                           # VK allows 20 calls per second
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

The certificate must come from a known authority
([Callback API](https://dev.vk.ru/ru/api/callback/getting-started)).

## 5. Start

Check the key first. This command sends no messages. It shows whether the key belongs to your community and may send
messages.

```sh
dmtrigger check-meta --account account.toml --secrets credentials
dmtrigger serve --account account.toml --secrets credentials
```

At every start the program first asks VK whose key it is. With the key of another community nothing is sent and you get
the same alert as for a deleted key. If VK does not answer, messages wait and the program asks again every minute.

Then the program enters its address in the community, confirms it and switches on four events: new messages,
new comments on the wall, and the permission to send messages, given and taken back. Other addresses of the community stay as they are. If VK does not answer, the program tries
again every minute.

### Without the right to manage the community

You can enter the address yourself.

1. Open **Manage > Additional > API usage > Callback API** and copy the string that VK wants to get back.
2. Write it into account.toml and start the program:

   ```toml
   [vk]
   confirmation_code = "a1b2c3d4"
   ```

3. Enter the address `https://bot.example.com/vk/webhook` and the content of `verify_token` as the **secret key**, and
   choose the API version 5.199.
4. Press **Confirm**, and in **Event types** switch on incoming messages, the permission to receive messages, the ban on
   messages, and new comments on the wall.

VK makes a new string whenever a server is added or changed, so the line in account.toml has to follow it.

## How people enter a chat

- **They write a word.** Flows with a keyword and code words work as in the other channels.
- **They press Start.** The bot reads the button as `/start`, in every language of VK. A flow with the keyword `start`
  answers it.
- **They follow a link.** `https://vk.me/my_shop?ref=summer` starts the flow whose link trigger has the ref `summer`. VK
  tells the ref only together with a message, so the person still has to press Start or write something
  ([links](https://dev.vk.ru/ru/api/community-messages/getting-started)).
  The flow of a link starts once each time the link is opened. A message counts as a new opening when its ref differs
  from the last one of this person, or when the last message with this ref is more than 24 hours old. Every other
  message with a ref is ordinary text.
- **They comment on a post**, see below.

A community may write to people who wrote to it first or allowed its messages. This permission has no time limit and
ends when the person takes it back ([rules](https://dev.vk.ru/ru/api/community-messages/getting-started)). There is no
24-hour window as in Instagram. Somebody who writes `STOP` receives nothing more.

When a person forbids the messages of the community in VK itself, everything that was planned for them is cancelled, and
nothing is sent until they allow messages again or write to the community. This does not undo a `STOP`.

The bot answers in private chats only. It ignores chats with several people and messages of other communities.

## Comments with a code word

VK has no private reply that everybody can get. The bot sends an ordinary message to the author of the comment:

- If the person has written to the community before, the message with the button arrives, and the reply under the comment
  follows.
- If not, VK refuses the message, and **only the reply under the comment appears**. The person has to write first.

So write the replies under comments for people who got no message: "Write the word *guide* to our community and I will
send it to you". A link in this reply is refused by VK
([error 222](https://dev.vk.ru/ru/method/wall.createComment)). In a flow, put the public reply right after the message
with the button.

To choose posts for a trigger, paste the link to the post. In `vk.com/wall-700100_25` the number of the post is 25. The
panel
accepts only links to the posts of your community.
A trigger cannot wait for the next post, because a community key may not read the wall.

Comments under videos and clips are not answered: VK lets only a user, not a community key, comment there
([video.createComment](https://dev.vk.ru/ru/method/video.createComment)).

## Ask people to join

The bot can check whether a person is a member of the community
([groups.isMember](https://dev.vk.ru/ru/method/groups.isMember)). Use the condition `contact.is_follower` in a flow. For
code words, set `follow_gate = true` under `[limits]`.

## What messages look like

- Buttons are inside the message, one on each row; from seven buttons on there are two on a row. A pressed button appears
  in the chat as a message of the person, as is usual in VK.
- A message holds at most 10 buttons ([keyboard](https://dev.vk.ru/ru/api/bots/development/keyboard)). When there are
  more, the links move into the text, and if there are still too many, the buttons appear below the input field.
- A button title has at most 40 characters
  ([button types](https://dev.vk.ru/ru/api/bots/development/keyboard/key-types)) and a text 9000
  ([messages.send](https://dev.vk.ru/ru/method/messages.send)). When a message is longer, its text is shortened first and
  then the names of the links are left out. A link is never cut or left out: if the links alone do not fit, the message
  fails, and a flow with such cards cannot be published.
- An image is sent as a link. VK wants a photo to be uploaded in several calls first, and the program does not do that.
- Cards become one message with the texts and all the buttons together. VK's carousel needs uploaded photos and does not
  work in every app. The picture of a single card is sent as a link, the pictures of several cards are left out.
- An old app that shows no buttons gets the text alone.

## Limits

| Limit | What the program does |
|---|---|
| 20 calls per second with a community key ([API requests](https://dev.vk.ru/ru/api/api-requests)) | After error 6 it waits one second and sends the message again |
| Flood control, captcha, method quota: errors 9, 14 and 29 ([errors](https://dev.vk.ru/ru/reference/errors)). VK gives no numbers | Messages pause for 15 minutes and you are told. Under comments only this reply is lost |
| A temporary refusal: errors 43, 601 and 1105 ([schema](https://github.com/VKCOM/vk-api-schema/blob/master/errors.json)) | The program tries again a little later, up to a few times |
| VK repeats an event after 10 seconds, 3, 10 and 30 minutes and one hour ([Callback API](https://dev.vk.ru/ru/api/callback/getting-started)) | A repeated event is answered once |

**No message arrives twice.** VK compares `random_id` with the messages of the last hour in a chat, at most 100 of them
([messages.send](https://dev.vk.ru/ru/method/messages.send)). When an answer of VK gets lost, the program asks once more
at once with the same number. If that is unclear too, the message counts as unconfirmed and is never sent again. A reply
under a comment is not repeated at all, because VK does not say how long it remembers its `guid`. An answer
without an error that is not the one VK documents counts as unconfirmed as well.

## When something does not work

| What you see | What it means |
|---|---|
| `the address for events is not registered` with code 15 or 7 | The key may not manage the community. Create another one or enter the address by hand |
| `VK did not say whose key it is` | VK does not answer or refuses the question. Messages wait, and the program asks again every minute |
| `webhook with bad signature rejected` | The secret key in VK is not the content of `verify_token`, or the event is from another community |
| `VK asks to confirm the address, but the confirmation code is not known` | Write `confirmation_code` into account.toml, or let the program register the address |
| Buttons fail with code 912 | The bot features are off, see step 1 |
| All sending has stopped | The key was deleted, or it belongs to another community or to a person. Put a new one into `access_token` and restart |
| A comment missed while the server was down stays unanswered | VK repeats events for about two hours. A community key may not read the wall, so the program cannot look for them later |

## Not verified live

The documentation leaves these points open, or they were taken from [VK's API schema](https://github.com/VKCOM/vk-api-schema)
instead of a page:

- which right of the key allows replies under comments. The [list of rights](https://dev.vk.ru/ru/reference/access-rights)
  does not name the wall for community keys, although `wall.createComment` accepts them;
- whether the request that confirms the address carries the secret key. The bot answers it without the key, but never with
  a wrong one, and stores nothing from it;
- whether VK confirms the address at once when the program registers it, or later;
- what VK answers when a `random_id` is repeated. Everything except success counts as unconfirmed;
- whether a `ref` comes with the first message after the link only, or also with later ones. **The bot assumes that it is
  repeated**, hence the 24 hours above. If it is not, somebody who opens the same link twice within 24 hours starts the
  flow only once;
- the fields `post_id` and `owner_id` of a new comment, and the allowed characters and length of a `ref`;
- that `groups.getById` without a number names the community of the key, and answers a key of a person with error 100.
  The bot sends nothing until this call has named your community.
