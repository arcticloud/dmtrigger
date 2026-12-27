# WhatsApp

The bot answers people who write to your WhatsApp business number. It uses Meta's official Cloud API. One instance serves
one phone number.

Checked against Meta's documentation on 22 December 2026. On the same day code words, buttons, pictures, cards and a booking were
tried live with Meta's test number. The list at the end names what is still open.

## What you need

- A phone number that receives SMS or calls and is not in use in the normal WhatsApp app. Meta also gives you a test
  number for the first steps.
- A business portfolio in Meta Business Suite.
- The address of your server with HTTPS, as in [the Instagram guide](../meta-setup.md#1-make-the-server-reachable).

Meta is splitting the "WhatsApp Business account" (WABA) into a "WhatsApp account" for the number and a "Messaging
account" for templates and billing. The old WABA id is now the id of the Messaging account. This page says WABA for both
names.

## 1. Create the app and collect the ids

1. Open <https://developers.facebook.com/apps>, click **Create App** and choose the use case **Connect with customers
   through WhatsApp**. Pick your business portfolio.
2. Open **API Setup** and connect a WABA. Write down two numbers from this page: the **Phone number ID** and the
   **WhatsApp Business account ID**. The phone number ID is a different value from the phone number itself.
3. Add your own number in WhatsApp Manager and confirm it with the code. Then
   [register it](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/registration)
   with one API call. Meta has no button for this step.
4. Copy the **App secret** from **App settings > Basic**.

## 2. Create a permanent token

The token on the API Setup page expires quickly. Create a system user for the bot:

1. Open [Business settings](https://business.facebook.com/settings/) > **Users > System users** and add a user.
2. Click **Assign assets**. Give it your app with **Manage app**, and full control of the WhatsApp account. An employee
   system user also needs the Messaging account.
3. Click **Generate token**, choose your app, set the expiration to never, and tick `whatsapp_business_messaging` and
   `whatsapp_business_management`. Meta's own guide also ticks `business_management`; the bot does not use it.

## 3. Write the settings

`account.toml`:

```toml
name = "shop-wa"
channel = "whatsapp"
account_id = "106540352242922"      # the phone number ID, not the phone number
public_url = "https://bot.example.com/wa"
listen_port = 8712

[whatsapp]
waba_id = "102290129340398"         # optional: the bot subscribes the app to this account when it starts
mark_read = false                   # true: people see blue ticks on the messages the bot has handled
```

Without `waba_id` you subscribe the app yourself, once, with `POST /<WABA_ID>/subscribed_apps`. Until the app is
subscribed, no messages arrive, even when the webhook is verified. Write the ids in quotes.

With `mark_read = true` WhatsApp also ticks all earlier messages of that chat. Keep it off if people from your team
answer by hand and use unread chats as their to-do list.

Three files go into `credentials/`:

| File | Content |
|---|---|
| `access_token` | the token of the system user |
| `app_secret` | the app secret; every webhook is checked with it |
| `verify_token` | any long random text that you make up |

`dmtrigger check-meta --account account.toml --secrets credentials` checks that the token can read the number. It sends no
message.

## 4. Connect the webhook

Start the service first, because Meta calls the address at the moment you save it. In the app open **Use cases >
Customize > Configuration** (in older apps **WhatsApp > Configuration**):

1. **Callback URL**: your public address with `/webhook` at the end, for example `https://bot.example.com/wa/webhook`.
2. **Verify token**: the text from the file `verify_token`.
3. Click **Verify and save** and subscribe to the field `messages`. The bot needs no other field.

Now write to the number from another phone.

### When somebody removes the app

Meta tells your server when a person removes the app from their Facebook account, and when they ask to have their data
deleted. Enter these addresses in the app, with your own `public_url`:

| Field of the app | Address |
|---|---|
| **Deauthorize callback URL**, in the settings of Facebook Login | `https://bot.example.com/wa/meta/deauthorize` |
| **Data deletion request URL**, in **App settings > Basic** | `https://bot.example.com/wa/meta/data-deletion` |

The first address stops all sending and raises the alert `meta_deauthorized`. Meta does not say whose token ended, so
this happens after every such request. To go on, create a new token, put it into `access_token` and restart. A restart
with the old token does not help.

The second address deletes the person whose id is in the request and answers with a code and a link to a status page.
Meta signs these requests with the id of a Facebook user, and the people who write to your number have other ids. For
most requests the status page therefore says that nothing is stored under this id, and it suggests writing to the number. When
somebody asks you there, delete the contact in the panel or with `DELETE /api/v1/contacts/{id}?erase=true`.

## Prices and the 24-hour window

When a person writes to you, a 24-hour window opens, and every new message from them starts it again. The bot can send
normal messages only inside this window. Meta calls them service messages. Each phone number has 1,000 free delivered
service messages a month. Since 1 October 2026 Meta charges for every further one, and the rate depends on the country
code of the person. Messages from people cost nothing. If a chat began with a click on a WhatsApp ad and you answer
within 24 hours, a free entry point window opens in which service messages are not charged. Add a payment method to the
account: without one Meta stops delivering after the free 1,000. Current rates are on
[Meta's pricing page](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing).

Message templates, the only way to write after the window has closed, are not part of this channel yet. A delayed message
or a broadcast to a person whose window is closed expires and is not sent.

## How messages look

WhatsApp has fewer kinds of messages than Instagram. The bot always sends one message and picks the closest kind:

| In the flow | In WhatsApp |
|---|---|
| up to 3 buttons that continue the flow | reply buttons |
| one link button | a link button |
| links together with other buttons, or several links | the links are written in the text as `title: address` |
| up to 3 quick replies | reply buttons |
| 4 to 10 quick replies | a list that opens with "Choose" (in Russian texts "Выбрать") |
| one card | its image, text and buttons |
| several cards | one numbered text without images; equal buttons get the number of the card |

A text with buttons has at most 1,024 characters including the links. If it is longer, a message with reply buttons
fails, and a message with links only is sent as plain text. Button titles over 20 characters are cut.

A photo, video or document with a caption counts as a text message. Without a caption, and for a voice message, nothing
is answered automatically: the conversation shows what came and waits for you. Stickers, reactions and group chats get no
answer. A press on a quick reply of a template that you sent from somewhere else counts as writing its label, so
code words and "stop" work there.

A person who comes from a click-to-WhatsApp ad starts the trigger `ad_click` with the id of the ad. Links such as
`wa.me/<number>?text=word` carry no reference of their own: put a code word into `text`.

WhatsApp does not tell whether somebody follows you, so leave `follow_gate` off.

## How people are recognised

Since April 2026 every webhook contains a
[business-scoped user id](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids)
(BSUID), for example `US.13491208655302741918`. The phone number can be missing when a person has a WhatsApp username and
has not been in contact with your number during the last 30 days. The bot therefore recognises people by the BSUID, and a
person stays one contact with and without the number. Answers go to the phone number in `to`, or to the BSUID in
`recipient` when the last message came without a number.

When somebody changes their phone number, Meta gives them a new BSUID. The bot then sees a new contact.

Meta's message ids contain the phone number in encoded form. The bot stores a hash of them, so deleting a person also
removes the number from there.

## When something does not arrive

| Code | Meaning | What the bot does |
|---|---|---|
| 130429, 80007, 80008, 131048, 4 | too many messages or requests | pauses and tries again |
| 131056 | more than one message in 6 seconds to the same person | waits 6 seconds |
| 131057 | Meta is moving the number to a higher speed | tries again |
| 190, 102, 0 | the token is dead | stops sending and alerts you |
| 131047 | the 24-hour window is closed | gives up on this message |
| 131026 | the person cannot receive it | gives up on this message |
| 131030 | Meta's test number writes only to the recipients entered in the app | tries a Brazilian number with and without its ninth digit, otherwise gives up on this message |
| 131042 | problem with the payment method | gives up on this message |
| 1, 2, 131000, 131016, HTTP 5xx | unclear whether it was sent | does not repeat it, to avoid duplicates |

Meta sometimes accepts a message and reports the failure later. That code is written to the service log as
`WhatsApp did not deliver a message`, while the panel still shows the message as sent. All codes are in
[Meta's list](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes).

## Not confirmed yet

- The HTTP status that comes with each error code. Meta documents the codes only.
- Whether Meta sends the usage headers with WhatsApp answers. If they come and show a limit close by, the bot pauses.
- Whether a new app has to be published before it receives messages from the public. If only your testers get answers,
  open **Publish** in the app.
- Whether the token screen offers an expiration of never for your business. If it does not, note the date and replace the
  token in time.
- How Meta counts emoji in the length limits. The bot counts most emoji as two characters or more.
- Whether the error 131057 always means that the message was not sent.
