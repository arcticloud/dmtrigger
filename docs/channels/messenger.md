# Connect a Facebook Page (Messenger)

This guide takes you from nothing to a bot that answers messages to your Facebook Page and comments under its posts.
You need a Page that you manage, a Facebook account, a server and a domain name with HTTPS that points to this server.

The facts about Meta were checked in its documentation on 22 December 2026. On the same day messages, buttons, a comment with
its private and its public answer, and hiding a comment were tried on a live Page with an app that was not published. The last
section lists what is still open.

## 1. Create the Meta app

1. Open <https://developers.facebook.com/apps>, sign in and click **Create App**.
2. Choose the use case **Engage with customers on Messenger from Meta** and finish the steps.
3. Open the use case with **Customize** and add the permissions from the table.

| Permission | What it is needed for |
|---|---|
| `pages_messaging` | Messages, private replies to comments, starters and the menu |
| `pages_manage_metadata` | Receiving events of the Page |
| `pages_show_list` | Meta requires it together with the others |
| `pages_read_engagement` | Reading your own posts, to find comments that were missed |
| `pages_read_user_content` | Reading comments and who wrote them |
| `pages_manage_engagement` | The public reply under a comment, and hiding spam comments |

Without comments you need only the first three. If the use case for Messenger does not offer the last two, add the use
case for managing a Page to the same app.

Copy two values: the **App secret** from *App settings > Basic*, and the numeric id of your Page. The id is shown on the
Page under *About > Page transparency*, and next to the Page in the Messenger settings of the app.

## 2. Get a Page access token

The person who creates the token must be able to manage messages and comments of the Page (the tasks `MESSAGING` and
`MODERATE`).

- **Messages only:** open the Messenger settings of the app, find **Generate access tokens**, connect the Page and
  copy the token.
- **With comments:** open the [Graph API Explorer](https://developers.facebook.com/tools/explorer/), choose your app, add
  all the permissions from the table and generate a *User* token. Exchange it for a
  [long-lived one](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/), and with
  the long-lived token request `me/accounts`. The answer has an `access_token` for every Page.

A Page token made from a long-lived user token has no expiry date. It stops working when that person changes the
password, loses the role on the Page or removes the app. Use the token of the **Page**, not of the user.

## 3. Write the three secrets

The secrets are files in one folder, and each file holds nothing but the value.

| File | Content |
|---|---|
| `access_token` | The Page token |
| `app_secret` | The App secret. Meta signs every event with it |
| `verify_token` | A random string that you make up and enter in step 6 |

```sh
mkdir -m 700 credentials
openssl rand -hex 32 > credentials/verify_token
nano credentials/access_token credentials/app_secret
```

## 4. Write account.toml

```toml
name = "shop-fb"
channel = "messenger"
account_id = "100200300400500"                  # the numeric id of the Page
public_url = "https://bot.example.com/fb"
listen_port = 8711

[control]
port = 8712                                     # the panel
```

There is no `[messenger]` table, because this channel has no settings of its own. `graph_version` picks the version of
the Graph API and is `v24.0` without the line. Leave `follow_gate` off: Meta does not tell whether a person follows a
Page, so the program refuses to start with it. The condition `contact.is_follower` is always unknown here.

In the settings of the app, **Require app secret** (*App settings > Advanced*) has to stay off.

Put a web server with HTTPS in front of the port. This is the whole configuration for [Caddy](https://caddyserver.com/):

```
bot.example.com {
    reverse_proxy 127.0.0.1:8711
}
```

## 5. Start

Check the token first. This command sends no messages. It shows that the token can read the Page, and it does not check
the permissions.

```sh
dmtrigger check-meta --account account.toml --secrets credentials
dmtrigger serve --account account.toml --secrets credentials
```

At every start the program installs the app on the Page for the fields it needs. If Meta refuses, the log says
`Meta refused to subscribe the Page to the app` with a code. When Meta cannot be reached, it tries again every minute.

## 6. Enter the webhook in the app

The program must already be running, because Meta checks the address at once.

1. In the Messenger settings of the app, find **Configure webhooks**.
2. Enter your `public_url` with `/webhook` at the end as the **Callback URL**, for example
   `https://bot.example.com/fb/webhook`, and the content of `verify_token` as the **Verify token**.
3. Subscribe to these fields of the object **Page**: `messages`, `messaging_postbacks`, `messaging_referrals`, `feed`.
4. Enter the two addresses for removed permissions, as described below.
5. Publish the app. Meta asks for a link to a privacy policy.

Now write a keyword to the Page from an account that has a role on the app. The answer should arrive at once.

Comments are different before the app is published: in our check Meta sent no events about them, not even for an
administrator of the app. The program still answers them, but only when it reads the posts itself, every 15 minutes and
right after a start.

### When somebody removes the app

Meta tells your server when a person removes the app from their Facebook account, and when they ask to have their data
deleted. Enter these addresses in the app, with your own `public_url`:

| Field of the app | Address |
|---|---|
| **Deauthorize callback URL**, in the settings of Facebook Login | `https://bot.example.com/fb/meta/deauthorize` |
| **Data deletion request URL**, in *App settings > Basic* | `https://bot.example.com/fb/meta/data-deletion` |

The first address stops all sending and raises the alert `meta_deauthorized`. Meta does not say whose token ended, so
this happens after every such request. To go on, create a new token, put it into `access_token` and restart. A restart
with the old token does not help.

The second address deletes the person whose id is in the request and answers with a code and a link to a status page.
Meta signs these requests with the id of a Facebook user, and the people who write to your Page have other ids. For
most requests the status page therefore says that nothing is stored under this id, and it suggests writing to the Page. When
somebody asks you there, delete the contact in the panel or with `DELETE /api/v1/contacts/{id}?erase=true`.

## 7. App Review

With **Standard Access** the app only gets data of people who have a role on it, such as administrators and testers.
Everybody else needs **Advanced Access**, and for that Meta asks for App Review and Business Verification. Request it for
every permission from step 1 that you use.

One page of Meta says that no review is needed when you only exchange messages for your own Page, and the pages about
webhooks and private replies say that customers without a role need Advanced Access. Plan for the review, and test with
an account that has no role on the app before you announce the bot.

For the review Meta wants a published Page, a working webhook and a recording for each permission: a person comments, the
private message and the public reply appear, and the person presses the button and gets the answer.

## How people enter a chat

- **They write a word**, in a message or in a comment. Answers to comments count too.
- **They comment.** A comment allows exactly one private message, for 7 days. The conversation continues when the person
  presses its button or writes, and then for 24 hours after each action.
- **They follow a link.** `https://m.me/<your page>?ref=summer` starts the flow whose link trigger has the ref `summer`.
  In a new chat Meta passes the ref on only when the person taps **Get Started** or a starter, so set at least one item
  of the menu or one starter. Meta says that refs may be missing for some people on Android.
- **They tap a starter or the menu.** With the menu the program also sets the Get Started button, because Meta requires
  it. A tap on the button counts as writing the words on it, so a welcome flow answers it. The button stays when you
  empty the menu. Meta can take up to 24 hours to show a new menu.

Edited, hidden and deleted comments, reactions, comments of the Page itself and comments without an author are ignored.
Every 15 minutes the program also reads the newest posts and picks up comments that did not arrive.
It reads up to 200 comments of the last 72 hours under each post.

## Limits

- Text of a message: 2000 characters, with buttons 640. Three buttons, 13 quick replies, 10 cards. A title on a button
  has 20 characters. The editor of the program is stricter for plain text (1000 bytes).
- A code word cannot be bound to a single post, because ids of Facebook posts contain `_`. Use a flow with a comment
  trigger for that. It accepts ids like `100200300400500_900`.
- Meta counts requests against the number of people who are in touch with the Page (200 per person in 24 hours). When it
  refuses a request because of a limit, all sending pauses for 15 minutes.

## When something does not work

| What you see | What it means |
|---|---|
| `account_id must be the numeric id of the Facebook Page` | The name or the address of the Page was entered instead of the id |
| Meta does not accept the callback URL | The program is not running, the address has no valid certificate, or `verify_token` differs |
| `webhook with bad signature rejected` | `app_secret` belongs to another app |
| Code 200 or 10 | A permission is missing in the token, or the person has no role on an app without Advanced Access |
| Messages work, comments do not or only after minutes | The app is not published, the field `feed` is not subscribed, or `pages_read_user_content` is missing, and then Meta leaves out the author |
| The private message arrives, the public reply does not | `pages_manage_engagement` is missing |
| Code 10 with 2018300 | Another app or Meta's own assistant controls the conversation. Look at the conversation routing of the Page |
| Code 10 with 1893063 | Meta has restricted sending for this Page for a while. The program pauses and tries again |
| All sending has stopped | The token was rejected (code 190). Create a new one, put it into `access_token` and restart |

## For developers: what was checked and what is open

| Fact | Source |
|---|---|
| Sending, `messaging_type`, `recipient_id` in the answer | [send messages][send], [Send API reference][send-api] |
| Private reply through `recipient.comment_id`, 7 days, one message, every message type allowed | [private replies][private] |
| The author of a comment has a Page-scoped id, the same kind as in Messenger | [comments of a Page][comments] calls `from.id` the PSID; [Graph API 3.0][v3] says that the Pages API returns Page-scoped ids |
| Public reply: `POST /{comment_id}/comments` | [comments of a Page][comments] shows it for a post, and [the comments edge][edge] says that comments have the same edge |
| Hiding a comment: `POST /{comment_id}` with `is_hidden`, only for comments of a Page | [comment reference][comment] |
| `feed`: `item`, `verb`, `comment_id`, `post_id`, `created_time`, `from` | [Page webhooks][page-webhooks] |
| Starters, menu, Get Started, 10 calls in 10 minutes | [profile API][profile], [Page profile reference][page-profile], [menu][menu], [starters][starters] |
| Error codes, among them 80001 and 80006 for quotas | [error codes][errors], [rate limits][rates] |

Not confirmed, because the documentation is silent or contradicts itself:

- **The id in the `feed` event.** The page about webhooks only says "sender information". The code relies on the two
  sources above. In our check the comment read through the Graph API carried the same id as the messages of that person,
  and the button in the private reply worked. The event itself was not seen, because the app was not published.
- **Comment and post ids** are taken to be the same in events and in answers of the Graph API, so that polling does not
  answer twice. Meta also refuses a second private reply to the same comment.
- **The permission for hiding.** The comment reference names none. An older version of it asks for the task `MODERATE`
  with `pages_read_engagement` and `pages_manage_engagement`, which the bot needs anyway. With these two, hiding and
  showing a comment again worked in our check.
- **An answer to an answer.** Whether Meta accepts a public reply at the second level of comments is not stated.
- **The menu and the Get Started button in one request.** The reference allows several properties in one body, and Meta's
  own [sample app][sample] does it.
- **`messaging_type` is always `RESPONSE`**, also for broadcasts. They go out inside the 24 hours only, where Meta
  allows both `RESPONSE` and `UPDATE`.
- **Code 10 with 1893063** is treated as a limit and not as a refusal of one message. Meta calls it temporary and gives
  no duration.
- **The window after a comment.** One page lists a comment among the actions that open the 24 hours, the page about
  private replies says that the person has to answer first. The code follows the second.

[send]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/send-messages
[send-api]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/reference/messenger-platform-send-api
[private]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/discovery/private-replies
[comments]: https://developers.facebook.com/documentation/pages-api/comments-mentions
[v3]: https://developers.facebook.com/documentation/development/graph-api/changelog/version3.0
[comment]: https://developers.facebook.com/docs/graph-api/reference/comment/
[edge]: https://developers.facebook.com/docs/graph-api/reference/object/comments/
[page-webhooks]: https://developers.facebook.com/docs/graph-api/webhooks/reference/page/
[profile]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/reference/messenger-profile-api
[page-profile]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/reference/page-messenger-profile
[menu]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/send-messages/persistent-menu
[starters]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/reference/messenger-profile-api/ice-breakers
[errors]: https://developers.facebook.com/documentation/business-messaging/messenger-platform/error-codes
[rates]: https://developers.facebook.com/docs/graph-api/overview/rate-limiting/
[sample]: https://github.com/fbsamples/original-coast-clothing
