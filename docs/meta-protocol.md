# Instagram comment-to-DM protocol reference

Facts come from Meta's documentation, from live tests, and from reading open source projects.
Their licences: openreply (MIT), comment-to-dm (MIT), chatbotx (MIT except `apps/builder/src/enterprise`),
**director (AGPL)** and **brightbean-chat (AGPL)** – facts marked [AGPL] are ideas only, never copy their code.

## Facebook Login setup (checked live on 2026-12-17)

- One Meta app per Instagram account, Development mode, "Unified login" (Facebook Login for Business). Token `EAA…` works
  only on `graph.facebook.com`; `graph.instagram.com` answers "Cannot parse access token".
- Node for sends: `POST https://graph.facebook.com/v24.0/{ig_user_id}/messages`, token in `Authorization: Bearer`.
- A comment from a user with **no role** in the app reached the webhook, and a private reply to it was delivered.
- Account-level subscription (`GET /{ig_user_id}/subscribed_apps`) already includes `messaging_postbacks`.
  App-level subscription is managed with the app token `app_id|app_secret`:
  `POST /{app_id}/subscriptions object=instagram&fields=comments,messages,messaging_postbacks&callback_url=…&verify_token=…`.
- Webhook signature is HMAC-SHA256 with the **Facebook app secret** (verified against two captured events).

## 1. Request bodies

Private reply with postback button (the only message allowed after a comment):
```json
{"recipient": {"comment_id": "<COMMENT_ID>"},
 "message": {"attachment": {"type": "template", "payload": {
   "template_type": "button", "text": "<=640 chars",
   "buttons": [{"type": "postback", "title": "<=20 chars", "payload": "<=1000"}]}}}}
```
DM to IGSID with link button(s) (max 3): same shape with `"recipient": {"id": "<IGSID>"}` and
`{"type": "web_url", "url": "https://…", "title": "<=20"}`. Text only: `{"recipient":{…},"message":{"text":"…"}}`.
Public reply: `POST /{comment_id}/replies` with `message` (text only, up to 2200 chars, callable many times).
Hide a comment or show it again: `POST /{comment_id}?hide=true|false` -> `{"success": true}` (Meta docs read 2026-12-22,
[ig-comment], **not yet tried live**). Same permission as the public reply. Comments of the owner of the post stay
visible in any case, comments under live video are not supported, and collaborators of a post can only read its comments.
Sources: openreply `lib/meta/client.ts:192-303,376-509`; chatbotx `integrations/instagram-facebook/src/apis/comment.ts:14-32`.

Image, quick replies and cards (DM only; read in the Meta docs on 2026-12-21, **not yet tried live**):
```json
{"recipient": {"id": "<IGSID>"}, "message": {"attachment": {"type": "image", "payload": {"url": "https://…"}}}}
{"recipient": {"id": "<IGSID>"}, "message": {"text": "…", "quick_replies": [
   {"content_type": "text", "title": "<=20 chars", "payload": "…"}]}}
{"recipient": {"id": "<IGSID>"}, "message": {"attachment": {"type": "template", "payload": {
   "template_type": "generic", "elements": [{"title": "<=80", "subtitle": "<=80", "image_url": "https://…",
     "buttons": [{"type": "postback", "title": "…", "payload": "…"}]}]}}}}
```
- Image: png or jpeg, up to 8 MB. An image has no caption, so it is a separate call before the text. The Messenger
  Platform page (`graph.facebook.com`) shows the key `attachment`, the Instagram Login page (`graph.instagram.com`)
  shows `attachments` with the same object. The client picks the key by `graph_host`.
- Quick replies: at most 13, plain text only, a longer title is truncated at 20 characters. Phone and email quick
  replies are disabled for Instagram, and quick replies are not shown on desktop. No payload limit is documented.
- Generic template: at most 10 elements, 3 buttons per element, only `postback` and `web_url` buttons. An element needs
  at least one property besides `title`. The template is not shown in the web version.
- Sources: developers.facebook.com `docs/messenger-platform/instagram/features/{send-message,quick-replies,generic-template}`,
  `docs/instagram-platform/instagram-api-with-instagram-login/messaging-api`.

Limits: plain text 1000 **bytes** (≈500 Cyrillic chars); button-template text 640 chars; button title 20; 3 buttons;
postback payload 1000; public reply 2200.

## 2. Webhooks

- Comments: `entry[].changes[]` with `field:"comments"`, `value: {id | comment_id, text, from{id,username},
  media{id, media_product_type, original_media_id?}, parent_id?}`. Unified login may send `value.comment_id`
  instead of `value.id` – accept both. No edit/delete events. Our live sample (2026-12-17) used `value.id`.
- Live comments: the same shape with `field:"live_comments"` and `value.comment_id` (Meta docs, 2026-12-21, no live
  sample yet). The field has its own subscription and needs `instagram_manage_comments`
  (`instagram_business_manage_comments` for Instagram Login). A private reply is possible only during the broadcast,
  and public replies under a live video are not supported at all. There is no webhook for the end of a broadcast, so
  we answer within 10 minutes of the comment or not at all, and skip public reply nodes.
  Sources: `docs/instagram-platform/private-replies`, `…/reference/ig-comment/replies`, `…/webhooks/{examples,fields}`.
- Messaging: `entry[].messaging[]` with `sender.id`, `recipient.id`, `timestamp` (ms) and either
  `message{mid,text,is_echo,is_deleted,is_unsupported,quick_reply{payload},attachments}` or
  `postback{mid,title,payload}`. Postbacks never arrive under `changes`.
- A quick reply press is a `message` with `text` (the title) and `quick_reply.payload`. We read it as a postback and
  never as a typed DM. A `quick_reply` without a payload is an ordinary DM.
- Drop: own comments (`value.from.id == entry.id`, our public replies come back as comments), echoes
  (`is_echo` or `sender.id == entry.id`), unsupported messages, events whose `entry.id` is not ours.
- A message the person has unsent arrives again with `is_deleted` and the same `mid`. Meta requires its content to go,
  so `erasure.forget_message` removes the text everywhere we keep it, and the panel shows "Unsent message".
- Signature: header `X-Hub-Signature-256: sha256=<hex HMAC-SHA256(app_secret, raw body)>`, constant-time compare,
  before JSON parsing. GET verify: echo `hub.challenge` when `hub.mode=subscribe` and `hub.verify_token` matches.

## 3. Follow check

`GET /{IGSID}?fields=username,is_user_follow_business`. Answers "User consent is required" until the user tapped a
button or messaged us (Meta: a comment alone gives no consent; checked 2026-12-21). `contact.is_follower` in a graph
is the same read, so before the first press it is an unknown status and every predicate on it is false. A fresh follow read `false` at 17 s and `true` by ~68 s (openreply), so re-check at +20 s
and +40 s (`openreply/lib/queue/dm-worker.ts:70-92,1169-1207`).

## 4. Errors

| Error | Meaning | Handling |
|---|---|---|
| 100 / 2534001 | thread archived/deleted **or** Instagram refuses all new conversations from the account | 3 refusals from different users within 10 min with no delivery between = account block, pause 30 min (openreply `rate-limiter.ts:51-63`) |
| 100 / 2534025 | comment not eligible for private reply | permanent, skip |
| "The comment is invalid for a private reply" | second private reply to the same comment | permanent, mark spent |
| 100 or 200 / 2534037 | another app owns the thread | first reply may pass, later sends fail; conflict with another automation tool on the same account |
| 613 / 2534040, 4, 17, 32, 80002, HTTP 429 | rate limit | pause account 15 min (+jitter), then resume spread out |
| 368 | the account is blocked for a while for breaking Meta's rules | `blocked`: pause everything 1 hour, alert `account_blocked`, keep the message |
| 10, 200-299 on a send | permission withdrawn | `blocked`, the same as 368. With a subcode about one person or one conversation (`PERMANENT_SUBCODES` in `meta.py`) and for reads: permanent |
| 551 | user unavailable | permanent for that user |
| 190 | token invalid/expired | stop account, alert owner |
| 2018001 | invalid IGSID | permanent |
| 2018028, 10 / 2534022 (reported by other integrators, not in our logs yet) / "outside of allowed window" | 24 h window closed | permanent for that send |
| code 1 / 2 / 5xx on /messages | **may already be delivered** | mark `unconfirmed`, never retry (avoid duplicate DM) |

Windows: private reply ≤ 7 days after the comment; normal DM ≤ 24 h after the user's last action (button press or message).
Caps: Meta documents 750 private replies/hour, but Instagram blocked accounts at ~85–134/hour; openreply recommends 90/hour.

Meta documents these messaging limits per Instagram professional account (read 2026-12-21, [overview], section Rate
Limiting, and <https://developers.facebook.com/docs/graph-api/overview/rate-limiting>): Send API 100 calls per second for
text, links, reactions and stickers and 10 per second for audio and video; private replies 750 per hour to comments on
posts and reels and 100 per second to live comments; Conversations API 2 calls per second. There is **no documented
hourly limit for DMs**, so our caps are our own cautious choice. They are set in `[limits]` of `account.toml`, and 0
means no cap:

| Setting | Default | What it counts |
|---|---|---|
| `dms_per_hour` | 600 | Answers of flows and keywords, manual replies and API sends |
| `campaign_dms_per_hour` | 200 | Broadcasts and sequences |
| `hide_comments_per_hour` | 60 | Spam comments hidden or shown again (`moderation.py`); Meta documents no limit of its own for this |

A message refused as `blocked` goes back to the queue behind the others and is tried again after the pause, or expires when
its window closes earlier. When other messages of the same kind have arrived in the meantime and this one is refused with
the same code again, the refusal is about this message, and it fails without another pause.

One person gets at most 40 automatic messages an hour (`MAX_PER_HOUR` in `flow_messages.py`). Beyond that the flow run ends
with the error `contact_hourly_cap`. Replies written by a human are neither counted nor stopped.

All are counted apart, and campaign messages have the lowest priority in the queue. A campaign therefore never
delays an answer, and the account sends at most the sum of both DM caps. A message that waits for a cap until the 24-hour window
closes expires and is not sent late. With the default, a broadcast to 1000 people takes about five hours.

## 5. Quota headers

`X-Business-Use-Case-Usage` → `{"<id>":[{call_count,total_cputime,total_time,estimated_time_to_regain_access}]}`
(minutes). Pause for the max regain time; if any figure ≥ 90 % pause 30 s (chatbotx `packages/utils/src/meta-usage.ts`).

## 6. Keyword matching ideas

Unicode whole word `(?<![\p{L}\p{N}])kw(?![\p{L}\p{N}])` after NFC, emoji → space, lowercase, ё→е
(openreply `lib/utils/keyword-matcher.ts`, comment-to-dm `lib/utils/keyword-matcher.ts`). Do not strip combining marks
globally: it turns й into и.

## 7. Unified login (`login = "unified"`)

New Meta apps get only this login. The dashboard says that the setup with Instagram Login is not available for new apps
(seen on 2026-12-24). It is Facebook Login for Business with a configuration. The live accounts have used tokens of this
kind on `graph.facebook.com` since 2026-12-17, put on the server by hand. The login through the panel was run against the
live API on 2026-12-25.

| Step | Request |
|---|---|
| Consent screen | `https://www.facebook.com/<version>/dialog/oauth` with `client_id` (**Meta** App ID), `config_id`, `redirect_uri`, `response_type=code`, `override_default_response_type=true`, `state`. The dashboard's own link has the same parameters and adds `display=popup` and `prompt=login` |
| Code to token | form `POST https://graph.facebook.com/<version>/oauth/access_token`: `client_id`, `client_secret`, `redirect_uri`, `code` |
| Permissions, app and expiry of the token | `GET /<version>/debug_token?input_token=…` with the app token; `expires_at` 0 means that it does not expire |
| Which accounts were shared | `GET /<version>/me/assigned_instagram_accounts?fields=id,username`; `/me` itself is the system user |
| Webhooks for the account | `POST /<version>/<IG_ID>/subscribed_apps?subscribed_fields=…` |

- Permissions: `instagram_basic`, `instagram_manage_comments`, `instagram_manage_messages`. They belong to the
  configuration, so the link has no `scope`.
- **Messages do not arrive without `ads_management` while the app is unpublished** and belongs to another business
  portfolio than the account. Seen on 2026-12-25: comments arrived in seconds, private replies went out, `subscribed_apps`
  listed `messages` and `messaging_postbacks`, the Conversations API showed the messages, and Meta never called the
  webhook. With `ads_management` granted all eight test messages arrived. After it was revoked, and after a login
  without it, none did. `ads_read` and `instagram_content_publish` make no difference, and an ad account does not have
  to be shared. An app in the same portfolio as the account gets messages without it. Meta does not document this: its
  [table of fields][webhook-fields] names only `instagram_manage_messages`. Whether a published app with Advanced Access
  needs it is not known yet.
- A permission stays granted when the same portfolio logs in again with a configuration that does not ask for it. It ends
  with `DELETE /me/permissions/<permission>` or when the client removes the app.
- While the app is unpublished, the connected account must be an Instagram Tester of the app. Before the invitation was
  accepted, not even comments arrived.
- The token belongs to a system user of the client's business portfolio. The client needs a portfolio, but no Facebook
  Page.
- Meta does not document which `user_id` the `signed_request` callbacks carry here. The code compares it with the account
  id and with the `user_id` from `debug_token`. When neither matches, it asks Meta whether the token still works. If the
  access has ended, a removal of the app ends the connection, and a deletion request erases nothing but raises the alert
  `deletion_unmatched`, because the request may also be about another customer of the same app.

## 8. Instagram API with Instagram Login (`login = "instagram"`)

Read in Meta's documentation on 2026-12-21. This login type has not been run against the live API from this repository
yet: only the Facebook Login setup at the top of this file has.

### Login and token

| Step | Request | Source |
|---|---|---|
| Consent screen | `https://www.instagram.com/oauth/authorize` with `client_id` (**Instagram** app ID), `redirect_uri`, `response_type=code`, `scope` (comma-separated), `state` | [business-login] |
| Code to short-lived token | form `POST https://api.instagram.com/oauth/access_token`: `client_id`, `client_secret`, `grant_type=authorization_code`, `redirect_uri`, `code` | [business-login] |
| Short-lived to long-lived | `GET https://graph.instagram.com/access_token`: `grant_type=ig_exchange_token`, `client_secret`, `access_token` | [business-login] |
| Refresh | `GET https://graph.instagram.com/refresh_access_token`: `grant_type=ig_refresh_token`, `access_token` | [business-login] |
| Who is it | `GET https://graph.instagram.com/<version>/me?fields=id,user_id,username` | [get-started] |
| Webhooks for the account | `POST https://graph.instagram.com/<version>/<IG_ID>/subscribed_apps?subscribed_fields=…` answers `{"success":true}` | [webhooks-setup] |

- The code lives for one hour, works once, and arrives with `#_` appended, which has to be removed. `redirect_uri` must
  equal one of the OAuth redirect URIs in the dashboard. The dashboard may add a trailing slash to it. A refusal comes
  back as `error=access_denied`.
- A long-lived token lives for 60 days. It can be refreshed when it is at least 24 hours old, has not expired, and the
  account granted `instagram_business_basic`. The refreshed token is again valid for 60 days. The token the dashboard
  produces under **Generate access tokens** is long-lived as well.
- `user_id` from `/me` is the professional account id, the one in webhook `entry.id`. `id` is app-scoped.
- Scopes: `instagram_business_basic`, `instagram_business_manage_messages`, `instagram_business_manage_comments`. The
  older `business_*` names stopped working on 27 January 2025.
- The documentation shows the code exchange and `/me` answering `{"data":[{…}]}`. The code accepts a flat object too.

### Calls after connecting

Every call this service makes exists for both login types with the same node and fields. Only the host differs, and the
health check reads `/me?fields=user_id` instead of `/{ig_user_id}?fields=id`.

| Call | Permission | Source |
|---|---|---|
| `POST /{ig}/messages` with `recipient.comment_id` | `basic` + `manage_comments` | [private-replies] |
| `POST /{ig}/messages` with `recipient.id`, text or button template | `basic` + `manage_messages` | [messaging], [button-template] |
| `GET /{IGSID}?fields=username,is_user_follow_business` | `basic` + `manage_messages` | [user-profile] |
| `POST /{comment}?hide=true\|false` | `basic` + `manage_comments` | [ig-comment] |
| `POST /{comment}/replies`, `GET /{media}/comments` (at most 50, newest first, top level only) | `basic` + `manage_comments` | [comment-replies], [media-comments] |
| `GET /{ig}/media` (also with captions and previews for the post picker), `GET /{media}?fields=caption` | `basic` | [media] |

Webhook fields: `comments` and `live_comments` need `manage_comments`; `messages`, `messaging_postbacks` and
`messaging_referral` need `manage_messages` ([webhook-fields]). Meta redelivers a failed webhook for up to 36 hours ([webhooks-setup]).

### `signed_request` callbacks

Meta posts a form field `signed_request` = `base64url(signature).base64url(payload)`. The signature is HMAC-SHA256 of
the encoded payload with the app secret. The payload has `algorithm`, `issued_at`, `expires` and an app-scoped
`user_id`. The data-deletion callback has to answer `{"url": …, "confirmation_code": …}` over HTTPS, where the page at
`url` explains the state of the request in readable form ([data-deletion]). Meta sends it after a person has removed the
app and pressed **Send Request**, so the deauthorize callback comes first.

### What the documentation leaves open, and what the code does

- **Which app secret signs webhooks and `signed_request`.** The Instagram product has its own app secret next to the
  Meta one, and Meta's pages say only "App Secret". The code accepts a signature made with `app_secret` or, when that
  file exists, with `meta_app_secret`.
- **`signed_request` for Instagram Login** is not described separately. The code expects the documented Facebook format
  and compares `user_id` with every id Meta has given for the account.
- **Development mode.** [overview] and [app-review] say Standard Access is enough for your own account. [webhooks-setup]
  says `comments` and `live_comments` need Advanced Access and a live app. Our test of 2026-12-17 with a Facebook Login
  app in Development mode did receive comments from people without a role.
- **Private reply with a button template on `graph.instagram.com`.** Both parts are documented, the combination is not.
  It is verified on `graph.facebook.com` only.
- **`Authorization: Bearer`** is shown for `/messages`; `/me` and `/subscribed_apps` are shown with an `access_token`
  parameter. The code uses the header, which keeps the token out of URLs. Meta's token endpoints offer the parameter only.
- **Unsubscribing an account** is not documented, so disconnecting only forgets the token here. The owner removes the
  app in Instagram's own settings.

## 9. Starters, menu, links and ads

Read in Meta's documentation on 2026-12-21. **Nothing in this section has been run against the live API yet.**

### Starters (ice breakers) and the menu (persistent menu)

| | Instagram Login ([ice-breakers], [persistent-menu]) | Facebook host ([fb-ice-breakers], [fb-persistent-menu]) |
|---|---|---|
| Address | `graph.instagram.com/<version>/<IG_ID>/messenger_profile` | `graph.facebook.com/<version>/me/messenger_profile?platform=instagram` with a **Page** token |
| Set | `POST {"platform":"instagram","ice_breakers":[{"locale":"default","call_to_actions":[{"question","payload"}]}]}` and `POST {"platform":"instagram","persistent_menu":[{"locale":"default","call_to_actions":[{"type":"postback","title","payload"},{"type":"web_url","title","url"}]}]}` | the same bodies |
| Remove | `DELETE {"fields":["ice_breakers"]}` or `{"fields":["persistent_menu"]}` | the same; for the menu the page shows `fields` as a parameter |
| Permission | `instagram_business_basic` + `instagram_business_manage_messages` | `instagram_basic` + `instagram_manage_messages` |

- At most **4** questions. For the menu Meta recommends at most **5** items and names no hard limit. No limit for the
  length of a question or a title is documented for Instagram. Our own limits are 5 items, 80 characters for a question
  and 30 for a title.
- Several locales are possible, and `default` is required on the Facebook host. We send only `default`.
- A tap arrives as `messaging_postbacks` with `title` and `payload`. Open chats get a changed menu late, and Meta asks
  apps to handle taps on old items. Starters are not shown on a computer.
- `composer_input_disabled` and `webview_height_ratio` are described and at the same time listed as not available for
  Instagram. We send neither.
- The endpoint allows **10 calls in 10 minutes** per Page ([profile-api], a Messenger page). We stay at 8.

### Links and ads

`https://ig.me/m/<username>?ref=<ref>`; a ref has up to 2083 characters: letters, digits, `-`, `_`, `=`
([ig-me], [fb-ig-me]). Links need the Instagram app and do not work on instagram.com.

| Situation | What Meta sends |
|---|---|
| New chat, the person taps a starter | `postback.referral` |
| New chat, the person writes | `message.referral` |
| Existing chat, opened through a link | an event with only `referral`, without `mid`, webhook field `messaging_referral` |
| Click-to-Direct ad, then a message | `message.referral` with `source:"ADS"`, `ad_id`, an optional `ref` and `ads_context_data` |

### Which action opens the 24-hour window

From the [policy]: a message, a tap on a button and an ig.me link with a ref on an existing chat open it. A click on an
ad opens it only together with the person's first message, and then for up to 7 days. The page about the menu says that
a tap on an item opens it. The code therefore updates `last_user_action_at` for messages, taps and links, and **not** for
a bare `referral` with `source:"ADS"`. It keeps 24 hours after an ad as well.

### What the documentation leaves open, and what the code does

- **`messenger_profile` with a Unified Login token.** That login says to address the account by its id, because `/me` is
  the system user ([unified-login]), while the pages for this endpoint show only `/me` with a Page token. The code calls
  `graph.facebook.com/<version>/<IG_ID>/messenger_profile?platform=instagram`. A refusal is shown as
  `rejected_by_meta` or `missing_permission` and changes nothing else.
- **The name of the webhook field.** [webhook-fields] and the [webhook-examples] say `messaging_referral`, the messaging
  page for Instagram Login says `messaging_referrals`. The code asks for `messaging_referral`. When Meta refuses the list,
  it subscribes to the four older fields, so nothing else is lost.
- **`source` of a link** is `SHORTLINK`, `SHORTLINKS` or a placeholder, depending on the page. The code treats every
  source except `ADS` as a link.
- **The format of the link.** One page has `ig.me/<username>`, the other `ig.me/m/<username>`. We document the second.
- **Whether a tap on a starter also sends a `message` event.** The description of the field `messages` mentions ice
  breakers, the samples show only a postback. If both came, the question would count as typed text too.
- **Whether a link in a new chat works without starters.** Meta says to set starters for refs in new chats, but also
  shows `message.referral`. Set at least one starter to be safe.
- **A message with a `referral` and no text** is in one sample. The code starts the flow of the link and nothing else.

[ice-breakers]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/ice-breakers
[persistent-menu]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/persistent-menu
[ig-me]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/ig-me
[fb-ice-breakers]: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/features/ice-breakers
[fb-persistent-menu]: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/features/persistent-menu
[fb-ig-me]: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/features/ig-me-links
[profile-api]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/reference/messenger-profile-api
[policy]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/policy
[webhook-fields]: https://developers.facebook.com/documentation/instagram-platform/webhooks/fields
[unified-login]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/migration
[webhook-examples]: https://developers.facebook.com/documentation/instagram-platform/webhooks/examples
[business-login]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/business-login
[get-started]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/get-started
[webhooks-setup]: https://developers.facebook.com/documentation/instagram-platform/webhooks/setup
[webhook-fields]: https://developers.facebook.com/documentation/instagram-platform/webhooks/fields
[private-replies]: https://developers.facebook.com/documentation/instagram-platform/private-replies
[messaging]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api
[button-template]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/button-template
[user-profile]: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/user-profile
[comment-replies]: https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-comment/replies
[ig-comment]: https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-comment
[media-comments]: https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-media/comments
[media]: https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media
[data-deletion]: https://developers.facebook.com/documentation/development/create-an-app/app-dashboard/data-deletion-callback
[overview]: https://developers.facebook.com/documentation/instagram-platform/overview
[app-review]: https://developers.facebook.com/documentation/instagram-platform/app-review
