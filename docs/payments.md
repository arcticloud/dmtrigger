# Payments

You have a payment page at a payment service. A flow sends every person their own link to it. When the service reports
that this link was paid, the person gets a tag, and a flow with the trigger **Tag added** can continue from there.

The program never sees or stores card data, and it never creates a payment. It only adds an order number to your link
and reads the notification of the service. When you give the money back or a subscription ends, remove the tag from the
contact yourself: the program never takes a tag away because of a payment. Stripe also reports refunds and disputes, see
[below](#refunds-and-disputes-at-stripe).

| Service | Where our order number goes | What proves that a notification is real |
|---|---|---|
| `stripe` (Payment Links) | `client_reference_id` | `Stripe-Signature`, with a time |
| `prodamus` | `order_id` | `Sign`, without a time |
| `generic` (n8n, Make, your own script) | `order` | `X-Signature` and `X-Timestamp` |

YooKassa does not sign its notifications, so it is not supported directly. You can connect it through n8n or Make with
`generic`, if the scenario there checks the payment through the API of YooKassa first.

## 1. Give the program the secret

The secret is a file in the credentials directory, next to `access_token`. It is never written to the database, to the
log or to an answer of the API. Without the file the address for this service answers 404.

| File | Content |
|---|---|
| `payment_stripe` | The signing secret of the endpoint, it starts with `whsec_` |
| `payment_prodamus` | The secret key from the settings of your payment page |
| `payment_generic` | Any long random text, for example the output of `openssl rand -hex 32` |

With the systemd unit from `deploy/` the file also has to be passed to the service. Do it only for the services that you
use, with `systemctl edit dmtrigger@NAME`:

```ini
[Service]
LoadCredential=payment_stripe:/etc/dmtrigger/secrets/%i/payment_stripe
```

Then restart the program. `public_url` has to be set in `account.toml`, and the web server has to pass the path `/pay/`
to port 8701, like the address of the messenger. The web server also has to limit slow requests (the time for the headers
and the number of connections from one address), because port 8701 holds at most 64 connections for everything together.

## 2. Tell the service where to send notifications

The address is `<public_url>/pay/<service>`. **Settings > Payments** in the panel shows it with a button to copy.

### Stripe

1. Create an endpoint in **Developers > Webhooks** with the address `<public_url>/pay/stripe`.
2. Choose the events `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `charge.refunded` and
   `charge.dispute.created`. The second one reports payments that take days, for example a bank transfer. The last two
   report money that went back. If your endpoint is older than this version, add these two to it.
3. Copy the signing secret into the file `payment_stripe`. The test mode has its own endpoint and its own secret.
4. You can try the connection with the secret of the test mode. The panel then shows that a test payment came. A test
   payment never counts: the order keeps waiting, and there is no tag. Put the live secret into the file afterwards.

A session counts when its `payment_status` is `paid`. The free trial of a subscription has `no_payment_required` and does
not count. A promotion code, a tax or a quantity that the buyer can change make the amount different, so leave the price
of such a product empty in the panel. Without a price in the panel only Stripe checks how much was paid.

Stripe may offer buyers their own currency on the payment page. The notification still names the price and the currency
that you set in Stripe, so enter exactly these in the panel.

#### Refunds and disputes at Stripe

When a payment is given back in full, or the buyer disputes it at their bank, the payment gets the status "refunded or
disputed" and you get the alert `payment_review`. From then on the condition **Paid for** is no longer true for this
payment. The tag is not removed automatically. Look at the person and remove it yourself if the access has to end.

- A refund of only a part of the sum changes nothing.
- When a dispute ends in your favour, the status stays, and the tag stays as well.
- When somebody paid twice through one link and you give one of the payments back, the other one still counts.
- Payments from before this version and payments of subscriptions cannot be matched with a refund, so they change nothing.

### Prodamus

1. Open the settings of your payment page and paste `<public_url>/pay/prodamus` into the field for notifications.
2. Copy the secret key from the same page into the file `payment_prodamus`.
3. As the link of the product use the full address of your page with the product in it, for example
   `https://shop.payform.ru/?products[0][name]=Course&products[0][price]=1990&products[0][quantity]=1&do=pay`. We did not
   check whether a short link (`payform.ru/...`) passes the order number on.

Buyers can change the sum on this page unless you turn that off there, so always enter the price in the panel.
The page has to send notifications as a form, which is the default. Do not add `callbackType=json` to the link.
Prodamus signs payments of its demo mode with another key, so they are refused.

### Everything else

Send `POST <public_url>/pay/generic` when the order is paid:

```
Content-Type: application/json
X-Timestamp: 1800000000
X-Signature: sha256=f814a2e641c077f5e789b4846f66e13aa7fc9e00e197f14c68e5fe824e9a3fc0

{"order":"0123456789abcdefghijkl","status":"paid","amount":"19.90","currency":"USD","id":"order-17"}
```

- `order` is what your page got in the address as `?order=...`.
- `status` is `paid`. Everything else is ignored.
- `amount` is a price with a point and `currency` is a code like `USD`. Both are needed, and a notification without an
  amount gets the status "needs a look".
- `id` is the number of the payment at your service. One number counts once.
- `X-Timestamp` is the current time in Unix seconds. More than 5 minutes away from our clock is refused.
- `X-Signature` is the HMAC-SHA256 of the timestamp, a point and the exact bytes of the body, written in hex. The key is
  the content of `payment_generic`. The time is signed together with the body, because a time of its own could be moved
  to another notification. The example above uses the key `test-secret`.

In a Code node of n8n:

```js
const crypto = require('crypto');
const body = JSON.stringify({ order, status: 'paid', amount: '19.90', currency: 'USD', id });
const time = String(Math.floor(Date.now() / 1000));
const signature = 'sha256=' + crypto.createHmac('sha256', secret).update(time + '.' + body).digest('hex');
```

The request needs one `Content-Length` header. A body sent in chunks is answered with 400, and a request without a length
with 411. Send `body` as it is. When the next node builds the JSON again, the signature does not match any more.

## 3. Use it in a flow

1. Add a product in **Settings > Payments**: a name, the service, the link of your payment page, a tag and the price. A
   payment of another amount does not give the tag. Only a product of Stripe can be saved without a price.
2. In a message of a flow add a link button and choose the product instead of typing an address. It cannot be in the
   first answer to a comment, because Instagram allows no links there.
3. Make a second flow with the trigger **Tag added** and this tag, and hand over there what was paid for.
4. Inside a flow the condition **Paid for** tells buyers from everybody else, for example to remind people who have not
   paid after an hour.

Every person gets one order number for one button in one run of the flow. When the message is repeated, the number stays
the same, until somebody pays through the link. The count of opened links works for these buttons as well.

## 4. What happens with a notification

| Notification | Answer | Result |
|---|---|---|
| No secret on the server, unknown service | 404 | Nothing |
| Wrong signature or time | 401 | Nothing. The panel shows when it happened |
| A payment in the test mode of Stripe | 200 | Nothing. The panel shows when it came |
| Not a paid order | 200 | Nothing, the order keeps waiting |
| Unknown order, for example a sale that did not start in a conversation | 200 | Counted |
| The same payment again | 200 | Nothing |
| Another right payment for an order that is paid already, for example somebody who paid twice | 200 | Its own line "paid once more" in the list. The tag, the flow and the event do not come again |
| Other amount or currency, the product, its tag or the contact was deleted, or the notification came from another service than the link. A second payment for the same order is checked in the same way | 200 | Status "needs a look", no tag, an alert to you |
| A full refund or a dispute at Stripe | 200 | Status "refunded or disputed", an alert to you. The tag stays |
| Paid | 200 | Status "paid", the tag, the event `payment_paid` in `/api/v1/events` and `payment.paid` for [your own services](event-hooks.md) |
| The database is busy | 503 | The service sends it again |

- The list with names and sums is for keys that may answer people (`GET /api/v1/payments/recent`, scope `operator`). A key
  that only looks sees how many payments there are, and `/api/v1/events` leaves `payment_paid` out for it.
- Payments that need a look stand first in the list. Compare such a payment at the service, give the tag to the contact
  by hand and mark the payment as sorted out in the panel. This mark gives no tag by itself.
- The condition **Paid for** looks at the payments and not at the tag. With `prodamus` and `generic` it stays true after
  you have given the money back and removed the tag. When a refund has to close the access there, let the flow check the
  tag.
- Always enter the price. A product of `prodamus` or `generic` cannot be saved without one. If you have such a product
  from an older version, it keeps working, but any sum gives its tag until you open it and enter the price. Whoever knows
  how these links work could use the order number of an expensive product on a cheaper payment page of yours.
- **Tag added** starts only when the person did not have the tag. To sell the same thing to somebody twice, remove the tag
  in the flow that hands it over.
- A payment does not allow you to write to somebody. Whoever unsubscribed gets nothing, and the 24 hours of the messenger
  count from the last action of the person as always. When they are over, the tag is there but the message is not sent.
  Tell people on the page after the payment to come back to the chat.
- When a person is erased, their orders are deleted, and a later notification finds nothing. Links that nobody paid are
  deleted after a year.
- With `retention_days` a payment that is old enough loses the person and its number at the service. The product, the sum
  and the date stay for your books. From then on the condition **Paid for** does not find this payment, but the tag of
  the person stays. An unpaid link loses its person as well, so a payment through it needs a look.

## 5. What the messengers allow

Checked on 22 December 2026.

| Messenger | Rule |
|---|---|
| Telegram | Digital goods and services may be sold in a bot only for Telegram Stars ([payments][tg-stars]: "must be carried out exclusively in Telegram Stars", [terms for developers][tg-terms], 6.2). Things and services in the real world may be paid through other providers |
| WhatsApp | Whoever sells through WhatsApp has to follow the commerce policy of Meta ([business policy][wa-policy]). It forbids downloadable digital content, digital subscriptions and digital accounts ([commerce policy][meta-commerce], "Subscriptions and Digital Products") |
| Instagram, Messenger | The same commerce policy is written for shops, catalogues and Marketplace. The [rules for messages][meta-messages] say nothing about links to a payment page or about digital goods |
| TikTok | We found no official rule about payment links in messages |
| VK | We could not open the rules for its bots, so nothing is claimed here |

Where a messenger forbids digital goods, the panel says so next to the choice of the product.

## 6. Sources

- Stripe: [signature][stripe-signature], [parameters of a payment link][stripe-link], [when an order is paid][stripe-paid],
  [amounts without decimals][stripe-currencies]. The header in their documentation comes without its secret, so it cannot
  be used as a test. The tests build signatures by the documented steps.
- Prodamus: [notification][prodamus-hook], [link][prodamus-link], [their library for the signature][prodamus-own]. They sign
  the fields and not the bytes, so the form has to be read before the signature can be checked. Its size, the number of
  fields and their depth are limited, and nothing is used before the check. The signatures in their examples do not
  belong to the data next to them.

[tg-stars]: https://core.telegram.org/bots/payments-stars
[tg-terms]: https://telegram.org/tos/bot-developers
[wa-policy]: https://whatsappbusiness.com/policy/
[meta-commerce]: https://www.facebook.com/policies_center/commerce
[meta-messages]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/policy
[stripe-signature]: https://docs.stripe.com/webhooks#verify-manually
[stripe-link]: https://docs.stripe.com/payment-links/url-parameters
[stripe-paid]: https://docs.stripe.com/checkout/fulfillment
[stripe-currencies]: https://docs.stripe.com/currencies#zero-decimal
[prodamus-hook]: https://help.prodamus.ru/payform/tekhnicheskaya-dokumentaciya/webhook-ob-oplate
[prodamus-link]: https://help.prodamus.ru/payform/tekhnicheskaya-dokumentaciya/sozdanie-platezhnoy-ssylki
[prodamus-own]: https://help.prodamus.ru/payform/integracii/rest-api/instrukcii-dlya-samostoyatelnaya-integracii-servisov
