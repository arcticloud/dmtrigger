# AI answers

The flow step **AI answer** (`ai_answer`) answers a person's question from texts that you wrote. When the texts do not
hold the answer, it hands the conversation over to you. The step is off until you set up a model. No other part of the
program asks a model.

## Set up a model

Add a table to the end of `account.toml` and restart the program.

A model on your own machine or in your own network, through [Ollama](https://ollama.com):

```toml
[ai]
provider = "ollama"
url = "http://127.0.0.1:11434"
model = "qwen3:8b"
```

The program asks Ollama to answer without the thinking step (`think: false`), because a model that thinks first can take
longer than `timeout_s`. Ollama unloads a model after five idle minutes, and the next question then waits while it loads.
To keep the model in memory, start Ollama with `OLLAMA_KEEP_ALIVE=-1`.

We tried this step with a free model, question by question: [How Gemma 4 12B answered customers](ai-check-gemma.md).

A service with the usual chat interface (`POST <url>/chat/completions`):

```toml
[ai]
provider = "openai_compatible"
url = "https://api.example.com/v1"
model = "model-name"
```

| Setting | Meaning |
|---|---|
| `provider` | `"ollama"` or `"openai_compatible"`. |
| `url` | Ollama may use `http://` on this machine or at a private IP address, written as digits. A host name with `http://` is refused. The other provider needs `https://`, except on this machine. |
| `model` | The name of the model, as the provider writes it. |
| `daily_limit` | Calls to the model per day in UTC, 200 by default. Questions you try in the panel count as well. |
| `per_person_limit` | Questions of one person that reach the model within 24 hours, 20 by default. It keeps one person from using up the daily limit of everybody. |
| `timeout_s` | Seconds to wait for an answer, 1 to 60, 30 by default. |

A service that needs a key gets it from the file `ai_key` in the credentials directory, next to `access_token`. The key
is not stored in the database and does not appear in the log, in API answers or in error messages. With the systemd unit
from `deploy/`, pass the file on with `systemctl edit dmtrigger@NAME`:

```ini
[Service]
LoadCredential=ai_key:/etc/dmtrigger/secrets/%i/ai_key
```

Then write the texts in the panel under **Settings > AI answers** and try a few questions there.

## What happens with a question

1. The program takes the last message or comment that the person typed. A pressed button is not a question.
2. It looks for paragraphs of your texts that share words with the question. When there are none, the model is not asked
   and the step goes to **Not sure**. Word endings are cut off, so "delivery" finds "deliveries". Synonyms are not
   found: use the words your customers use.
3. The model gets the rules, at most 6,000 characters of your texts, your wishes about the tone and the question.
4. The program checks the answer. It is dropped, and the step goes to **Not sure**, when the model is not sure, when the
   answer is empty, longer than 600 characters or not in the agreed form, when it contains a link, an address or an
   @name that is not in the paragraphs used, when it names an account in a messenger ("Telegram: some_name") that is not
   there, when it names a price, a percentage or a phone number that is not there,
   or when it repeats the rules given to the model or four words in a row from your wishes about the tone. Words that your
   texts contain as well may be repeated. An address counts however its dot is written: `shop[.]com`, `shop dot com`.
5. The answer is sent like any other message of a flow. The 24-hour window, the stop word, pauses and `dry_run` work as
   always. In `dry_run` the model is still asked, and only the message to the person is not sent.

What counts as a price is a number next to a currency sign or word, and a phone number is a run of seven or more digits.
The way it is written does not matter: "5 000 ₽", "5000 руб" and "5 тыс. рублей" are the same. The currency has to be
written next to the number in your texts too, or an answer with this price is dropped. A total that the model has
counted by itself is dropped as well. Times, dates, plain numbers without a currency and amounts in words, such as
"fifty dollars" or "half price", are not checked.

The program makes one call to the model at a time. Other messages do not wait for it. When a person writes STOP, when
you answer by hand, or when the person is deleted during the call, the answer is dropped. An answer that already waits
in the queue is dropped too when you answer by hand before it is sent. Each message of a person gets an
answer from one flow only, even when several flows lead to an AI answer. When the program restarts
during the call, it asks once more.

The step has three ways out. **Answered** follows the answer. **Not sure** is used when there is no good answer.
**Failed** is used when the model does not work, the daily limit is reached, this person has asked `per_person_limit`
questions within 24 hours, or the messaging window is closed. When
**Not sure** or **Failed** leads nowhere, the conversation is marked as waiting for your reply and you get the alert
`ai_needs_person`, at most once an hour for each person. When the daily limit is reached you get `ai_daily_limit`, once a
day. There is no such alert when only one person has reached their own limit.

A model can still be wrong about what your texts say. Read the answers in the inbox during the first days, and keep prices
and dates in the texts up to date.

## Saying that a bot answers

Under **Settings > AI answers** you can switch on a line at the start of the first AI answer to each person: "A bot is
answering you." or, for an answer in Russian, «Вам отвечает бот.» You can also write your own text. The line is off until
you switch it on. The rules below say where it is required.

## Rules of the messengers

Checked in December 2026. Rules change, so read the pages before you rely on this summary. It is not legal advice.

| Messenger | What the rules say |
|---|---|
| WhatsApp | [Business Platform terms](https://www.facebook.com/legal/Meta-Terms-for-WhatsApp-Business-Platform), section 4.7: providers of AI may not use the platform when AI is the main thing they offer and not an addition to another business, with exceptions for some countries. In force since 15 January 2026. Data from the platform may not be used to train models for others. Meta [told TechCrunch](https://techcrunch.com/2025/10/18/whatssapp-changes-its-terms-to-bar-general-purpose-chatbots-from-its-platform) that a business which serves its own customers with AI is not affected. The [messaging policy](https://whatsappbusiness.com/policy/) allows automatic answers within 24 hours if there is a clear and direct way to reach a person. |
| Instagram, Messenger | [Platform policy](https://developers.facebook.com/documentation/business-messaging/messenger-platform/policy): where the law requires it, tell people that they talk to a machine, at the start, after a long break and when the conversation moves from a person to a bot. California and Germany are named. Meta recommends it everywhere. An automated answer has to come within 30 seconds. |
| Telegram | [Terms for bot developers](https://telegram.org/tos/bot-developers): no rule that a bot must say it is one, because Telegram marks bots itself. A bot needs a privacy policy. Data may not be collected to build AI products. For bots connected to a business account, section 5.4 forbids passing messages to other parties, outside services included, without the person's permission. |
| TikTok | No published rule was found. The developer pages could not be read in full. |
| VK | Not checked: the [rules](https://dev.vk.com/ru/rules) could not be opened. Read them before you use the step there. |
| MAX | [Requirements](https://dev.max.ru/docs/legal/requirements): nothing about AI. The developer has to give people everything the law requires, a policy on personal data and a contact for support. |

In the European Union people must be told that they are dealing with an AI, unless it is obvious. This is Article 50 of
the AI Act, [in force since 2 August 2026](https://www.goodwinlaw.com/en/insights/publications/2026/08/alerts-technology-dpc-eu-ai-act-transparency-obligations-now-in-force).

What this means for you:

- Switch on the line that a bot answers if the law where your customers live requires it.
- Give people a way to reach you: leave **Not sure** and **Failed** open, or lead them to a step that promises a reply, and
  answer in the inbox.
- Do not make AI answers the only thing your WhatsApp number does.
- Keep `timeout_s` at 30 or less for Instagram and Messenger. During a rush questions wait for each other, so choose a
  fast model.
- With an outside service, name it in your privacy policy. `PRIVACY.md` says what leaves the server.
