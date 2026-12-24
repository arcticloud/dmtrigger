# Privacy

This document describes what the DM Trigger software stores, where, for how long, and how to delete it. DM Trigger is software that
you run on your own server. Whoever runs it is responsible for the data. The authors of DM Trigger receive nothing: there is
no telemetry, no update check and no account with us.

If you run DM Trigger for the public, you can use this text as the basis for your privacy policy. Add your name, your contact
address, your server provider, your legal basis and everything else your law requires.

## What is stored

Everything is in one SQLite database per Instagram account, `dmtrigger.db` in the state directory, plus one file with the
connection.

| Data | Why | How long |
|---|---|---|
| Instagram-scoped user id, username, time of the last action | To address a person and to respect the 24-hour window | Until deleted |
| Messages in both directions, internal notes | Inbox | 365 days (`retention_days`). While a conversation is active, its last message and its notes stay. |
| Comment ids, post ids and times, linked to the person who commented | To answer each comment once | Until deleted |
| Comments that match your stop words: text, post, person and what was decided. Only after you switch on hiding spam | To show you what was found and to hide each comment once | The text and the person: 365 days (`retention_days`) |
| Tags, custom fields, opt-in or opt-out, sequence subscriptions | Set by your flows, by you or through the API | Until deleted |
| Progress in flows, planned and finished messages, send results | To deliver each message once and to explain failures | Texts and answers in finished work: 365 days after its last change (`retention_days`). A flow that has waited 30 days for a button counts as finished, and its buttons stop working. The bare status, with the person's id: until deleted. |
| The `ref` of the link and the id of the ad through which a person opened the chat | To choose the flow and to use them in its texts and conditions | With the flow's progress and its start event: 365 days (`retention_days`) |
| Bookings: service, time, state, your note and the person | To keep the time free for one person and to remind them | The person and the note: 365 days after the visit (`retention_days`), or until the person is deleted. The time and the state stay. |
| Events such as "message sent" or "button pressed" | Statistics | Linked to the person: 365 days (`retention_days`). After that only the kind of event, its time and the flow stay, without the person. An opened link also keeps a random number that stands for one start of the flow, and the time of that start, so that three links opened by one person are not counted as three people. A start of a flow that was sent one of several random ways keeps such a number too, with the way it was sent and the steps, buttons and tags after it, so that the ways can still be compared. |
| Links on the buttons of flows with `track_links = true`: the address, the person who got it, how often and when it was first opened | To count opened links | Linked to the person: 365 days (`retention_days`), then without the person until the link is 365 days old. While it is linked to the person, it is deleted together with them. A deleted link stops working. |
| Payments through links from flows ([docs/payments.md](docs/payments.md)): the product, a random order number, the sum, the number of the payment at the service and the times. No card data, name or address | To give access to what was paid, and for your books | Unpaid links: 365 days. Payments linked to the person: 365 days (`retention_days`) or until the person is deleted. After 365 days the product, the sum, the time, the order number and a hash of the payment number stay, without the person |
| Complete webhooks from Meta, with the text of comments and messages | To lose nothing when the service restarts | 7 days after receipt. A webhook that has not been processed yet is kept until it has been. The text of a webhook with nothing for this account is removed as soon as it has been processed. |
| Ids of messages and button presses that were already handled | To ignore repeated deliveries | 9 days |
| The texts you write for AI answers, and the number of calls to the model today | To answer questions | Until you delete them. They contain no data about people unless you write it there. |
| Access token, id, username and permissions of the connected account | To work with Instagram | Until you disconnect |
| API tokens of the panel | Sign-in. Only a SHA-256 hash is stored, never the token | Until deleted from the database. A revoked token cannot be used. |
| Deletion requests from Meta: code, status, times | Status page. The id of the person is removed when the request is finished | Until deleted from the database |

The setting `retention_days` in `account.toml` changes the 365 days. 0 keeps this data until you delete it. DM Trigger checks
every six hours and at every start. The totals in the statistics do not change. A person whose messages have expired
counts as new for a flow that starts with the first message.

Contacts with their tags, fields and opt-outs do not expire by themselves. Delete contacts that you no longer need.

DM Trigger does not read a person's email address, phone number, follower list or other posts. A flow can ask a person for
such data and store the answer in a custom field. That is the decision of whoever writes the flow.

## Where the data goes

- **Meta.** Messages, public answers and profile lookups go to `graph.facebook.com` or `graph.instagram.com`, and the
  login to `instagram.com`. Meta processes this data under its own terms.
- **Services in your flows.** A flow with an `http_request` action sends what its author has entered to a server that
  is listed in `http_hosts`. The list is empty by default.
- **Your alert address.** If you set `alert_webhook`, DM Trigger sends the code and time of an alert to it. If a flow notifies
  the operator, the text of this notification is included, and this text can contain data about a person.
- **Your own services.** If you add an address for events, the program sends it the events that you choose for this
  address: a new contact (`contact.created`), an answer to a question (`answer.received`), a finished flow
  (`flow.completed`), an opened link (`link.clicked`) and a payment (`payment.paid`). Every event has its own id and time,
  the id and username of your account, the channel, the contact id and username of the person and, if the event belongs to
  a flow, the id of the flow and of its step. An answer also carries the number of the run, the format of the answer and
  the place where it is saved. A finished flow carries the number of the run, and an opened link the id of the button. A
  payment carries the product, the payment service, the sum and the currency. The email, the phone number and the text of
  answers are included only if you choose them for this address. In WhatsApp the contact id can be the phone number itself,
  and then it is sent only if you choose the phone number. The address receives events until you switch it off or delete it.
  See [docs/event-hooks.md](docs/event-hooks.md).
- **Your AI model.** Only if you set up a model in `account.toml` and a flow with the step "AI answer" runs. When a person
  reaches this step, DM Trigger sends the text of their last message or comment to the address in `[ai]`, together with
  matching paragraphs of your texts and your wishes about the tone. If no paragraph matches, nothing is sent. The name,
  the username, the id and earlier messages are not sent, but a person can write such data into the question. A question
  that you try in the panel goes the same way. With Ollama on your own machine nothing leaves it. An outside service
  processes the question under its own terms, so name it in your privacy policy.
- **Calendar apps.** If you create the calendar address of your bookings, whoever has it can read the times and the titles
  of the services. It contains no names and no notes.
- **Nobody else.** DM Trigger sends no data to other parties.

## How the data is protected

- The access token is in `connection.json` in the state directory. Only the user of the service can read this file (mode
  0600). The token does not appear in the log, in API answers or in error messages.
- The panel requires a token with the right scope for every request to its data.
- Webhooks and Meta's callbacks are accepted only with a valid signature.
- The log contains internal numbers, post ids, keywords' numbers and error codes. It does not contain message texts or
  usernames.
- **The database is not encrypted.** Protect the server and its backups, and use disk encryption if you need it.
- A web server in front of DM Trigger has its own log. It can contain IP addresses and the address of the login callback with
  a code that works only once.

## How to delete data

**One person, by the operator.** `DELETE /api/v1/contacts/{id}?erase=true` removes the person with messages, notes,
fields, tags, events, progress in flows, planned messages and the stored webhooks that contain the person's id. It cannot
be undone.

**One person, on their own request.** They can write to the Instagram account, and the operator deletes the contact as
above. Contact details belong in the operator's own policy.

**Through Meta.** Meta sends a deletion request when somebody removes the app and asks for deletion. DM Trigger checks the
signature, answers with a confirmation code and an address for the status, and deletes in the background:

- If the request comes from the owner of the connected account, DM Trigger disconnects the account and deletes all contacts
  and all stored webhooks. Flows, keywords and settings contain no data from Meta and stay.
- If the owner has connected the account again before the request is carried out, only data from before the new login is
  deleted. People who have been active since then stay as contacts, and DM Trigger removes their older messages, notes and
  events.
- If it comes from a person who wrote to the account, DM Trigger deletes this person.
- If DM Trigger knows nothing under this id, the status page says so. Meta uses different ids for a person in different
  places, so this can happen although the person has written to the account. The page then suggests writing to the
  account.

**The connection.** **Disconnect** in the panel deletes the access token at once. Contacts and history stay, so that you
can connect the same account again. A token that
the operator placed in the credentials directory by hand stays in that file but is not used any more. After
disconnecting this way, the program keeps the ids and the username of the former account, so that it recognises the account when it comes
back and a deletion request that arrives later.

**The connection and all data.** **Disconnect and delete all data** in the panel, or
`DELETE /api/v1/connection?erase=true`, deletes the access token and then all contacts, conversations and statistics of
the account, together with the stored webhooks. It cannot be undone. Your flows, keywords, tags, fields, segments,
sequences, the texts of broadcasts and your settings stay. For people who had written STOP, a hash of their id stays, so
that the bot does not write to them if you connect the account again.

**Another account.** Instagram gives every person a different id for every business account, so the data of two accounts
never stays in one database. If you connect a different account, DM Trigger first asks you to confirm, and then it erases all
contacts, conversations and statistics of the previous account. Your flows, keywords, tags, fields, segments, sequences
and the texts of broadcasts stay. For people who had written STOP, a hash of their id stays as well.

**Everything.** Stop the service and delete its state directory. With Docker, `docker compose down -v` does this. Delete
`credentials/` as well, and remove the app in Instagram's settings.

Deleted records are removed from the database, but SQLite can leave traces in unused parts of the file until they are
overwritten. Running `VACUUM` while the service is stopped removes them. Backups that you made earlier still contain the
data.
