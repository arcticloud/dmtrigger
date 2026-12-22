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
| `delay` | Exactly one of integer `seconds` (0–604800) or `until` (RFC 3339 UTC); required `next`. With `seconds_max` the pause has a random length between `seconds` and `seconds_max`. A past `until` is due immediately. |
| `action` | Ordered `actions` (1–20) and required `next`. |
| `goto` | Required `target` in the same graph. Use `start_flow` to call another graph. |
| `question` | Required `text`, `save_to`, `format` and `next`; optional `retry_text`, `max_retries` (0–5, default 2), `timeout_s` (60–86400, default 82800) and `else`. See Questions. |

The validator rejects dangling references and cycles consisting only of immediate edges; an edge crossed via `delay`, a user's press or a `question` can form a loop. The runtime still counts every node visit against the lifetime cap of 100 steps. At most 30 automatic runs per contact start within an hour; explicit API starts and external events are not counted. A run fails with `too_many_unanswered_messages` when it would send a 21st DM in a row to a person who has not written or tapped a button since. An ordered predicate has `field`, `op` and, for binary operators, `value`. Operators: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `contains`, `in`, `not_in`, `exists`, `is_true`, `is_false`. Comparisons do not coerce types; booleans are distinct from numbers. Missing paths evaluate false in every predicate. A present `null` satisfies `exists` and can be tested with `eq`. `contains` applies to strings or arrays, `in`/`not_in` to an array operand. Bad operand types evaluate false.

### Drafts

A draft is stored while it is still being written. Saving refuses only a broken structure: JSON shape, `schema`, identifiers, unknown and missing fields, types, enumerations, the number of nodes, triggers, blocks, buttons and actions, and a reference to a node that does not exist. Everything a person simply has not finished yet is stored and comes back in `issues:[{path,message,blocking}]`: empty texts, titles, URLs and keys, a text over a Meta limit, an empty list of actions, a reference that is empty, `null` or absent, a loop without a pause, a first answer that Meta would not accept.

Publishing and simulating always run the full validation described here and answer 422 with the same list, so nothing unfinished reaches the engine. An action that names a sequence or a flow which does not exist or was deleted is an issue too: it can be saved and simulated, but not published. A flow that exists but is not published yet is fine. A flow without triggers is reported with `blocking:false`: it can be published, and then only another flow or the API starts it.

### Message blocks

`blocks` starts with one `{type:"text",text,variants?}` block or consists of exactly one `cards` block. `variants` holds 1–40 other wordings: every run sends a random one of `text` and `variants`, always the same for the same run and step. Wordings that mention something unknown about the person are left out while at least one complete wording remains. Every wording follows the same limits. The text can be followed, in any order, by at most one `image` and at most one of `buttons` or `quick_replies`. A `{type:"buttons",buttons}` block has 1–3 buttons. Titles are 1–20 characters. A URL button is `{id,type:"url",title,url}` and requires an absolute HTTPS URL without credentials. A postback button is `{id,type:"postback",title,next}`. Message text after rendering is limited to 1000 UTF-8 bytes for a plain DM, 640 characters with buttons and 2200 characters for a public reply. Public replies accept text only. An automatic first response to a comment uses a private reply, requires exactly one postback button, and cannot contain a link. Subsequent graph DMs require a normal messaging window opened by a real DM or postback. An explicit public reply may be queued immediately after the private reply attempt via a message node that has both postback buttons and `next` pointing directly to a public reply. That reply's `next` must be absent or point to `end`; it runs separately while the original run waits for its postback. In the inbox, the delivery status distinguishes queued, delivered, expired and unconfirmed messages.

| Block | Shape | Rules |
|---|---|---|
| `image` | `{type:"image",url}` | Absolute HTTPS URL, no template. Meta accepts png and jpeg up to 8 MB. |
| `quick_replies` | `{type:"quick_replies",replies:[{id,title,next}]}` | 1–13 replies, titles of 1–20 characters. The text keeps the 1000-byte limit of a plain DM. |
| `cards` | `{type:"cards",cards:[{title,subtitle?,image_url?,buttons?}]}` | 1–10 cards. Title and subtitle take templates and hold 1–80 characters, before and after rendering. At most 3 buttons per card, same shapes as above, with IDs unique within the node. A card needs a subtitle, an image or a button besides its title, because Meta refuses it otherwise. |

These three blocks exist only in a DM, never in a public reply. Quick replies and postback buttons of cards behave like ordinary postback buttons: one edge per entry, and one press consumes all of its siblings. A quick reply press reaches the webhook as a message; it is processed as a press only, so its title never matches a DM keyword or answers a question.

An image is a separate Graph call with its own `send_dm` job (`run:<id>:image:<step>`) and its own line in the inbox. The text is queued by the final outcome of the image, so it cannot overtake it, and it is sent even when the image failed, expired or stayed unconfirmed. A delivered image adds no `message_delivered` event of its own; a lost one is counted as an error.

**`first_reply`.** The first answer to a comment is a private reply: text with one postback button. When the document has a `comment_keyword` or `live_comment` trigger, the validator walks everything reachable before any press and rejects an `image`, `quick_replies` or `cards` message and a `question` there. Public replies and messages with `when:{source:"dm"}` are not that first answer, so the walk continues behind them. The error message starts with `first_reply:`.

### Questions

`{type:"question",text,save_to,format,retry_text?,max_retries?,timeout_s?,next,else?}` sends `text` as a plain DM and waits. The next typed DM that the contact wrote after the question was sent is the answer. It is recorded in the inbox, its `messages.payload` gets `{"run_id":<id>}`, and it starts no other flow and no legacy word. Story replies and button presses are not answers.

- `save_to` is `contact.email`, `contact.first_name` or `field.<key>`. The value also passes the validator of the contact or of the custom field; a refusal counts as an answer that does not fit. A field that no longer exists fails the run with `not_found`. A changed field raises `field_changed`.
- `format`: `text` (trimmed), `email`, `phone` (7–15 digits with an optional `+`, stored without separators), `number` (a comma is a decimal separator unless it groups thousands; stored as a number in a number field and as typed elsewhere).
- An answer that does not fit sends `retry_text` (default `text`), at most `max_retries` times. Further messages that arrive before the retry has left do not use up another one. After the last retry the run goes to `else`.
- `timeout_s` counts from the last delivered question or retry and leads to `else` as well. Without `else` the run ends as `done`.
- STOP cancels the run. During a human takeover DMs are not answers and the timeout is held; an overdue timeout fires after the takeover.
- One open question per contact: when a newer run asks, the older run ends as `cancelled` with the error `question_superseded`.

### Templates

Templates are interpolated in message text and in the string values of action request bodies and notification text. Supported paths are `contact.username`, `contact.first_name`, `contact.email`, `contact.ig_id`, `contact.tags` (array of tag keys, use `contains`), `contact.optin`, `field.<key>`, `flow.<key>`, `message.text`, `trigger.media_id`, `trigger.ref`, `trigger.ad_id` and `now`. `trigger.ref` and `trigger.ad_id` exist only when the event that started the run came through a link or an ad. A missing or null value renders as an empty string, strings are copied verbatim, and other JSON values use their JSON representation. Conditions have one more path, `contact.is_follower` (boolean). It is not available in templates. A condition that uses it queues a `read_follower` job, waits for a live Graph read and continues with an answer at most 60 s old. When the read fails, or Meta does not tell (the person has not messaged or pressed anything yet), the path is missing and every predicate on it is false. No evaluation, attribute traversal, dynamic URL interpolation or interpolation of button target IDs. Use the same paths in conditions. Contact and field values are read when each live step executes; `now` is the current UTC instant in RFC 3339 form.

### Triggers

Each trigger is `{id,type,match?}`. `comment_keyword`, `dm_keyword`, `story_reply`, `story_mention`, `welcome`, `default_reply` and `live_comment` accept a text match object. Positive groups `whole_word`, `contains`, `equals`, `starts_with` are arrays of strings. At least one supplied positive value must match; with none supplied any message qualifies. `exclude` is an exclusion array of whole words; `not_contains` rejects configured substrings. Matching uses Unicode NFC, case folding and ё/е equivalence, with word boundaries for `whole_word`. Only `comment_keyword` and `live_comment` accept `media_ids:[string]` and `first_comment_per_user_per_post:bool`. `cooldown_s` (0–604800) can apply to any trigger. `postback` accepts an exact `payload` and never matches internal run or legacy button namespaces. `external_event` requires `match.name`; `tag_added` requires `match.tag`; `field_changed` requires `match.field`. Default reply runs only if no primary flow or legacy keyword claims the DM. Welcome matches the first user DM, unless a link, an ad, a starter or the menu has already started a flow for this person. API-posted external events cannot impersonate trusted Instagram events, open a messaging window or bypass consent.

`live_comment` listens to the webhook field `live_comments`, which needs its own subscription. For the rest of the graph it is a comment (`when:{source:"comment"}` applies), with two differences set by Meta: the private reply must leave within 10 minutes of the comment, because it is possible only during the broadcast, and public replies are skipped, because a live video has none. Legacy words ignore live comments.

#### Links and ads

```json
{"id":"site","type":"ref_link","match":{"ref":["summer","bio"],"cooldown_s":600}}
{"id":"ad","type":"ad_click","match":{"ad_ids":["23850000000000"],"ref":["promo"]}}
```

`ref_link` starts a flow for `https://ig.me/m/<username>?ref=<ref>`, `ad_click` for a Click-to-Direct ad. Every filled list must contain the value of the event; without lists the trigger matches any link or any ad. A ref is compared exactly, including upper and lower case. It has 1–2083 characters (letters, digits, `-`, `_`, `=`), an ad id is a string of digits, and a list has at most 100 entries. A ref in another form is ignored. Anybody can write any ref into a link, so do not treat it as proof of anything.

A click on an ad does not open the 24-hour window by itself. An ad that opens an existing chat without a message starts its flow only while the window is open.

#### Starters and the menu

They belong to the account and not to a flow: `PUT /messaging-profile` names the flow of each item. No trigger is needed in that flow, only a published version. A tap on an item that no longer exists, or whose flow is stopped or deleted, counts as typing the item's text. Like `start_flow`, an item does not prevent its flow from being deleted; `GET /messaging-profile` then shows `flow_status:"missing"`.

#### Which flow starts

One event starts at most one run. The first of these that can start takes the event:

1. A STOP word: the person is opted out and nothing starts.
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
| `http_request` | `url`, `method` (`GET` or `POST`), optional JSON `body` for POST, optional `response_map` mapping custom field keys to arrays of JSON object keys. No credentials or URL templates. |
| `notify_admin` | `text`. |
| `pause_automation` | Optional positive `seconds`; omission pauses until manual resume. |
| `resume_automation` | None. |
| `assign_thread` | `assignee` (string or null). |
| `set_thread_status` | `status`: `open`, `closed` or `snoozed`. |

The simulator uses a supplied contact, fields and event. It uses `seed` and `now` from the request (both default to zero), advances a virtual clock for delays and consumes the supplied `presses` (button and quick reply IDs) and `answers` (strings, or `null` for no answer until the timeout) in order. `contact.is_follower` comes from the supplied contact. The event types include `ref_link`, `ad_click`, `starter` and `menu`; `event.ref` and `event.ad_id` fill `trigger.ref` and `trigger.ad_id`. It returns `{state,trace,messages}`. Trace items are `{node_id,type,at,state}`; messages contain `{node_id,at,delivery,text,buttons}` and, when the message has them, `image` (URL), `quick_replies` and `cards`. The `text` of a cards message is the list of card titles. It never starts live jobs, changes contacts, makes HTTP requests or sends messages. In simulation, `http_request` has no response and child starts and notifications appear in the action trace without side effects.

## Legacy WordSpec

`compile_word(word, *, follow_gate=False)` builds a graph with comment/DM triggers, weighting across greetings, an optional delay after each button press, the comment fallback and the material. With `follow_gate=True`, the exported graph branches on `field.is_follower` supplied by the host/simulator; legacy live WordSpecs retain their existing real Meta follow-check, rechecks and catch-up path. Importing a compiled document does not change a registered legacy word. The built-in guide starter is editable; legacy parsing and registration remain strict by default.
