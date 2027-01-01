# FlowSpec v1

FlowSpec is an Instagram-only JSON document. It contains the graph, triggers and optional canvas coordinates. A saved draft and a published version use the same format, but a draft may be unfinished (see Drafts). The server keeps their publication state outside the document.

```json
{
  "schema": 1,
  "id": "gaid",
  "name": "Гайд по кнопке",
  "entry": "start",
  "variables": {},
  "triggers": [
    {"id":"comment","type":"comment_keyword","match":{"whole_word":["гайд"],"first_comment_per_user_per_post":true}},
    {"id":"dm","type":"dm_keyword","match":{"whole_word":["гайд"],"cooldown_s":600}}
  ],
  "nodes": {
    "start": {"type":"start","next":"greet","ui":{"x":0,"y":0}},
    "greet": {"type":"message","blocks":[
      {"type":"text","text":"Привет, {{contact.username}}! Нажми кнопку, чтобы получить гайд."},
      {"type":"buttons","buttons":[{"id":"get","type":"postback","title":"Получить","next":"material"}]}
    ],"ui":{"x":260,"y":0}},
    "material": {"type":"message","blocks":[
      {"type":"text","text":"Вот гайд."},
      {"type":"buttons","buttons":[{"id":"open","type":"url","title":"Открыть","url":"https://example.com/guide"}]}
    ],"next":"end"},
    "end": {"type":"end"}
  }
}
```

## Structure and validation

`schema` is the integer `1`. `id`, node map keys, trigger IDs and button IDs use `[A-Za-z0-9][A-Za-z0-9_-]{0,39}`. `name` is a nonblank string of at most 120 characters. `entry` references the sole `start` node. `variables` defaults to `{}` and maps identifiers to JSON values. `triggers` may be empty for explicit starts. The parser rejects duplicate JSON keys on import, unknown fields, non-finite numbers, invalid types, duplicate trigger IDs and duplicate button IDs within a node. A document may have at most 250 nodes and 50 triggers. Canvas coordinates are optional finite numbers at `nodes.<id>.ui.x` and `nodes.<id>.ui.y`; the React Flow adapter translates them to and from its `position` property.

| Node | Fields beyond `type` and optional `ui` |
|---|---|
| `start` | Required `next`. |
| `end` | No additional fields. |
| `message` | Required `blocks`; optional `channel` (only `instagram`), `delivery` (`auto` by default, `comment_reply` for an explicit public reply), `next` and `when:{source}` (`comment` or `dm`). Missing `next` ends the graph when there is no applicable postback branch. |
| `condition` | Ordered `branches:[{when,next}]` and required `else`. First true predicate wins. |
| `randomizer` | `variants:[{weight,next}]`, with positive integer weights, at least one choice and total weight ≤ 1,000,000. |
| `delay` | Exactly one of integer `seconds` (0–604800) or `until` (RFC 3339 UTC); required `next`. With `seconds_max` the pause has a random length between `seconds` and `seconds_max`. A past `until` is due immediately. A DM after a pause of 15 minutes or more waits in the queue behind the answers to people who have just written, commented or pressed a button, and with `messages_per_hour` it leaves the last sixth of the hour to them. It is dropped when it could not leave within an hour; the run then ends as `cancelled` with the error `follow_up_dropped`. |
| `action` | Ordered `actions` (1–20) and required `next`. |
| `goto` | Required `target` in the same graph. Use `start_flow` to call another graph. |
| `question` | Required `text`, `save_to`, `format` and `next`; optional `retry_text`, `max_retries` (0–5, default 2), `timeout_s` (60–86400, default 82800) and `else`. See Questions. |
| `ai_answer` | Optional `instructions` (up to 1000 characters, no templates), `save_question_from` (only `last_message`, the default) and the exits `answered`, `unsure` and `failed`. See AI answers. |
| `booking` | Required `none_text` and `booked`; optional `none`, `timeout` and `timeout_s` (60–86400, default 82800). To book: `service`, `day_text`, `time_text`, `confirmed_text`, `pending_text`. With `manage:true`: `manage_text`, `cancelled_text`. See Booking a time. |

The validator rejects dangling references and cycles consisting only of immediate edges; an edge crossed via `delay`, a user's press or a `question` can form a loop. Of a `booking` only `none` counts as immediate, because nothing may be free. The runtime still counts every node visit against the lifetime cap of 100 steps. At most 30 automatic runs per contact start within an hour; explicit API starts and external events are not counted. A run fails with `too_many_unanswered_messages` when it would send a 21st DM in a row to a person who has not written or tapped a button since. An ordered predicate has `field`, `op` and, for binary operators, `value`. Operators: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `contains`, `in`, `not_in`, `exists`, `is_true`, `is_false`. Comparisons do not coerce types; booleans are distinct from numbers. Missing paths evaluate false in every predicate. A present `null` satisfies `exists` and can be tested with `eq`. `contains` applies to strings or arrays, `in`/`not_in` to an array operand. Bad operand types evaluate false.

### Drafts

A draft is stored while it is still being written. Saving refuses only a broken structure: JSON shape, `schema`, identifiers, unknown and missing fields, types, enumerations, the number of nodes, triggers, blocks, buttons and actions, and a reference to a node that does not exist. Everything a person simply has not finished yet is stored and comes back in `issues:[{path,message,blocking}]`: empty texts, titles, URLs and keys, a text over a Meta limit, an empty list of actions, a reference that is empty, `null` or absent, a loop without a pause, a first answer that Meta would not accept.

Publishing and simulating always run the full validation described here and answer 422 with the same list, so nothing unfinished reaches the engine. An action that names a sequence or a flow, and a step or a condition that names a service, which does not exist or was deleted is an issue too: it can be saved and simulated, but not published. The same goes for `subscribe_sequence` in a messenger that does not allow mailings (`allows_mailings` of `GET /channel`); a flow published earlier fails at this action with `mailings_not_allowed`. Nor can an `ai_answer` be published while no model is set up in `account.toml`. A flow that exists but is not published yet is fine. A flow without triggers is reported with `blocking:false`: it can be published, and then only another flow or the API starts it.

### Message blocks

`blocks` starts with one `{type:"text",text,variants?}` block or consists of exactly one `cards` block. `variants` holds 1–40 other wordings: every run sends a random one of `text` and `variants`, always the same for the same run and step. Wordings that mention something unknown about the person are left out while at least one complete wording remains. Every wording follows the same limits. The text can be followed, in any order, by at most one `image` and at most one of `buttons` or `quick_replies`. A `{type:"buttons",buttons}` block has 1–3 buttons. Titles are 1–20 characters. A URL button is `{id,type:"url",title,url}` and requires an absolute HTTPS URL without credentials. With `product` instead of `url` it leads to a payment page (see [Payments](#payments)). A postback button is `{id,type:"postback",title,next}`. Message text after rendering is limited to 1000 UTF-8 bytes for a plain DM, 640 characters with buttons and 2200 characters for a public reply. Public replies accept text only. An automatic first response to a comment uses a private reply, requires exactly one postback button, and cannot contain a link. Subsequent graph DMs require a normal messaging window opened by a real DM or postback. An explicit public reply may be queued immediately after the private reply attempt via a message node that has both postback buttons and `next` pointing directly to a public reply. That reply's `next` must be absent or point to `end`; it runs separately while the original run waits for its postback. In the inbox, the delivery status distinguishes queued, delivered, expired and unconfirmed messages.

| Block | Shape | Rules |
|---|---|---|
| `image` | `{type:"image",url}` | Absolute HTTPS URL, no template. Meta accepts png and jpeg up to 8 MB. |
| `quick_replies` | `{type:"quick_replies",replies:[{id,title,next}]}` | 1–13 replies, titles of 1–20 characters. The text keeps the 1000-byte limit of a plain DM. |
| `cards` | `{type:"cards",cards:[{title,subtitle?,image_url?,buttons?}]}` | 1–10 cards. Title and subtitle take templates and hold 1–80 characters, before and after rendering. At most 3 buttons per card, same shapes as above, with IDs unique within the node. A card needs a subtitle, an image or a button besides its title, because Meta refuses it otherwise. |

These three blocks exist only in a DM, never in a public reply. Quick replies and postback buttons of cards behave like ordinary postback buttons: one edge per entry, and one press consumes all of its siblings. A quick reply press reaches the webhook as a message; it is processed as a press only, so its title never matches a DM keyword or answers a question.

An image is a separate Graph call with its own `send_dm` job (`run:<id>:image:<step>`) and its own line in the inbox. The text is queued by the final outcome of the image, so it cannot overtake it, and it is sent even when the image failed, expired or stayed unconfirmed. A delivered image adds no `message_delivered` event of its own; a lost one is counted as an error.

**`first_reply`.** The first answer to a comment is a private reply: text with one postback button. When the document has a `comment_keyword` or `live_comment` trigger, the validator walks everything reachable before any press and rejects a message without exactly one postback button, an `image`, `quick_replies` or `cards` message and a `question`, `ai_answer` or `booking` there. Public replies and messages with `when:{source:"dm"}` are not that first answer, so the walk continues behind them. The error message starts with `first_reply:`.

### Questions

`{type:"question",text,save_to,format,retry_text?,max_retries?,timeout_s?,next,else?}` sends `text` as a plain DM and waits. The next typed DM that the contact wrote after the question was sent is the answer. It is recorded in the inbox, its `messages.payload` gets `{"run_id":<id>}`, and it starts no other flow and no legacy word. Story replies and button presses are not answers.

- `save_to` is `contact.email`, `contact.first_name` or `field.<key>`. The value also passes the validator of the contact or of the custom field; a refusal counts as an answer that does not fit. A field that no longer exists fails the run with `not_found`. A changed field raises `field_changed`.
- `format`: `text` (trimmed), `email`, `phone` (7–15 digits with an optional `+`, stored without separators), `number` (a comma is a decimal separator unless it groups thousands; stored as a number in a number field and as typed elsewhere).
- An answer that does not fit sends `retry_text` (default `text`), at most `max_retries` times. Further messages that arrive before the retry has left do not use up another one. After the last retry the run goes to `else`.
- `timeout_s` counts from the last delivered question or retry and leads to `else` as well. Without `else` the run ends as `done`.
- STOP cancels the run. During a human takeover DMs are not answers and the timeout is held; an overdue timeout fires after the takeover.
- One open question per contact: when a newer run asks, the older run ends as `cancelled` with the error `question_superseded`.

### AI answers

`{type:"ai_answer",instructions?,save_question_from?,answered?,unsure?,failed?}` answers the person's last typed message or comment from the texts under `/api/v1/knowledge`. Setup, checks and the rules of the messengers are in [ai-answers.md](ai-answers.md).

- The visit queues an `ai_answer` job and the run waits. The model is called outside any transaction, one call at a time, while the queue goes on. After a restart the call is repeated once.
- `answered`: the answer goes out as an ordinary `send_dm` job of this step, and the run continues when it is delivered. `unsure`: no fitting text, or an answer that must not be sent. `failed`: no model, an error, the daily limit, or a closed messaging window.
- `unsure` or `failed` without a target ends the run, sets `needs_reply` on the thread and raises the alert `ai_needs_person`, once per person and hour.
- STOP, a pause, a reply by hand and the erasure of the person drop the answer; the run ends as `cancelled` with the error `ai_answer_dropped`. When a newer run of the same person asks, the older one ends with `ai_answer_superseded`. One message is asked about by one run only: a run that comes to `ai_answer` with a message another run has taken ends the same way. Several `ai_answer` nodes in one run all work.
- All three exits are immediate edges: a loop needs a `delay`, a press or a `question`.
- In the simulator `ai_exits` picks the exits in order. The message has the text `[AI answer]` and `ai:true`. Without a value the run stays `waiting`.

### Booking a time

```json
{"type":"booking","service":"service1","day_text":"Which day suits you?","time_text":"And what time?",
 "confirmed_text":"See you {{booking.service1.starts_at_text}}","pending_text":"I will confirm it soon.",
 "none_text":"Nothing is free at the moment.","booked":"thanks","none":"other","timeout":"remind"}
```

The step offers the free days of a service, then the times of the chosen day, as quick replies. Services, bookings and free times belong to the account and not to a flow: see `/booking-services` and `/bookings` in `openapi.yaml`.

- **Exits.** `booked` after a time was taken, `none` when nothing is free, the person has 3 bookings ahead already or chose "None of these", `timeout` when nobody pressed for `timeout_s` seconds after the last list. Without an exit the run ends as `done`.
- **Texts.** `confirmed_text` is sent when the booking is final, `pending_text` when the service waits for the owner. The step adds the day with the time zone, or a notice, below or above `day_text`, `time_text`, `manage_text` and `none_text`, so these hold at most 700 UTF-8 bytes. The choices and notices of the step itself are English, or Russian when one of its texts has Cyrillic letters.
- **Pages.** A list that does not fit into one message (13 choices, 10 in WhatsApp, Telegram, TikTok and VK) ends with "More". Every message replaces the one before it: earlier buttons, and buttons of an earlier run of the same person, do nothing. A run that has booked or cancelled already is not ended by a newer one: its answer goes out and it continues.
- **A place that went meanwhile.** The check and the booking are one transaction. A press on a time that is taken by now gets "This time is already taken." and the current list. When the time zone of the service has changed since the list was sent, a press books nothing and gets the times of that day anew.
- **An answer that came too late.** `confirmed_text` and `pending_text` are dropped when the booking has changed before they were sent. If the owner has confirmed it by then, the step sends `confirmed_text` instead. If it is cancelled or over, the run ends as `cancelled` with the error `booking_changed`.
- **`manage:true`** shows all bookings the person has ahead, of every service, with a button to cancel each, in pages that also keep the text within one message. With bookings of several services the list and the buttons are numbered. `none` follows a cancellation and an empty list, `booked` the button "Keep". A flow with a keyword such as "my booking" and this one step is enough.
- **Paths.** `booking.<service>.starts_at_text` works in texts and conditions, `booking.<service>.active` (boolean, only `is_true` and `is_false`) in conditions. They describe the next booking of the person at this service; the first path is missing when there is none. Right after the step it is the booking of this run.
- The times are the wall clock of the service's time zone. A time that the clocks skip in spring is not offered, and an hour that comes twice in autumn is offered once. A window that would close in the skipped hour closes when the clocks jump. A service that a published flow names cannot be deleted, and a flow that names a service which is gone, also in a text, cannot be published.
- **Reminders** and the texts about a decision of the owner belong to the service, where `{{booking.starts_at_text}}` is the booking in question. A reminder is planned when the booking is confirmed and is not sent after the messaging window has closed.

### Templates

Templates are interpolated in message text and in the string values of action request bodies and notification text. Supported paths are `contact.username`, `contact.first_name`, `contact.email`, `contact.ig_id`, `contact.tags` (array of tag keys, use `contains`), `contact.optin`, `field.<key>`, `flow.<key>`, `message.text`, `trigger.media_id`, `trigger.ref`, `trigger.ad_id` and `now`. `trigger.ref` and `trigger.ad_id` exist only when the event that started the run came through a link or an ad. A missing or null value renders as an empty string, strings are copied verbatim, and other JSON values use their JSON representation. Conditions have one more path, `contact.is_follower` (boolean). It is not available in templates. A condition that uses it queues a `read_follower` job, waits for a live Graph read and continues with an answer at most 60 s old. When the read fails, or Meta does not tell (the person has not messaged or pressed anything yet), the path is missing and every predicate on it is false. Texts and conditions also know `booking.<service>.starts_at_text`, conditions `booking.<service>.active` (see Booking a time). The other paths for conditions only are `account.is_open` (see Working hours), `link.<node id>.<button id>` (see Opened links) and `payment.<product id>` (see Payments). No evaluation, attribute traversal, dynamic URL interpolation or interpolation of button target IDs. Use the same paths in conditions. Contact and field values are read when each live step executes; `now` is the current UTC instant in RFC 3339 form.

### Working hours

`account.is_open` (boolean) tells whether the account is open at the moment the condition runs, so a condition behind a `delay` is answered by the time after the delay. It works in conditions only, never in templates, and takes only `is_true` and `is_false`. The hours belong to the account and not to a flow: `PUT /hours` saves them, `GET /hours` returns them with `open_now` or `null` when they are not set, `DELETE /hours` removes them.

```json
{"timezone":"Europe/Moscow","days":{"mon":[["10:00","14:00"],["15:00","20:00"]],"fri":[["22:00","06:00"]],"sun":[["00:00","24:00"]]}}
```

- The days are `mon` to `sun`; a day that is left out or has an empty list is closed. A day has at most 3 intervals, and they must not overlap.
- The start belongs to the interval, the end does not. The end may be `24:00`. An end earlier than its start is in the next day, so Friday's `22:00` to `06:00` lasts until Saturday morning.
- Times are the wall clock of `timezone`, an IANA name the server has data about. A change to summer or winter time needs no edit.
- Without saved hours the path is missing and every predicate on it is false, `is_false` included, so the run goes to `else`. The same happens if the server loses the data about the time zone. `check_flow` warns about a flow that asks for hours that are not set.
- The hours contain nothing about people. They stay when a person is erased or another account is connected.

### Opened links

`link.<node id>.<button id>` (boolean) tells whether the person has opened the link of that button, so a flow can remind those who have not. The button is a `url` button of the same flow, in a buttons block or on a card; the node id is part of the path because button ids are unique within a node only. The path works in conditions only, never in templates, and takes only `is_true` and `is_false`. A path without such a button is a gap: a draft is saved with it, publishing is refused.

```json
{"type":"condition","branches":[{"when":{"field":"link.guide.open","op":"is_false"},"next":"remind"}],"else":"end"}
```

- The answer is about this run only and is read when the condition runs. If the run has sent the button several times, opening any of them counts. A link that is opened later changes nothing until the run comes to a condition again.
- The path is missing and every predicate on it is false, `is_false` included, when the run has no counted link of that button: `track_links` is off, the message was not sent, the link stayed direct because our address would not fit into the message, or the data of the run has reached its retention age. The run then goes to `else`.
- Put a `delay` between the message and the condition, otherwise nobody has had time to open the link. `check_flow` warns about a missing pause and about a flow that asks while openings are not counted.

### Payments

A URL button with `product` sells a payment product, in a buttons block or on a card: `{id,type:"url",title,product}`. The products are kept outside of the flow, see `/payment-products` and [payments.md](payments.md). When the message is queued, the person gets the link of the product with an order number of their own. A message that is sent again, or a run that continues after a restart, keeps the number of the same button.

```json
{"type":"condition","branches":[{"when":{"field":"payment.course","op":"is_true"},"next":"lessons"}],"else":"offer"}
```

- `payment.<product id>` (boolean) tells whether the person has paid for the product, in this run or in any earlier one. It works in conditions only, takes only `is_true` and `is_false`, and is always known. A payment that needs a look by the owner does not count.
- An empty product is a gap: a draft is saved with it. A product that does not exist refuses publishing. When it is deleted later, a run that has to send its button fails with `payment_product_missing`.
- After the payment the person gets the tag of the product. Use a `tag_added` trigger to answer at once.
- With `dry_run` in `account.toml` no order is created and the button keeps the plain link.
- A simulation orders nothing. `inputs.payments` names the products the person has paid for: `{"course": true}`.
- A flow file keeps the button and the condition without the product, because products belong to the account.

### Triggers

Each trigger is `{id,type,match?}`. `comment_keyword`, `dm_keyword`, `story_reply`, `story_mention`, `welcome`, `default_reply` and `live_comment` accept a text match object. Positive groups `whole_word`, `contains`, `equals`, `starts_with` are arrays of strings. At least one supplied positive value must match; with none supplied any message qualifies. `exclude` is an exclusion array of whole words; `not_contains` rejects configured substrings. Matching uses Unicode NFC, case folding and ё/е equivalence, with word boundaries for `whole_word`. Only `comment_keyword` and `live_comment` accept `media_ids:[string]` and `first_comment_per_user_per_post:bool`, and only `comment_keyword` accepts `next_media:bool` (see [the next post](#the-next-post)). `cooldown_s` (0–604800) can apply to any trigger. `postback` accepts an exact `payload` and never matches internal run or legacy button namespaces. `external_event` requires `match.name`; `tag_added` requires `match.tag`; `field_changed` requires `match.field`. Default reply runs only if no primary flow or legacy keyword claims the DM. Welcome matches the first user DM, unless a link, an ad, a starter or the menu has already started a flow for this person. API-posted external events cannot impersonate trusted Instagram events, open a messaging window or bypass consent.

`live_comment` listens to the webhook field `live_comments`, which needs its own subscription. For the rest of the graph it is a comment (`when:{source:"comment"}` applies), with two differences set by Meta: the private reply must leave within 10 minutes of the comment, because it is possible only during the broadcast, and public replies are skipped, because a live video has none. Legacy words ignore live comments.

#### The next post

```json
{"id":"reel","type":"comment_keyword","match":{"whole_word":["guide"],"next_media":true}}
```

`next_media:true` binds the trigger to the next post or reel: the earliest one that Meta dates after the publication of the flow. It excludes `media_ids`. Until there is such a post the trigger matches nothing. The post is found at the first comment under a post that is not known yet, or by the regular poll for lost comments, and is then never replaced, even when it is deleted. The posts are read back to the publication; if there are more than about 1000 of them, the trigger goes on waiting. A comment written before the publication does not start the flow. A comment that such a trigger would take is put aside while it is not known whether its post is the next one, for example because Meta does not answer: it waits for up to 30 minutes, and then the other flows may answer it. Other comments never wait. `GET /flows/{id}` shows the state in `next_media`.

- The binding belongs to the flow and the trigger `id`, not to the version, so publishing the flow again with the same trigger keeps the post, and a trigger with a new `id` waits for a new one (in the panel: "Wait for another post"). Publishing the flow without the trigger, or without its `next_media`, also ends the binding.
- A flow that is stopped and published again keeps a post it has found. If it was still waiting, it waits for the first post after the new publication: posts that came out while it was stopped do not count.
- Several flows can wait for the same post. Each is bound to it, and the usual order decides which one answers.
- A scheduled post counts from the moment it is out. Meta gives whole seconds, so a post of the same second as the publication counts as later. A clock of the server that differs from Meta's by more than 5 seconds is corrected with the `Date` of Meta's answer.
- The simulator treats a sample comment as written under the bound post, as it does for `media_ids`.

#### Links and ads

```json
{"id":"site","type":"ref_link","match":{"ref":["summer","bio"],"cooldown_s":600}}
{"id":"ad","type":"ad_click","match":{"ad_ids":["23850000000000"],"ref":["promo"]}}
```

`ref_link` starts a flow for `https://ig.me/m/<username>?ref=<ref>`, `ad_click` for a Click-to-Direct ad. Every filled list must contain the value of the event; without lists the trigger matches any link or any ad. A ref is compared exactly, including upper and lower case. It has 1–2083 characters (letters, digits, `-`, `_`, `=`), in a link for Telegram at most 64 and for MAX at most 128, an ad id is a string of digits, and a list has at most 100 entries. A ref in another form is ignored. Anybody can write any ref into a link, so do not treat it as proof of anything.

A click on an ad does not open the 24-hour window by itself. An ad that opens an existing chat without a message starts its flow only while the window is open.

#### Starters and the menu

They belong to the account and not to a flow: `PUT /messaging-profile` names the flow of each item. No trigger is needed in that flow, only a published version. A tap on an item that no longer exists, or whose flow is stopped or deleted, counts as typing the item's text. Like `start_flow`, an item does not prevent its flow from being deleted; `GET /messaging-profile` then shows `flow_status:"missing"`.

#### Which flow starts

One event starts at most one run. The first of these that can start takes the event:

1. A STOP word: the person is opted out and nothing starts. Only the person can come back: the message `START`, `subscribe`, `старт` or `подписаться` opts them in again and is then handled like any other message. The Start button of a messenger does not.
2. `ref_link` or `ad_click`. A trigger with more filled lists goes first, so an exact ref goes before "any link".
3. The flow of the tapped starter or menu item.
4. For a typed message: the open question of a running flow.
5. Legacy code words, then keyword, story and `postback` triggers.
6. `welcome`.
7. `default_reply`.

Within one step the order is the flow id, then the position of the trigger. A trigger that is held back by its cooldown lets the next one try. A person who has opted out or whose chat is taken over starts nothing. For `when:{source}` a run started by a link, an ad, a starter or the menu has the source `dm`.

### Actions

Every action is an object with `type` and exactly the fields below. Nullable fields are explicitly marked.

| Action | Parameters |
|---|---|
| `add_tag`, `remove_tag` | `tag` key. |
| `set_field`, `unset_field` | `field` key; set also accepts typed `value`. |
| `set_optin`, `set_optout` | None. |
| `start_flow` | `flow_id` of a published flow. Child runs share a causal chain and depth cap. |
| `subscribe_sequence`, `unsubscribe_sequence` | `sequence` key. |
| `http_request` | `url`, `method` (`GET` or `POST`), optional JSON `body` for POST, optional `response_map` mapping custom field keys to arrays of JSON object keys. No credentials or URL templates. Whoever may not change flows sees only the method and the host. |
| `notify_admin` | `text`. |
| `pause_automation` | Optional positive `seconds`; omission pauses until manual resume. |
| `resume_automation` | None. |
| `assign_thread` | `assignee` (string or null). |
| `set_thread_status` | `status`: `open`, `closed` or `snoozed`. |

The simulator uses a supplied contact, fields and event. It uses `seed` and `now` from the request (both default to zero), advances a virtual clock for delays and consumes the supplied `presses` (button and quick reply IDs) and `answers` (strings, or `null` for no answer until the timeout) in order. `contact.is_follower` comes from the supplied contact. `account.is_open` comes from the saved working hours and the virtual clock, exactly like in a live run, so pass the real `now`; `account:{is_open:true|false}` in the inputs overrides them for the whole simulation, which shows either branch at any time of day. `links:{"<node id>.<button id>":true|false}` in the inputs says which links the person opens. A link the simulated conversation has sent and `links` does not name was not opened; a link it has not sent is missing. While the account does not count openings, a link that `links` does not name is missing too, like in a live run. A `booking` step offers what is free at the virtual time and books only within the simulation. Its choices are pressed by ID: `day:2026-12-31`, `time:<Unix time>`, `days:` (another day), `none`, `cancel:<number>`, `keep`, the ID of "More" as the message shows it, and `timeout` for silence. `bookings:{"<service>":<Unix time>}` in the inputs says what the person has booked already, numbered from 1. `dmtrigger flow simulate` works without a server and knows no services, so nothing is free there: it knows only the override of the hours and takes every link as counted. The event types include `ref_link`, `ad_click`, `starter` and `menu`; `event.ref` and `event.ad_id` fill `trigger.ref` and `trigger.ad_id`. It returns `{state,trace,messages}`. Trace items are `{node_id,type,at,state}`; messages contain `{node_id,at,delivery,text,buttons}` and, when the message has them, `image` (URL), `quick_replies` and `cards`. The `text` of a cards message is the list of card titles. It never starts live jobs, changes contacts, makes HTTP requests or sends messages. In simulation, `http_request` has no response and child starts and notifications appear in the action trace without side effects.

## Flow files

`GET /flows/{id}/export` returns a flow somebody else can open, `POST /flows/import` makes a new draft from it.

```json
{"format": "dmtrigger-flow", "version": 1, "title": "Guide", "channel": "instagram",
 "uses": {"tags": ["lead"], "fields": ["city"]}, "flow": {"schema": 1, "entry": "start", "triggers": [], "nodes": {}}}
```

`flow` is this document without `id` and `name`. `src/dmtrigger/flow_share.py` has a table with a rule for every field: a new
field stays out of the file, and `tests/test_flow_share.py` fails, until it has one.

| Taken out | What is left |
|---|---|
| `media_ids`, `ref`, `ad_ids` | `[]` |
| `payload` of a `postback` trigger, `flow_id`, `sequence`, `service`, `url` of `http_request` | `""` |
| `assignee` | `""`, an import stores `null` |
| `body` and `response_map` of `http_request`, `channel` of a message, variables that no step reads | nothing |
| `value` of a condition on `contact.ig_id`, `contact.username`, `trigger.media_id`, `trigger.ad_id`, `trigger.ref`, or a full address in `contact.email` | nothing |

Texts, links of buttons and pictures, words, event names and keys of tags and fields stay. An import cleans the document by
the same rules, so a file written by hand cannot bring the address of a request. It answers with the draft and with `needs`,
the list of what this account or its messenger does not have.

### Comparing variants

`GET /api/v1/flows/{flow_id}/variants/{node_id}?goal=…` shows the branches of one `randomizer` side by side.

- **What is recorded.** At the moment of the choice the `node_visited` event of the randomizer gets `variant` (the position in `variants`, from 0) and `version` (the version of the flow the run is pinned to). The run gets a random `run_group`, which every later event of it carries. From then on `split_tag` (the flow gave a tag, also to somebody who had it) and `split_finished` (the run ended without an error or a question that was never answered) are recorded for it too. Splits from before this was recorded cannot be told apart and are not counted.
- **Who counts.** One start of the flow counts once, in the branch it was sent to first, however often a loop leads through the randomizer. A goal counts when it comes after that first split in the same run. `from` and `to` select the time of the split; the goal may come later. The branches always add up to the runs that came to the node.
- **Versions.** Versions share one result while the randomizer with its weights, everything behind it and `variables` are the same; positions on the canvas and changes in front of the split do not matter. Any other change starts a new result, and the earlier one is shown apart.
- **Forgotten people.** After an erasure or after `retention_days` the events keep `run_group`, the branch, the version and the tag, but nothing that leads to the person. So the person stays in both numbers, and no branch changes. One exception: a run that has waited for a button longer than `retention_days` loses its group, and what it does later is not connected with its branch any more.
- **Is it chance?** `enough` needs at least 50 people in every branch and 10 reached goals in all of them. Then the branch with the highest share is compared with every other one by Newcombe's interval for the difference of two proportions (two Wilson intervals, 95 %). With more than two branches the 5 % of error is divided by the number of all pairs (Bonferroni), because the leader was picked by looking at the numbers. `difference` is `likely` only when the leader is above every other branch; two equal leaders are `unclear`. The interval is made for one look at the end: whoever looks every day and stops at the first `likely` is wrong more often than in 5 % of cases.
- Nothing is decided or switched automatically: the weights stay as they are until somebody publishes other ones.

## Legacy WordSpec

`compile_word(word, *, follow_gate=False)` builds a graph with comment/DM triggers, weighting across greetings, an optional delay after each button press, the comment fallback and the material. With `follow_gate=True`, the exported graph branches on `field.is_follower` supplied by the host/simulator; legacy live WordSpecs retain their existing real Meta follow-check, rechecks and catch-up path. Importing a compiled document does not change a registered legacy word. The built-in guide starter is editable; legacy parsing and registration remain strict by default.
