# Events for your own services

DM Trigger can tell another service when something happens: n8n, Make, a script behind a spreadsheet, your own server.
You add an HTTPS address, choose the events, and every event arrives there as a signed `POST` request with a JSON body.

Add an address in the panel under **Settings, Events for other services**, or through the API
(`/api/v1/event-hooks`, see [openapi.yaml](openapi.yaml)). You can have up to 10 addresses. An address must be public, use
`https://` and port 443. An IP address or a name that clearly belongs to a private network is refused when you save it. A
public name that leads into a private network is refused when an event is sent: the name can change at any time, so it is
checked before every request, and the panel shows the reason.

- **n8n**: add a *Webhook* node, set the method to `POST` and copy its **production** URL. The test URL works only while
  the editor is listening.
- **Make**: add *Webhooks, Custom webhook* and copy the address. Press "Send a test" here while Make is waiting for the
  data structure.
- **Google Sheets**: use n8n or Make, or publish an Apps Script as a web app that is open to anyone. Apps Script shows no
  request headers, so it cannot check the signature. Such a script answers with a redirect after it has run, and DM
  Trigger counts this answer as delivered. It follows no redirects.

## Events

| Type | When | `data` |
|---|---|---|
| `contact.created` | A person appears for the first time, also through an import or the API. | empty |
| `answer.received` | A person answers a question in a flow, and the answer fits. | `run_id`, `format`, `saved_to`, and `text` if you chose it |
| `flow.completed` | A person reaches the end of a flow. Flows that fail or are cancelled do not count. | `run_id` |
| `link.clicked` | A person opens a tracked link. | `button_id` |
| `payment.paid` | A payment service confirms the payment of a product, see [payments.md](payments.md). One more payment through the same link does not count. | `product` (its id), `provider`, `amount` (a text like `19.90`), `currency`. The last two can be `null` |
| `test` | You pressed "Send a test". The person in it is invented. | the same as for an answer |

An address gets only what happens after you add it. Events that happen while it is switched off are not sent later.
After a long outage, events older than your retention period can be lost: their data is removed before they are sent.
In rehearsal mode (`dry_run`) only tests are sent. What happens during a rehearsal is not sent later either, and real events
that were waiting before it are sent when it is over. Code words that were added as word files, without a flow, create
`contact.created` but not `flow.completed`.

## The request

```http
POST /your/path HTTP/1.1
Content-Type: application/json
X-DMTrigger-Event-Id: evt_5f1c09ab_1842
X-DMTrigger-Signature: t=1800000000,v1=9d5c...
```

```json
{
  "id": "evt_5f1c09ab_1842",
  "type": "answer.received",
  "created_at": "2027-01-15T08:00:00Z",
  "account": {"id": "17841400000000000", "username": "your.shop", "channel": "instagram"},
  "contact": {"id": "1234567890", "username": "anna", "email": "anna@example.com"},
  "flow": {"id": "consultation", "node_id": "ask_email"},
  "data": {"run_id": 318, "format": "email", "saved_to": "contact.email", "text": "anna@example.com"}
}
```

- `flow` is `null` when the event does not belong to a flow. `username` is `null` when it is not known.
- `created_at` is the time of the event in UTC, not the time of the request.
- New keys can appear later. Ignore what you do not know.

## Personal data

Without your choice an event has only the contact id and the username. For each address you can add:

- `email`: `contact.email`.
- `phone`: `contact.phone`. It comes from the property `phone`, from the property that a running flow fills with a
  question about a phone number, or in WhatsApp from the number of the chat.
- `answer`: `data.text`, the text of an answer as the person typed it. If the question asks for an email or a phone number,
  the text is sent only when you have chosen `email` or `phone` as well.

What counts is what a value really contains, not where it is stored. A text with an email address anywhere in it needs
`email`, and a text with a phone number needs `phone`. Seven or more digits count as a phone number, except in a date.
Without the choice the answer comes without `text`, and a username, an email or a phone property becomes `null`.

A chosen value that is not known is `null`. This is also true for an answer that your retention period has already removed.
In WhatsApp the contact id can be the phone number itself. Without `phone` such an id is sent as `null`.

These values are read when the connection to your service is already open, right before the request is written. When you
delete a person, untick a field, switch the address off or create a new secret, this applies to every request that has not
been written by then. Between the last check and the first byte there are a few milliseconds, and what has left cannot be
called back. When you delete a person, their waiting events are deleted too. Your service has its own copy of what it has
already received, so delete the person there as well.

## Delivery

- **Answer with any 2xx status within 8 seconds.** The content of the answer is ignored. If your work takes longer, answer
  first and work afterwards.
- **An event can arrive more than once**, for example when your answer was lost on the way. This is different from messages
  to people, which are never repeated. The `id` is the same in every attempt, so remember it and skip what you have seen.
- **The order is not guaranteed.** Use `created_at` when the order matters.
- After a failure the event is sent again after 30 seconds, 2 minutes, 10 minutes, 1 hour and 6 hours. Then it counts as
  not delivered. Every delay counts from the end of an attempt. After a failed attempt the whole address rests for 30
  seconds.
- Requests are sent one at a time. An address that needs more than 2 seconds to answer, or that fails, goes behind the
  others. After a slow answer it rests for as long as the answer took.
- After 20 undelivered events in a row the address is switched off, and its waiting events are deleted. The status `410`
  switches it off at once. The panel shows the reason, and you can switch it on again.
- At most 5000 events wait for one address. When there are more, the oldest are removed, and the panel shows how many. A
  removed event that has already failed at least once counts as undelivered.
- When the program stops, it does not wait for a request on its way. That event is sent again after the next start.
- One account needs exactly one running service. Two services with the same database would send events twice.
- If you restore the database from a backup, new events can get ids that your service has already seen. Forget the stored
  ids after a restore, or compare `created_at` as well.
- Events never delay the answers to people.

## Check the signature

The secret is shown once, when you add the address or create a new secret. The header is
`t=<unix time>,v1=<signature>`, where the signature is HMAC-SHA256 in hex of `<t>.<body>` with this secret. Use the raw
body, before any JSON parsing. The time is the time of the attempt; refuse old requests, so that nobody can repeat one.

A new secret is valid at once, also for events that are already waiting.

Python:

```python
import hashlib
import hmac
import time


def is_genuine(secret: str, body: bytes, header: str, now: float | None = None) -> bool:
    parts = dict(part.split("=", 1) for part in header.split(",") if "=" in part)
    sent_at, signature = parts.get("t", ""), parts.get("v1", "")
    if not sent_at.isdigit() or abs((time.time() if now is None else now) - int(sent_at)) > 300:
        return False
    expected = hmac.new(secret.encode(), sent_at.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())
```

JavaScript (Node.js):

```javascript
const crypto = require('node:crypto')

function isGenuine(secret, body, header, now = Date.now() / 1000) {   // body: a Buffer with the raw request body
  const parts = Object.fromEntries(header.split(',').map((part) => part.split('=', 2)))
  if (!/^\d+$/.test(parts.t ?? '') || Math.abs(now - Number(parts.t)) > 300) return false
  const expected = crypto.createHmac('sha256', secret).update(`${parts.t}.`).update(body).digest()
  const signature = Buffer.from(parts.v1 ?? '', 'hex')
  return signature.length === expected.length && crypto.timingSafeEqual(signature, expected)
}
```

To test your own code: the secret `test-secret`, the time `1800000000` and the body `{"id":"evt_1","type":"test"}` give

```
t=1800000000,v1=e828d80505a6e6e34ebf7ecb5e7a8ce2f3baf54d45e88787bce9ebe5a06c6b2e
```

## API

`GET /api/v1/event-hooks` needs the scope `read` and shows only the id and the host, because the rest of an address often
contains a key. The whole address is only in `GET /api/v1/event-hooks/{id}`, which needs the scope `write`. The secret is
only in the answers to `POST /api/v1/event-hooks` and `POST /api/v1/event-hooks/{id}/rotate-secret`.

Adding, changing and deleting an address and creating a new secret need the scope `admin`, which is the role of the owner in
the panel. An address keeps receiving personal data after the key that added it was closed, so a key that only edits flows
cannot add one. Sending a test needs the scope `write`, because a test contains an invented person.

When somebody adds an address, or changes where an address leads or which personal data it gets, you get the alert
`event_hook_changed`. If it was not you, delete the address and close the owner key that was used.
