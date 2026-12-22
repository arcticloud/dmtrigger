# Meta App Review

## Do you need it?

| Your situation | Access level | App Review | Business Verification |
|---|---|---|---|
| You run DM Trigger for an account you own or manage, with your own Meta app | Standard | Not required | Not for access |
| You connect accounts of clients or customers through your Meta app | Advanced | Required | Required |

Source: [App Review for the Instagram API](https://developers.facebook.com/documentation/instagram-platform/app-review).
Most people who host DM Trigger themselves are in the first row and can stop reading here.

**Standard Access** works for people and accounts that have a role in your Meta app. Every new app has it.
**Advanced Access** works for everybody else. Meta grants it for each permission separately, after App Review and
[Business Verification](https://developers.facebook.com/documentation/development/release/business-verification), and
you confirm your data use every year ([access levels](https://developers.facebook.com/docs/graph-api/overview/access-levels)).

Without review you can connect every account that you add under **App roles > Roles**, use all functions of DM Trigger with
it, and record the screencasts.

Two points where Meta's pages are not consistent:

- The page about [webhooks](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup) says that
  `comments` and `live_comments` need Advanced Access and a published app. The App Review page says Standard Access is
  enough for your own account. Test this with your app first, as in step 10 of [the setup guide](meta-setup.md).
- The page about [creating the app](https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app)
  says a verified business is required to publish an app.

### One app for several accounts

An DM Trigger instance serves one Instagram account, and a Meta app has one webhook address. If one app serves several
accounts, you need something in front that passes each webhook to the right instance. DM Trigger does not include this. An
instance ignores events for accounts other than its own.

## Before you submit

1. Finish [Business Verification](https://developers.facebook.com/documentation/development/release/business-verification):
   **App settings > Basic > Verification > Start Verification**. An administrator of the business has to do it.
2. In **App settings > Basic** add an icon (1024 x 1024), the address of your privacy policy, a category and a business
   email address. [PRIVACY.md](../PRIVACY.md) describes what the software does. Your policy must also name you, your
   contact address, your server provider and your legal basis.
3. Set the redirect, deauthorize and data deletion addresses, as in step 7 of the setup guide.
4. Use each permission successfully at least once within the 30 days before you submit. Going through the three
   screencasts below does this. Meta needs up to two days to register the calls.
5. Leave the app in Development mode until the review is finished. A published app can request only approved
   permissions, even from people with a role
   ([submission guide](https://developers.facebook.com/documentation/resp-plat-initiatives/individual-processes/app-review/submission-guide)).
6. Prepare an instance for the reviewers, as described below.

Then open **Instagram > API setup with Instagram login > Complete app review > Continue to app review**, and click
**Edit** under **App Review > Requests**. Meta usually decides within a week.

## The permissions

Request exactly these three. Meta rejects a submission with permissions that the app does not use, and it expects a
separate text for each one. Use the texts as a start and describe your own service in your own words: Meta asks you not
to copy the same description from one permission to the next.

### `instagram_business_basic`

**Why it is needed.** The other two depend on it. DM Trigger reads the id and username of the connected account, to show which
account is connected and to accept events for this account only. It reads the list of recent posts and their captions, to
find comments that a webhook missed and to match a post with its keyword.

**Description to adapt.** "A business owner connects their Instagram professional account in our panel. We read the
account's ID and username to show which account is connected and to route incoming events to it. We read the IDs, dates
and captions of recent posts to find the post a comment belongs to. Without this permission the owner could not connect
an account."

**The screencast must show**

1. The panel without a connected account.
2. A click on the connect button, the complete Instagram login, and the consent screen with all three permissions.
3. The return to the panel, where the username of the account appears.

### `instagram_business_manage_comments`

**Why it is needed.** DM Trigger receives comments on the owner's posts, looks for the keyword the owner has chosen, sends one
private reply to the person who wrote the comment, and answers publicly under the comment.

**Description to adapt.** "The owner chooses a keyword, for example GUIDE, and writes the replies. When somebody
comments with this word on the owner's post, our app sends one private reply with a button and one public answer under
the comment. The person asked for the material by commenting, and the owner does not have to answer hundreds of
comments by hand."

**The screencast must show**

1. The flow in the panel: the keyword, the private reply and the public answer.
2. A comment with the keyword, written from a second Instagram account.
3. The public answer under the comment, in Instagram.
4. The private reply in the messages of the second account.

### `instagram_business_manage_messages`

**Why it is needed.** DM Trigger receives direct messages and taps on buttons, continues the conversation within the 24-hour
window, checks whether the person follows the account if the owner's flow asks for it, and lets a human read and answer
the conversation in the panel.

**Description to adapt.** "After the person taps the button in the private reply, our app sends the material they asked
for. People can also start a conversation by sending the keyword as a message. The owner sees every conversation in the
panel, can pause the automation and answer personally. We send messages only after the person has written to the
business or tapped a button, and only within 24 hours of that."

Adapt the last sentence to the flows you run.

**The screencast must show**

1. The second account taps the button and receives the answer.
2. The second account sends a message with the keyword and receives the answer.
3. The conversation in the inbox of the panel.
4. A human answer, written in the panel, and its arrival in Instagram.

### Recording

- Record one video for each permission, and show the full path from the panel to Instagram and back.
- Set the panel to English. Explain with captions every element that does not explain itself.
- Use a resolution of at least 1080p and a browser window no wider than 1440 pixels. Meta does not need sound.
- Do not show tokens, the app secret or messages of real customers. Use test accounts.

## Automated messages

Meta asks for two things in every automated conversation, and a reviewer can look for them
([overview](https://developers.facebook.com/documentation/instagram-platform/overview)):

- **Say that it is automated**, where the law requires it, and preferably everywhere. For example: "Hi, I'm the
  automated assistant of @yourbrand." DM Trigger does not add this sentence. Write it into the first message of your flow.
- **Offer a way to a human.** In DM Trigger, a person on your side answers in the inbox and pauses the automation for this
  conversation.

## Instance for the reviewers

Reviewers must be able to sign in and test. Do not give them your own account or a panel with real conversations.

1. Start a separate instance with its own state directory, and leave `username` and `ig_user_id` out of its
   `account.toml`, because the reviewer may connect their own test account.
2. Make its panel reachable over HTTPS, for example `https://review.example.com`, through a proxy to port 8702. Enter
   this address as `panel_url`, and as `origins` in the section `[control]`.
3. Publish one simple flow with the keyword `GUIDE`.
4. Create a separate token: `dmtrigger --socket … token create meta-review --scope admin`. Revoke it after the review.
5. Create an Instagram test account for the reviewers in case they do not use their own.

### Instructions template

```
Website: https://review.example.com
Sign in: paste this access token into the login form: <TOKEN>
Instagram test account (professional): <USERNAME> / <PASSWORD>

1. Open the website and sign in with the access token. The interface is in English.
2. Open Settings and click the button to connect Instagram.
   Sign in with the test account above and allow all three permissions.
   -> You return to the website. The username of the account is shown (instagram_business_basic).
3. In the Instagram app, use a second account and write the comment GUIDE under the latest post of the test account.
   -> A public answer appears under the comment, and a private reply with a button arrives in the messages of the
      second account within about one minute (instagram_business_manage_comments).
4. Tap the button in the private reply.
   -> A message with a link arrives (instagram_business_manage_messages).
5. On the website, open the inbox, open this conversation, write an answer and send it.
   -> The answer arrives in Instagram (instagram_business_manage_messages).
6. To remove the data, click Disconnect in the settings, or remove the app in Instagram under
   Settings > Website permissions > Apps and websites, and choose to send the deletion request.

The app sends one private reply per comment and writes to a person only after they have commented, written or tapped.
Contact during the review: <NAME>, <EMAIL>
```

Go through these steps yourself with fresh accounts before you submit. Paths and buttons have to match what the reviewer
sees.

## Data handling questions

Meta asks these [questions](https://developers.facebook.com/docs/development/release/data-handling-questions/questions-preview)
for Advanced Access and for published apps, and repeats them in the yearly check. The answers are about you, not about
the software. This is what DM Trigger contributes to them:

| Question | What to consider |
|---|---|
| Do you have data processors or service providers with access to Platform Data? | DM Trigger sends nothing to its authors and has no telemetry. Your hosting company stores the data for you, so it is normally a processor ("IT solutions and services, including cloud storage and processing"). Add every service that your flows call with `http_request`, the receiver of `alert_webhook`, and the place where you keep backups. |
| In which countries do they process it? | The location of your server and of those services, and the places from which they are accessed. |
| Who is responsible for the Platform Data? | You or your company, with the country. Not the authors of DM Trigger. |
| Have you given personal data to public authorities for national security reasons in the past 12 months? | Only you know this. |
| Which policies do you have for such requests? | Tick only what you really do. |

If you host DM Trigger for clients, you are the provider of your clients, and your contract with them has to say so.

## If the review is refused

Meta names the permission and the reason. The usual ones are a screencast that does not show the login with the consent
screen, instructions that do not work for the reviewer, and permissions that are not used. Correct this point and submit
again. Permissions that were approved stay approved.
