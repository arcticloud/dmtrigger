# Connect your Instagram account

This guide takes you from nothing to a bot that answers comments on your own Instagram account. You do not need to have
seen the Meta dashboard before. Your Meta app stays in Development mode, and for an account you own Meta does not ask
for App Review.

Meta renames buttons from time to time. The names below were checked against Meta's documentation on 21 December 2026:
[creating the app](https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app) and
[the Instagram use case](https://developers.facebook.com/documentation/development/create-an-app/instagram-use-case).

## What you need

- An Instagram **professional** account (Business or Creator). It must be public, because Meta sends no comments from
  private accounts. You can switch the type for free in the Instagram app under *Settings > Account type and tools*.
- A Facebook account to sign in to the Meta dashboard.
- A server with Docker, or with Python 3.12 or newer.
- A domain name that points to this server, with HTTPS. The examples use `https://bot.example.com`.

You do not need a Facebook Page.

## 1. Make the server reachable

DM Trigger opens two ports, both on `127.0.0.1` only:

| Port | What it is | Who may reach it |
|---|---|---|
| 8701 | Messages and callbacks from Meta | The internet, through HTTPS |
| 8702 | The control panel and its API | Only you |

Put a web server with HTTPS in front of port 8701. With [Caddy](https://caddyserver.com/) this is the whole
configuration, and it obtains the certificate by itself:

```
bot.example.com {
    reverse_proxy 127.0.0.1:8701
}
```

If the address has a path, for example `https://example.com/hooks/ig`, use that whole address as the public URL later.
It does not matter whether your proxy removes the path before it passes the request on.

## 2. Create the Meta app

1. Open <https://developers.facebook.com/apps> and sign in with Facebook. On the first visit Meta asks you to register
   as a developer. Follow the steps.
2. Click **Create App** in the upper right.
3. If you are asked for a business, choose one or continue without it, then click **Next**.
4. When you are asked for a use case, choose **Other** and click **Next**.
5. For the app type choose **Business** and click **Next**.
6. Enter a name, for example "My comment bot", and your email address, and finish.

You are now in the dashboard of your app. Find the **Instagram** product in the list and click **Set up**.

Some accounts see a newer screen without **Other**. In that case choose the use case **Manage messaging and content on
Instagram**, open it with **Customize**, and select **API setup with Instagram login** on the left.

## 3. Copy the two values

Open **Instagram > API setup with Instagram login** in the menu on the left. At the top you see:

- **Instagram app ID**
- **Instagram app secret** (click **Show**)

These are not the same as the *App ID* and *App secret* under **App settings > Basic**. You need the two with the word
"Instagram". Treat the secret like a password. Leave this page open.

If there is a button **Add all required permissions**, click it. The bot needs these three and no others:
`instagram_business_basic`, `instagram_business_manage_messages` and `instagram_business_manage_comments`.

## 4. Create the settings on your server

With Docker, in the folder of this repository:

```sh
docker compose run --rm init
```

Without Docker, after `python -m pip install .`:

```sh
dmtrigger init
```

The command asks for a short name for the account, your Instagram username, the two values from step 3 and your public
address. If you enter the username, nobody can connect a different account to this server by mistake.

It creates `account.toml` and a folder `credentials/`, and then prints a list of addresses and a **verify token**. You
paste them into Meta in steps 6 and 7. Keep `credentials/` private and never send it to anybody.

`dmtrigger init --help` lists the flags for use in scripts. Give the secret with `--app-secret-file`, because a value on the
command line stays in the shell history.

## 5. Start the service

Meta checks your address at the moment you save it, so the service has to run first. With Docker:

```sh
docker compose up -d --build
docker compose exec dmtrigger dmtrigger --socket /run/dmtrigger/admin.sock token create owner --scope admin
```

Without Docker, use the two commands that `dmtrigger init` printed. The second command shows a token for the panel. It is
shown once, so save it in your password manager.

Check the public address from any computer. The answer has to be `ok`:

```sh
curl https://bot.example.com/health
```

## 6. Tell Meta where to send comments and messages

In the dashboard, on the page **API setup with Instagram login**, find the section **Configure webhooks**.

1. Paste the **Callback URL** that `dmtrigger init` printed. It ends in `/webhook`.
2. Paste the **Verify token**.
3. Click **Verify and save**. An error here means that Meta cannot reach your server. Repeat the check from step 5.
4. Subscribe to the fields `comments`, `live_comments`, `messages`, `messaging_postbacks` and `messaging_referral`. The
   last one reports when somebody opens an existing chat through an `ig.me` link. Everything else works without it.

## 7. Allow the login

On the same page, find the section **Set up Instagram business login**.

1. Click **Set up**, paste the **OAuth redirect URI** that `dmtrigger init` printed, and click **Save**. It ends in
   `/connect/callback`.
2. Click **Business login settings**.
3. Check that the address in **OAuth redirect URIs** is exactly the same, without an additional `/` at the end.
4. Paste the **Deauthorize callback URL** and the **Data deletion request URL**.
5. Click **Save**.

## 8. Add your own account to the app

While the app is in Development mode, only accounts that you add to it can sign in.

1. On the same page, find **Generate access tokens** and click **Add account**.
2. Sign in to your Instagram account in the window that opens and confirm.

You can see and remove accounts under **App roles > Roles**. You do not need the token that Meta can generate here.

## 9. Connect

1. Open the panel at <http://127.0.0.1:8702>. If it runs on a remote server, open a tunnel on your computer first:
   `ssh -L 8702:127.0.0.1:8702 you@your-server`.
2. Sign in with the token from step 5.
3. Open **Settings** and click **Connect Instagram**. Instagram asks for the three permissions. Leave all of
   them on and confirm.
4. You come back to **Settings**, and it shows "Instagram is connected" and your username.

The service starts to work at once, without a restart. The access token is stored on your server only. It is valid for
60 days, and the service renews it by itself when fewer than 20 days are left.

## 10. Try it

1. Publish a flow with a keyword in the panel.
2. Write a comment with this keyword under one of your posts **from a different Instagram account**. The bot ignores
   comments from the connected account itself.
3. A message with a button should arrive within a few seconds.

Meta's own pages disagree about whether an app in Development mode receives comments from people who have no role in
it. If a comment from a stranger does not arrive but one from an account you added in step 8 does, publish the app:
click **Publish** in the menu on the left. Meta then asks for a privacy policy address, an icon and a category, and it
may ask you to verify your business. You can use [PRIVACY.md](../PRIVACY.md) as the basis for the policy.

You do not need App Review for your own account. [App review](app-review.md) explains when you do.

## When something does not work

The panel explains these problems in words under **Settings**, and `GET /api/v1/connection` returns them as
`problems[].code`.

| Code | What to do |
|---|---|
| `app_not_configured` | Add `public_url` to `account.toml` and restart the service. |
| `not_connected` | Do step 9. |
| `webhook_not_verified` | Do step 6. |
| `webhook_not_subscribed` | Meta did not confirm the subscription. The service tries again every hour. If it stays, click **Connect again** and leave all permissions on. |
| `webhook_bad_signature` | See "Two app secrets" below. |
| `token_refresh_failed` | The service tries again every 6 hours. If it stays, click **Connect again**. |
| `token_expiring`, `token_expired`, `token_rejected` | Click **Connect again**. A password change or removing the app in Instagram also ends the access. |
| `token_expiry_unknown` | The token was put into `credentials/` by hand. Click **Renew access** once, when the token is at least 24 hours old. |
| `token_file_invalid` | The stored connection is damaged. Click **Connect Instagram** to replace it. |

If the login itself fails, the panel shows "Instagram was not connected" and the reason. The server sends the browser back
with the reason as `connect_error=` in the address:

| Code | What it means |
|---|---|
| `access_denied` | You cancelled the login. |
| `missing_permissions` | One of the three permissions was switched off. |
| `account_mismatch` | You signed in to a different account than the one expected here. Sign out of Instagram in this browser. To move to another account, click **Disconnect** first and check `username` in `account.toml`. |
| `previous_account_data` | You signed in to a different account, but the contacts and conversations of the previous one are still stored. Nothing was changed. Click **Erase and connect another account** in Settings, or sign in to the previous account. |
| `meta_error` | Meta refused. Most often the Instagram app secret is wrong. The log has Meta's error number. |
| `meta_unavailable` | The server cannot reach Meta. |

"This login link is not valid any more" means that the link was used twice or is older than 10 minutes. Start again from
the panel. If Instagram itself shows an error about the redirect address, compare it with step 7.

### Two app secrets

A Meta app has an Instagram app secret (step 3) and a Meta app secret (**App settings > Basic**). Meta does not document
which of them signs the webhooks. If the panel reports `webhook_bad_signature`, save the second one as
`credentials/meta_app_secret` with the same owner and permissions as the other files there, and restart. The service
then accepts both. With the systemd unit in `deploy/`, also add
`LoadCredential=meta_app_secret:/etc/dmtrigger/secrets/%i/meta_app_secret` in a drop-in.

## Settings in `account.toml`

| Setting | Meaning |
|---|---|
| `login` | `"instagram"` for this guide. Without it, the account uses Facebook Login as before. |
| `app_id` | The Instagram app ID. |
| `public_url` | The public HTTPS address of port 8701. |
| `panel_url` | Where the browser returns to after the login. |
| `username`, `ig_user_id` | Optional. Only this account can be connected. |
| `dry_run` | `true` records messages as sent without sending them to Instagram. |
| `signature` | `true` adds the line "Answered by DM Trigger" under the first flow message a person gets, once per person. `init` writes `true`; without the line in the file it is off. |
| `retention_days` | Messages and personal events older than this are removed. Default 365, 0 keeps them. See `PRIVACY.md`. |
| `[limits]` `dms_per_hour`, `campaign_dms_per_hour` | Highest number of DMs per hour for answers (600) and for broadcasts and sequences (200). 0 means no limit. |

## Accounts that already use a Facebook Login token

They keep working without any change. Their token starts with `EAA`, stays in the credentials directory and is replaced
there. For them **Settings** shows how to replace the token on the server instead of the buttons **Connect Instagram**,
**Renew access** and **Disconnect**. When such an account needs the data deletion address, set `public_url`. Meta then
sends the id of a Facebook user, which DM Trigger cannot match with an Instagram contact, so the status page answers that
nothing is stored under this id. Delete the contacts yourself in that case.
