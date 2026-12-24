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

If you connect accounts of clients, Meta treats you as a **Tech Provider**. Meta may then ask you to verify your
identity with a government ID and a selfie, so have both ready. At most 3 review requests may be in progress at the same
time.

Without review you can connect every account that you add under **App roles > Roles**, use all functions of DM Trigger with
it, and record the screencasts.

Two points where Meta's pages are not consistent:

- The page about [webhooks](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup) says that
  `comments` and `live_comments` need Advanced Access and a published app. The App Review page says Standard Access is
  enough for your own account. Test this with your app first, as in step 10 of [the setup guide](meta-setup.md).
- The page about [creating the app](https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app)
  says a verified business is required to publish an app.

### One app for several accounts

A DM Trigger instance serves one Instagram account, and a Meta app has one webhook address, one login address and one
address each for its two callbacks. If one app serves several accounts, put the router in front of the instances. It is
part of DM Trigger, and it passes each webhook, login and callback on to the right instance. Each customer keeps their own
instance with their own database and panel. [router.md](router.md) explains how to set it up and how to add a customer.

## Before you submit

1. Finish [Business Verification](https://developers.facebook.com/documentation/development/release/business-verification):
   **App settings > Basic > Verification > Start Verification**. An administrator of the business has to do it.
2. In **App settings > Basic** add an icon (1024 x 1024), a category, a business email address and these addresses:
   - **Privacy Policy URL**. [PRIVACY.md](../PRIVACY.md) describes what the software does. Your policy must also name
     you, your contact address, your server provider and your legal basis.
   - **Terms of Service URL**, the page with the terms of your own service.
   - The data deletion address: a page that explains how people have their data deleted, or the **Data deletion request
     URL** from step 7 of [the setup guide](meta-setup.md).
   - The platform **Website**, with the address of your site. If it is not in the list, add it with **Add platform**.

   All these pages must open without a login.
3. Set the redirect, deauthorize and data deletion addresses of the login, as in step 7 of the setup guide.
4. Use each permission successfully at least once within the 30 days before you submit. Going through the three
   screencasts below does this. Meta needs up to two days to register the calls.
5. Leave the app in Development mode until the review is finished. A published app can request only approved
   permissions, even from people with a role
   ([submission guide](https://developers.facebook.com/documentation/resp-plat-initiatives/individual-processes/app-review/submission-guide)).
6. Prepare an instance for the reviewers, as described below.

Then open **Use cases > Customize > API setup with Unified login > Complete app review**, and continue from there to the
request. If the dashboard offers **Become a Tech Provider**, finish this step first. Meta usually decides within a week.

This page describes the Unified login, the only one for new apps. In an app with the older Instagram login, the
permissions are called `instagram_business_basic`, `instagram_business_manage_comments` and
`instagram_business_manage_messages`.

## The permissions

Request exactly these three. Meta rejects a submission with permissions that the app does not use, and it expects a
separate text for each one. Use the texts as a start and describe your own service in your own words: Meta asks you not
to copy the same description from one permission to the next.

### `instagram_basic`

**Why it is needed.** The other two depend on it. DM Trigger reads the id and username of the connected account, to show
which account is connected and to accept events for this account only. It reads the list of recent posts and their captions,
to find comments that a webhook missed and to match a post with its keyword. The panel shows the posts, so that the owner
can choose the one a flow answers under.

**Description to adapt.** "A business owner connects their Instagram professional account in our panel. We read the
account's ID and username to show which account is connected and to route incoming events to it. We read the IDs, dates
and captions of recent posts to find the post a comment belongs to, and we show the posts so that the owner can choose
one. Without this permission the owner could not connect an account."

**The screencast must show**

1. The panel without a connected account.
2. A click on "Connect Instagram", the complete login at Meta with the choice of the Instagram account, and the consent
   screen with the name of your app and all three permissions.
3. The return to the panel, where the username of the account appears.

### `instagram_manage_comments`

**Why it is needed.** DM Trigger receives comments on the owner's posts and live broadcasts, looks for the keyword the
owner has chosen, sends one private reply to the person who wrote the comment, and answers publicly under the comment on
a post. It reads the comments of recent posts to find the ones that a webhook missed. If the owner switches it on, it
also hides comments that contain one of the owner's stop words or, as a separate option, a link. It never deletes a
comment, and the owner can bring every hidden comment back.

**Description to adapt.** "The owner chooses a keyword, for example GUIDE, and writes the replies. When somebody
comments with this word on the owner's post, our app sends one private reply with a button and one public answer under
the comment. The person asked for the material by commenting, and the owner does not have to answer hundreds of
comments by hand. The owner can also write a list of stop words. Our app hides comments with these words, shows the
owner which comments it has hidden, and makes a comment visible again when the owner asks for it."

**The screencast must show**

1. The consent screen of the login, with the name of your app and the three permissions.
2. The flow in the panel: the keyword, the private reply and the public answer.
3. A comment with the keyword, written from a second Instagram account.
4. The public answer under the comment, in Instagram.
5. The private reply in the messages of the second account, with the sentence that an automated assistant writes.
6. A stop word in the section "Spam under posts" of the settings, a comment with this word from the second account, and
   the same post in Instagram, where the comment is hidden. The panel lists it under "Found comments".

### `instagram_manage_messages`

**Why it is needed.** DM Trigger receives direct messages and taps on buttons and continues the conversation within the
24-hour window. The owner's flows can use these functions:

- They answer replies to the owner's stories and mentions of the account in other people's stories. Both arrive as
  messages.
- They show conversation starters, which are questions a person can tap before the first message, and a menu inside the
  chat.
- They start when a person opens the chat through a link with a `ref`, for example
  `https://ig.me/m/yourbrand?ref=summer`.
- They check whether the person follows the account, after this person has written or tapped a button.

A human reads and answers the conversations in the panel.

**Description to adapt.** "After the person taps the button in the private reply, our app sends the material they asked
for. People can also start a conversation by sending the keyword as a message, by replying to a story, by tapping one of
the questions or menu items that the owner has written, or by opening the chat through the owner's link. If a gift is
meant for followers, our app checks whether the person follows the account. The owner sees every conversation in the
panel, can pause the automation and answer personally. In a conversation we send messages only after the person has
written to the business or tapped a button, and only within 24 hours of that."

Leave out what you do not offer, and adapt the last sentence to the flows you run.

**The screencast must show**

1. The consent screen of the login, with the name of your app and the three permissions.
2. The first message in the chat, with the sentence that an automated assistant writes.
3. The second account taps the button and receives the answer.
4. The second account sends a message with the keyword and receives the answer.
5. The questions and the menu from the section "Chat menu" of the settings, in the chat in Instagram.
6. The conversation in the section "Inbox" of the panel.
7. A human answer, written in the panel, and its arrival in Instagram.
8. The action "Disconnect and delete all data" in the settings, and the panel without contacts and conversations after
   it.

Show in the same way every other function that you name in your description.

### Recording

- Record one video for each permission, and show the full path from the panel to Instagram and back.
- Open the panel with `/?lang=en` at the end of its address, so that it is in English. Explain with
  captions every element that does not explain itself.
- Use a resolution of at least 1080p and a browser window no wider than 1440 pixels. Meta does not need sound.
- Do not show tokens, the app secret or messages of real customers. Use test accounts.

## Automated messages

Meta asks for two things in every automated conversation, and a reviewer can look for them
([overview](https://developers.facebook.com/documentation/instagram-platform/overview)):

- **Say that it is automated** at the start of the conversation. Every ready-made flow of DM Trigger does this in the
  first message a person gets, in one of several wordings, for example: "I'm the automated assistant of this account."
  If you change these texts or write a flow of your own, keep such a sentence in its first message.
  Flows that were created before this sentence was added to the ready-made ones do not have it, so add it to them.
- **Offer a way to a human.** In DM Trigger, a person on your side answers in the inbox and pauses the automation for
  this conversation.

## Instance for the reviewers

Reviewers must be able to sign in and test. Do not give them your own account or a panel with real conversations.

1. Start a separate instance with its own state directory, and leave `username` and `ig_user_id` out of its
   `account.toml`, because the reviewer may connect their own test account.
2. Make its panel reachable over HTTPS, for example `https://review.example.com`, through a proxy to port 8702. Enter
   this address as `panel_url`, and as `origins` in the section `[control]`.
3. Publish one ready-made flow with the keyword `GUIDE`, for example "Guide from a comment".
4. Create a separate token: `dmtrigger --socket … token create meta-review --scope admin`. Revoke it after the review.
5. Create an Instagram test account for the reviewers in case they do not use their own.
6. Lower `reconcile_every_s` in the section `[limits]` of `account.toml`, for example to 300. This setting is the number
   of seconds between two checks for comments that Meta did not report, and 0 switches the checks off. The default is
   900, which is 15 minutes. A check leaves out comments younger than two minutes, and the next one finds them. This
   matters while the app is in Development mode, because Meta may then not report a comment from a person without a role
   in the app. Measure the time yourself and write the interval you have set into step 3 of the instructions.

### Instructions template

```
Website: https://review.example.com/?lang=en
   (the end of the address, ?lang=en, sets the interface to English)
Access key: <TOKEN>
Instagram test account (professional): <USERNAME> / <PASSWORD>

1. Open the website. On the screen "Sign in to your panel", paste the access key into the field "Access key" and click
   "Sign in".
2. Open "Settings" and click "Connect Instagram".
   Meta opens. Sign in with the test account above, choose this Instagram account and allow all three permissions.
   -> You return to the website. It says "Instagram is connected" and shows the username of the account with the mark
      "Connected" (instagram_basic).
3. In the Instagram app, use a second account and write the comment GUIDE under the latest post of the test account.
   -> A public answer appears under the comment, and a private reply with a button arrives in the messages of the
      second account (instagram_manage_comments). The private reply says that an automated assistant writes.
      The answer usually comes within a minute, and at the latest after the next check for missed comments. This
      check runs every <5> minutes and picks up comments that are at least two minutes old.
   To see how spam is hidden, open "Settings", find "Spam under posts", write the word casino into the field
   "Stop words", choose "Hide at once" and click "Save". Then write the comment casino from the second account.
   -> The comment is hidden in Instagram, and the website lists it under "Found comments" with the mark "Hidden"
      (instagram_manage_comments).
4. Tap the button in the private reply.
   -> A message with a link arrives (instagram_manage_messages).
5. On the website, open "Inbox", open this conversation, write a text into the field "Write an answer" and click "Send".
   -> The answer arrives in Instagram (instagram_manage_messages).
6. To delete the data, open "Settings", click "Disconnect and delete all data" and confirm.
   -> The account is disconnected, and its contacts, conversations and statistics are deleted. Only the flows and
      settings stay. The separate button "Disconnect" ends the access but keeps the data.
   You can also remove the app in Instagram under Settings > Website permissions > Apps and websites, and choose to
   send the deletion request.

To connect a second Instagram account, for example your own, after the test account:
   Click "Disconnect" in "Settings", click "Connect Instagram" and sign in to the second account. The website then
   shows that the server still keeps the data of the previous account. Click "Erase and connect another account",
   confirm, and sign in to the second account once more. The data of the previous account is erased.
   If you have used "Disconnect and delete all data" before, you only click "Connect Instagram" and sign in.

The app can send only one message to a person who has commented, within 7 days of the comment. For a comment on a live
broadcast it can do this only while the broadcast runs. It sends further messages only after the person has written or
tapped a button, and only within 24 hours of that.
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
