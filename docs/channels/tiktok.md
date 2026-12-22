# Connect a TikTok account

The program answers direct messages of a TikTok account through TikTok's official Business Messaging API. Code words,
flows, the inbox, broadcasts and sequences work as in the other channels, with the differences listed below.

**TikTok reviews every developer before it opens this API.** Plan for weeks, and read "Who can use it" first: for some
countries there is no access at all.

The facts were read in TikTok's documentation on 22 December 2026. Nothing was tested with a live account yet: the tests of
this channel run on a fake network. The last section lists each fact with its source and what is still open.

## Who can use it

- **Accounts that signed up in the European Economic Area, Switzerland or the UK: not possible.** What counts is where the
  TikTok account was created, not where the company or the server is.
- **Accounts that signed up in the US:** only after an additional US data security review of the developer.
- **All other countries:** after the normal data security and privacy review.
- The account must be a **Verified Business Account** or have **Advanced Access**. A general account is refused, and it can
  be upgraded in TikTok.
- Messages of TikTok Shop are another system and do not arrive here.

## 1. Get access to the API

1. Create a [TikTok for Business account](https://business-api.tiktok.com/portal/docs?id=1738855099573250) and
   [register as a developer](https://business-api.tiktok.com/portal/docs?id=1738855176671234).
2. Send the [Accounts API access form](https://bytedance.sg.larkoffice.com/share/base/form/shrlgu4WEvtSXpEDLcCw56u4Rfc).
   TikTok has asked for it since 20 March 2026 before an app may request the permission "TikTok Accounts".
3. [Create a developer app](https://business-api.tiktok.com/portal/docs?id=1738855242728450) with the permissions **TikTok
   Accounts** and **Business Messaging**. Upload a logo, otherwise the page where the account owner gives access shows an
   error. Enter a **TikTok account holder redirect URL**: an `https://` address of yours that ends in `/`, without a port
   and without `?`.
4. Send the [Business Messaging form](https://bytedance.sg.larkoffice.com/share/base/form/shrlg7vFArGhg9V20neYCEwIKrb).
   TikTok starts within 10 working days and then sends a questionnaire about data security by e-mail. An ISO 27001
   certificate, a SOC 2 report or a recent penetration test help. You cannot follow the progress anywhere, so watch the
   mailbox.

## 2. Connect the account

First set the TikTok account to **accept direct messages from everyone** in the TikTok app. Otherwise the owner has to
accept every new person by hand before the program hears of them.

1. In [My Apps](https://ads.tiktok.com/marketing_api/apps/) open your app, then **App Detail > Basic Information**, and
   copy the **TikTok account holder authorization URL**. Add `&disable_auto_auth=1` to its end.
2. Open the address in a browser where the TikTok account is logged in, and allow everything that it asks for.
3. TikTok sends you to your redirect URL. Copy the value of `code` from the address bar. It works once and only for
   10 minutes. If the address shows it encoded (`%2A` and the like), decode it first.
4. Exchange the code for tokens. Put the request into a file, so that the secret does not stay in the shell history:

```sh
umask 077
cat > request.json <<'END'
{"client_id": "APP_ID", "client_secret": "APP_SECRET", "grant_type": "authorization_code",
 "auth_code": "CODE", "redirect_uri": "https://example.com/tiktok/"}
END
curl -s https://business-api.tiktok.com/open_api/v1.3/tt_user/oauth2/token/ \
  -H "Content-Type: application/json" -d @request.json
rm request.json
```

The answer contains `open_id`, `access_token` and `refresh_token`.

## 3. Write the secrets

One folder, one file per value, nothing else in the files.

| File | Content |
|---|---|
| `access_token` | `access_token` from the answer. It lives for one day |
| `refresh_token` | `refresh_token` from the answer. With it the program renews the access token by itself |
| `app_secret` | The secret of the developer app. TikTok signs every webhook with it |
| `verify_token` | Any word. The program expects the file, TikTok does not use it |

With the systemd unit from `deploy/`, `refresh_token` has to be passed to the service. Do this only for TikTok instances,
with `systemctl edit dmtrigger@NAME`:

```ini
[Service]
LoadCredential=refresh_token:/etc/dmtrigger/secrets/%i/refresh_token
```

## 4. Write account.toml

```toml
name = "shop-tt"
channel = "tiktok"
account_id = "_000..."                          # open_id from the answer
app_id = "1234567890"                           # the id of the developer app
username = "myshop"
public_url = "https://bot.example.com/tt"
listen_port = 8701

[tiktok]                                        # both lines are optional
button_hint = "Reply with a number"             # the line under a numbered list; "" for none
register_webhook = true                         # false: you register the address yourself
```

The web server in front has to pass `https://bot.example.com/tt/webhook` to `listen_port`.

## 5. Start

```sh
dmtrigger check-meta --account account.toml --secrets credentials
dmtrigger serve --account account.toml --secrets credentials
```

`check-meta` works while the first access token is fresh. It says whether the token belongs to `account_id` and may send.
The outcome `permanent` with `"code": 0` means that one of the two is wrong.

`serve` registers the webhook by itself. **TikTok keeps one address per developer app, not per account.** The program that
registered last receives the events of all accounts of the app, and it ignores accounts that are not its own. For a second
account use a second app, or set `register_webhook = false` and put your own distributor in front.

Write a code word to the account from another TikTok account, and the answer should arrive.

## The tokens afterwards

The program renews the access token when less than 6 hours are left. The new pair is in `tiktok.json` in the state
directory, readable only for the program, and it replaces the two files from step 3.

- Never copy `tiktok.json` to a second instance and never restore an old copy of it.
- **After a year the authorization ends.** The owner gets the alert that the token was rejected. Repeat step 2, replace
  `access_token` and `refresh_token`, restart. The program sees that the refresh token is new and drops the old
  `tiktok.json`.
- The same steps help when the log says `authorize the account again`. If the log says that the stored tokens cannot be
  read, also delete `tiktok.json`.
- Without the file `refresh_token` everything works, but for one day only.

## What is different in TikTok

**The window is 48 hours**, not 24, and starts with the last message of the person. After somebody's first message TikTok
allows 10 messages until they write again. When they have written again, there is no such limit. TikTok would also allow
three messages after the 48 hours. The program does not use them. Nobody can be written to who has not written first.

**Buttons.** TikTok has real buttons only on a small card: up to 40 characters of text without a line break and up to
3 buttons of up to 20 characters, no links. Keep a message that short and people get buttons. Everything else becomes text:

```
Which of the two colours would you like to have?

1. Red
2. Blue

Reply with a number
```

The person writes `2` or `Blue`, and the flow goes on as if the button had been pressed. This counts only when it is clear:

- the list is the last thing the program sent, TikTok confirmed it, and nobody has answered by hand from the TikTok app
  since;
- the answer was written after the list arrived. The program compares TikTok's time with the clock of the server, so keep
  the clock of the server synchronised;
- the text is nothing but the number or the title;
- only one button fits, and the message does not quote another one.

In all other cases it is an ordinary message: a missed press is better than a wrong one. `STOP` always stays `STOP`. The
buttons of a card do not depend on any of this, because TikTok names the pressed button.

**Links, images and cards** are sent as text with the address in it.

**No code words under videos.** TikTok reports comments, but allows a direct message only as an answer to comments that
TikTok itself has marked as a wish to buy, only for accounts from the US, Vietnam, Indonesia and Thailand, and the event
does not name the video. A code word under a video would stay without an answer most of the time, so the program does not
offer it. Ask people to send the word as a direct message.

**Links to the chat.** `https://tiktok.me/USERNAME?ref=spring` opens the chat on a phone and starts the flow whose link
trigger has the ref `spring`, as soon as the person writes the first message. The same goes for messaging ads.

**Subscribers.** TikTok says with every message whether the person follows the account. `contact.is_follower` and
`follow_gate` use the value from the last message.

**People from the EEA, Switzerland and the UK** cannot be answered: TikTok reports that they wrote, without the text and
without the sender.

## Facts and sources

CONFIRMED means that it is written in TikTok's own documentation.

| Fact | State |
|---|---|
| Not offered for accounts from the EEA, Switzerland, UK; US with an extra review; account types; forms and times ([access][access], [privacy review][dspr], [US review][us]) | CONFIRMED |
| Authorization address, permissions, `disable_auto_auth` ([authorization][auth]), rules for the redirect URL ([page][redirect]) | CONFIRMED |
| `tt_user/oauth2/token/`: code valid for 10 minutes, once; access token one day, refresh token one year; `open_id` is the `business_id` ([token][token], [authentication][authentication]) | CONFIRMED |
| `tt_user/oauth2/refresh_token/` returns a new pair ([refresh][refresh]) | CONFIRMED |
| `tt_user/token_info/get/` returns `creator_id` and `scope` ([token info][info]) | CONFIRMED |
| `business/message/send/`: recipient is the conversation, text up to 6000 characters, cards, `message_id` in the answer ([send][send]) | CONFIRMED |
| Only people who wrote first ([overview][overview]); 10 messages, 48 hours, three more afterwards ([limits][limits]) | CONFIRMED |
| Images need an upload and are not available in every country ([upload][upload], [capabilities][capabilities]) | CONFIRMED |
| Events, `unique_identifier`, `is_follower`, `reply_source_payload` with the id of the pressed button ([events][events]) | CONFIRMED |
| `unique_identifier` belongs to every message event and equals `from_user.id` of a person ([events][events]). An event without it is ignored, and the log says so | CONFIRMED |
| `business/webhook/update/` with `DIRECT_MESSAGE` ([register][register]); repeated for up to 72 hours, possibly twice ([webhooks][webhooks]) | CONFIRMED |
| `TikTok-Signature: t=...,s=...`, HMAC-SHA256 of `<t>.<body>` with the app secret; the tolerance is up to the receiver ([signature][signature]). The program allows 5 minutes | CONFIRMED |
| The codes in the body decide, not the HTTP status ([general codes][codes], [messaging codes][dmcodes]); 5 minutes of waiting after the limit per minute ([rate limits][rates]) | CONFIRMED |
| Comments: `comment.update` ([event][comments]), answer by message only to comments that TikTok picked ([Comment-to-Message][c2m]) | CONFIRMED |
| `tiktok.me` links with `ref` ([page][links]) | CONFIRMED |
| Approval can take a few days, the account must be linked to a business account ([Chatwoot][chatwoot], [respond.io][respondio]) | FROM A PARTNER'S DOCS |
| The signature covers the raw bytes of the body; 5 minutes of tolerance work in practice ([chatbotx][chatbotx], in its TikTok integration) | FROM A PARTNER'S CODE |
| Does a repeated webhook get a new `t`? If not, repeats after more than 5 minutes are refused, for example after an outage | NOT CONFIRMED |
| Does a renewal end the old refresh token at once? The program assumes that it does. If it crashes in the moment between the renewal and saving it, the account may have to be authorized again | NOT CONFIRMED |
| Does a renewal extend the year? The example in the docs suggests that it does not | NOT CONFIRMED |
| Can the `conversation_id` of a person change? The program is ready for it: it knows people by `unique_identifier` | NOT CONFIRMED |
| Does TikTok check the webhook address with a GET request? None is documented | NOT CONFIRMED |
| Can people tap links inside a message? Are cards shown in every country and app version? | NOT CONFIRMED |
| May somebody be answered who only opened a link and wrote nothing? The program waits for a message | NOT CONFIRMED |

[access]: https://business-api.tiktok.com/portal/docs?id=1832184145137922
[dspr]: https://business-api.tiktok.com/portal/docs?id=1832184206708737
[us]: https://business-api.tiktok.com/portal/docs?id=1832184219753474
[auth]: https://business-api.tiktok.com/portal/docs?id=1832184159540418
[redirect]: https://business-api.tiktok.com/portal/docs?id=1832209711206401
[token]: https://business-api.tiktok.com/portal/docs?id=1833997638479041
[authentication]: https://business-api.tiktok.com/portal/docs?id=1832184175482945
[refresh]: https://business-api.tiktok.com/portal/docs?id=1833997679342594
[info]: https://business-api.tiktok.com/portal/docs?id=1765927978092545
[send]: https://business-api.tiktok.com/portal/docs?id=1832184403754242
[overview]: https://business-api.tiktok.com/portal/docs?id=1832184236919810
[limits]: https://business-api.tiktok.com/portal/docs?id=1854823717597185
[upload]: https://business-api.tiktok.com/portal/docs?id=1832184437720193
[capabilities]: https://business-api.tiktok.com/portal/docs?id=1836061597865986
[events]: https://business-api.tiktok.com/portal/docs?id=1832190670631937
[register]: https://business-api.tiktok.com/portal/docs?id=1832184470423554
[webhooks]: https://business-api.tiktok.com/portal/docs?id=1759977800177665
[signature]: https://business-api.tiktok.com/portal/docs?id=1759978341579777
[codes]: https://business-api.tiktok.com/portal/docs?id=1737172488964097
[dmcodes]: https://business-api.tiktok.com/portal/docs?id=1832184306529874
[rates]: https://business-api.tiktok.com/portal/docs?id=1740029171730433
[comments]: https://business-api.tiktok.com/portal/docs?id=1810515104773122
[c2m]: https://business-api.tiktok.com/portal/docs?id=1843697551083522
[links]: https://business-api.tiktok.com/portal/docs?id=1839594049581249
[chatwoot]: https://developers.chatwoot.com/self-hosted/configuration/features/integrations/tiktok
[respondio]: https://respond.io/help/tiktok/tiktok-quick-start
[chatbotx]: https://github.com/ChatbotXIO/ChatbotX
