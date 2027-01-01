# Connect your Instagram account

This guide takes you from nothing to a bot that answers comments on your own Instagram account. You do not need to have
seen the Meta dashboard before. Your Meta app stays in Development mode, and for an account you own Meta does not ask
for App Review.

Meta renames buttons from time to time. The names below are the ones the dashboard showed on 24 December 2026. New apps
can use only the **Unified login**, and this guide describes it. If you have an older app with "API setup with Instagram
login", see [Apps with the older Instagram login](#apps-with-the-older-instagram-login).

## What you need

- An Instagram **professional** account (Business or Creator). It must be public, because Meta sends no comments from
  private accounts. You can switch the type for free in the Instagram app under *Settings > Account type and tools*.
- A Facebook account to sign in to the Meta dashboard.
- A server with Docker, or with Python 3.12 or newer.
- A domain name that points to this server, with HTTPS. The examples use `https://bot.example.com`.

You do not need a Facebook Page. The Unified login shares your Instagram account through a Meta business portfolio. If
you have none, create one for free at <https://business.facebook.com>.

## 1. Make the server reachable

DM Trigger opens two ports, both on `127.0.0.1` only:

| Port | What it is | Who may reach it |
|---|---|---|
| 8701 | Messages and callbacks from Meta | The internet, through HTTPS |
| 8702 | The control panel and its API | Only you |

Put a web server with HTTPS in front of port 8701. With [Caddy](https://caddyserver.com/) this is the whole
configuration, and it obtains the certificate by itself:

```
{
    servers {
        timeouts {
            read_body 5s
        }
    }
}

bot.example.com {
    reverse_proxy 127.0.0.1:8701
}
```

The first block closes connections that announce a message and then do not send it within five seconds. It has to be at
the top of the file and applies to every site in it.

If the address has a path, for example `https://example.com/hooks/ig`, use that whole address as the public URL later.
It does not matter whether your proxy removes the path before it passes the request on.

## 2. Create the Meta app

1. Open <https://developers.facebook.com/apps> and sign in with Facebook. On the first visit Meta asks you to register
   as a developer. Follow the steps.
2. Click **Create App** in the upper right.
3. Enter a name, for example "My comment bot", and your email address.
4. As the use case choose **Manage messaging & content on Instagram**.
5. Choose your business portfolio and finish. Meta may ask for your Facebook password.

Now give the app its permissions. Open **Use cases**, click **Customize** next to the Instagram use case and open
**Permissions and features**. Click **Add** next to these three and no others: `instagram_basic`,
`instagram_manage_comments` and `instagram_manage_messages`.

## 3. Create the login configuration and copy three values

The configuration tells Meta what the login window asks for. Open **Facebook Login for Business > Configurations** in the
menu on the left and click **Create configuration**:

| Step | What to choose |
|---|---|
| Name | Any name, for example "Instagram" |
| Login variation | **General** |
| Products | Nothing |
| Access token | **System-user access token**, expiration **Never** |
| Assets | **Instagram accounts** only |
| Permissions | `instagram_basic`, `instagram_manage_comments`, `instagram_manage_messages` |

If the list of permissions is empty, the app does not have them yet. Add them as described in step 2.

Meta shows the **Configuration ID** when you finish. Copy it. Then open **App settings > Basic** and copy the other two:

- **App ID**
- **App secret** (click **Show**)

Treat the secret like a password.

## 4. Create the settings on your server

With Docker, in the folder of this repository:

```sh
docker compose run --rm init
```

Without Docker, after `python -m pip install .`:

```sh
dmtrigger init
```

The command asks for a short name for the account, your Instagram username, the three values from step 3 and your public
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

In the dashboard open **Use cases > Customize > API setup with Unified login** and find the section **Configure
webhooks**.

1. Paste the **Callback URL** that `dmtrigger init` printed. It ends in `/webhook`.
2. Paste the **Verify token**.
3. Click **Verify and save**. An error here means that Meta cannot reach your server. Repeat the check from step 5.
4. Subscribe to the fields `comments`, `live_comments`, `messages`, `messaging_postbacks` and `messaging_referral`. The
   last one reports when somebody opens an existing chat through an `ig.me` link. Everything else works without it.

## 7. Allow the login

Open **Facebook Login for Business > Settings** in the menu on the left.

1. Paste the **OAuth redirect URI** that `dmtrigger init` printed into **Valid OAuth Redirect URIs** and press Enter. It ends
   in `/connect/callback`. The address has to be exactly the same, without an additional `/` at the end.
2. Paste the **Deauthorize callback URL** and the **Data deletion request URL**.
3. Click **Save changes**.

## 8. Add your own account to the app

While the app is in Development mode, only accounts that you add to it can sign in.

1. Open **App roles > Roles**, click **Add people**, choose **Instagram Tester** and enter your Instagram username.
2. Accept the invitation in Instagram, on the website under *Settings > Website permissions > Apps and websites > Tester
   invites*.

You do not need the token that Meta can generate in the dashboard.

## 9. Connect

1. Open the panel at <http://127.0.0.1:8702>. If it runs on a remote server, open a tunnel on your computer first:
   `ssh -L 8702:127.0.0.1:8702 you@your-server`.
2. Sign in with the token from step 5.
3. Open **Settings** and click **Connect Instagram**. Meta opens. Sign in, choose the one Instagram account the bot
   should answer for, leave all permissions on and confirm.
4. You come back to **Settings**, and it shows "Instagram is connected" and your username.

The service starts to work at once, without a restart. The access token is stored on your server only. With the
configuration from step 3 it does not expire.

## 10. Try it

1. Publish a flow with a keyword in the panel.
2. Write a comment with this keyword under one of your posts **from a different Instagram account**. The bot ignores
   comments from the connected account itself.
3. A message with a button should arrive within a few seconds.

Meta's own pages disagree about whether an app in Development mode receives comments from people who have no role in
it. If a comment from a stranger does not arrive but one from an account you added in step 8 does, publish the app:
click **Publish** in the menu on the left. Meta then asks for a privacy policy address, an icon and a category, and it
may ask you to verify your business. You can use [PRIVACY.md](../PRIVACY.md) as the basis for the policy.

If comments arrive but messages and button presses do not, look at the business portfolios. When the app and the Instagram
account belong to different ones, Meta holds messages back from an unpublished app until it has the permission
`ads_management`, although its documentation does not say so. Add this permission to the configuration from step 3 and
connect the account again. You do not have to share an ad account.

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
| `token_refresh_failed` | Only with the older Instagram login. The service tries again every 6 hours. If it stays, click **Connect again**. |
| `token_expiring`, `token_expired`, `token_rejected` | Click **Connect again**. A password change or removing the app in Instagram also ends the access. |
| `token_expiry_unknown` | Only with the older Instagram login: the token was put into `credentials/` by hand. Click **Renew access** once, when the token is at least 24 hours old. |
| `token_file_invalid` | The stored connection is damaged. Click **Connect Instagram** to replace it. |

If the login itself fails, the panel shows "Instagram was not connected" and the reason. The server sends the browser back
with the reason as `connect_error=` in the address:

| Code | What it means |
|---|---|
| `access_denied` | You cancelled the login. |
| `missing_permissions` | One of the three permissions was switched off. |
| `no_account` | You shared no Instagram account with the app. Connect again and choose your professional account. |
| `several_accounts` | You shared several Instagram accounts. Connect again and leave only one, or write its name as `username` into `account.toml`. |
| `account_mismatch` | You signed in to a different account than the one expected here. Sign out of Instagram in this browser. To move to another account, click **Disconnect** first and check `username` in `account.toml`. |
| `previous_account_data` | You signed in to a different account, but the contacts and conversations of the previous one are still stored. Nothing was changed. Click **Erase and connect another account** in Settings, or sign in to the previous account. |
| `meta_error` | Meta refused. Most often the app secret or the configuration ID is wrong. The log has Meta's error number. |
| `meta_unavailable` | The server cannot reach Meta. |

"This login link is not valid any more" means that the link was used twice or is older than 10 minutes. Start again from
the panel. If Instagram itself shows an error about the redirect address, compare it with step 7.

### Two app secrets

This concerns only apps with the older Instagram login. Such an app has an Instagram app secret and a Meta app secret
(**App settings > Basic**), and Meta does not document which of them signs the webhooks. With the Unified login there is
only one, so check that you copied it completely. With the older login, if the panel reports `webhook_bad_signature`, save the second one as
`credentials/meta_app_secret` with the same owner and permissions as the other files there, and restart. The service
then accepts both. With the systemd unit in `deploy/`, also add
`LoadCredential=meta_app_secret:/etc/dmtrigger/secrets/%i/meta_app_secret` in a drop-in.

## Settings in `account.toml`

| Setting | Meaning |
|---|---|
| `login` | `"unified"` for this guide, `"instagram"` for an app with the older Instagram login. Without it, the token is replaced by hand on the server. |
| `app_id` | The App ID. With `"instagram"` it is the Instagram app ID. |
| `config_id` | The configuration ID from step 3. Only with `"unified"`. |
| `public_url` | The public HTTPS address of port 8701. |
| `panel_url` | Where the browser returns to after the login. |
| `username`, `ig_user_id` | Optional. Only this account can be connected. |
| `[panel]` `accounts` | The panels of your other accounts, for the switcher in the menu. See "Several accounts in one panel" below. |
| `dry_run` | `true` records messages as sent without sending them to Instagram. |
| `signature` | `true` adds the line "Answered by DM Trigger" under the first flow message a person gets, once per person. `init` writes `true`; without the line in the file it is off. |
| `track_links` | `true` counts how many people open the links on the buttons of your flows. The button then leads to `<public_url>/r/...`, which sends the person on to your address. Needs `public_url`, and the web server has to pass this path to port 8701 as well. Off by default. See "Counted links" below. |
| `retention_days` | Messages and personal events older than this are removed. Default 365, 0 keeps them. See `PRIVACY.md`. |
| `[limits]` `private_replies_per_hour`, `private_replies_max_per_hour` | Highest number of first messages to commenters per hour (90). With the second setting, up to 750, the number climbs in steps after each full hour without a refusal, and goes one step back for a day when Meta refuses. |
| `[limits]` `messages_per_hour` | Highest number of private messages per hour. First messages to commenters and all other DMs are counted together, and public replies under comments are not counted. 0, the default, switches it off. When it is on, a sixth of the number (at least 1, and nothing when the number is 1) is kept for people who have already pressed a button or written to you, the newest first message to a commenter goes out first, and a rate limit refusal of a message pauses only the messages, so public replies keep going. The bot also reads how full Meta says the quota of the app is: from 70 percent only the people who have pressed or written get messages, from 85 percent nobody does, and every five minutes one message checks again. Meta counts the whole app, so accounts that share one app also share this limit. |
| `[limits]` `dms_per_hour`, `campaign_dms_per_hour` | Highest number of DMs per hour for answers (600) and for broadcasts and sequences (200). 0 means no limit. |
| `[limits]` `hide_comments_per_hour` | Highest number of spam comments hidden per hour (60). 0 means no limit. |
| `[ai]` | The model for the flow step "AI answer". Without this table the step is off. See [ai-answers.md](ai-answers.md). |

### Several accounts in one panel

Every account runs as its own service, with its own `account.toml`, database, ports and keys. If one of them stops, the
others go on. The panels can still know about each other: then the name of the account at the top of the menu becomes a
switcher, and one key opens all of them. This works for every messenger.

The accounts may belong to different Meta apps, or share one:

- **An app for each account.** Go through steps 2 to 9 again for the second account. Its `account.toml` gets the `app_id`,
  `config_id` and app secret of its own app. The accounts then have nothing in common at Meta.
- **One app for several of your accounts.** Meta sends the comments and messages of all accounts of an app to one address, and
  every service here answers for one account only. This needs a router in front of the services, see [router.md](router.md).

1. Set up the second account as a separate service on the same server. It needs its own `name`, `listen_port` and
   `[control]` `port`, for example 8711 and 8712. With Docker, use a second copy of this folder under
   another name, because Docker tells the services apart by the folder, and change the ports in its `compose.yaml` to `127.0.0.1:8711:8701` and `127.0.0.1:8712:8702`; `account.toml` keeps 8701 and 8702 there.
2. Write into every `account.toml` under which address you open this panel in the browser, and add the same list to all
   of them:

   ```toml
   panel_url = "http://127.0.0.1:8702"       # in the second account: "http://127.0.0.1:8712"

   [panel]
   accounts = [
       {name = "Shop", url = "http://127.0.0.1:8702"},
       {name = "Shop in Telegram", url = "http://127.0.0.1:8712"},
   ]
   ```

   If you set up accounts for other people, add the line `add_accounts = true` under `[panel]`. An owner whose key works in
   all accounts then sees "Add an account" in the switcher. It only writes the username down: `GET /api/v1/accounts` lists it
   in `wanted` until you have added the account to this list.

   `panel_url` belongs above the first line in square brackets. An address starts with `https://`. Only an address on
   your own computer, as with an SSH tunnel, may start with `http://`. With a tunnel, open one port per account:
   `ssh -L 8702:127.0.0.1:8702 -L 8712:127.0.0.1:8712 you@your-server`.
3. Create one secret and give the same file to every account. With it the services recognise each other:

   ```sh
   (umask 077 && openssl rand -hex 32 > panel_secret)
   ```

   With Docker, copy it into the folder `credentials/` of every account, with the same owner and permissions as the
   other files there. If other users of the computer can read or change the file, the service does not start and says so.
   With the systemd unit in `deploy/`, copy it to `/etc/dmtrigger/secrets/NAME/panel_secret` of every account, readable by root
   only. `deploy/install.sh` has put an empty file there, which means that nobody comes in from other accounts.
4. Restart all accounts and create a key that works in all of them. The first one is made on the server, in one of the
   accounts, because the owner of a single account must not be able to open the others:

   ```sh
   docker compose exec dmtrigger dmtrigger --socket /run/dmtrigger/admin.sock token create me --scope admin --shared
   ```

   Sign in with this key. The switcher now takes you to the other accounts without asking for a key. For other people you
   can now create such keys in the panel: **Settings > Access keys > Create a key**, the question **In which accounts does it
   work?** It appears only for those who have signed in with such a key themselves. **Chosen accounts** makes a key that opens
   only the accounts you tick and does not show the others.
5. An AI agent reaches all these accounts through one connection. [agents.md](agents.md) describes how to connect it.

Without step 3, or with a key that does not have this mark, the switcher still shows the other accounts, but each one
asks for its own key.

What you should know about such a key:

- In the other account you have the same role as here, and a key for chosen accounts stays limited to them. You stay signed in there for at most 12 hours, and the list of
  keys shows it as "signed in from" with the name of the account you came from. It can be closed there at any time.
- Closing the key also ends what it has opened in the other accounts. Their servers are told directly, at the addresses in
  the list. If one of them does not answer, the panel names it and says until when somebody can stay signed in there. You
  can tell it again from there, or close the sign-in in the list of keys of that account.
- With Docker and addresses that start with `http://127.0.0.1`, the services cannot reach each other, because every
  container has its own 127.0.0.1. The panel then names the other accounts every time, and you close the sign-ins there
  yourself. With `https://` addresses this works.
- Whoever comes from another account can neither create keys there nor close the keys of that account, whatever the role.
- An account lets people in only from the accounts in its own list. Without a list nobody comes in from another account.
- The last owner key of an account cannot be closed in the panel. On the server, `token revoke` closes it.
- Whoever can read `panel_secret` can sign in to every account that has it, as the owner. Use it only for accounts of
  one owner.

If a panel has an address with a path, for example `https://example.com/shop/`, your web server has to remove the path
before it passes the request on, and has to send `/shop` to `/shop/`. With Caddy:

```
example.com {
    redir /shop /shop/
    handle_path /shop/* {
        reverse_proxy 127.0.0.1:8702
    }
}
```

When switching ends at the sign-in page of the other account, look into its log. It says why the sign-in was refused:
usually `panel_secret` is different, or `panel_url` of that account is not the address in the lists. If the accounts run on
different computers, their clocks may differ by half a minute at most.

### Bookings in your calendar

**Settings > Bookings** can create an address like `<public_url>/bookings/feed/....ics` for Google Calendar, Apple Calendar or
Outlook. It needs `public_url`, and the web server has to pass this path to port 8701. The calendar contains times and
titles of services, no people. Whoever has the address can read it, so create a new one if it got into wrong hands.

### Counted links

- Only the link buttons of flows are counted. Code words added with `word add`, broadcasts and sequences keep direct
  links.
- When a person forwards the message, whoever opens the link there counts as the person who got the message.
- A link works for one year after it was sent and only while the bot runs. When `retention_days` is over, the link
  loses its connection to the person. It keeps working until it is a year old and holds no personal data.
- The addresses of messages that were never delivered are removed after a year too.
- Previews and pages that a browser loads in advance do not count, and neither do presses of the same link within
  three seconds.
- The condition **Opened the link** in a flow uses the same count. Without it everybody goes to "Otherwise".

## Apps with the older Instagram login

Apps in which the dashboard still offers **API setup with Instagram login** can keep using it. The guide is the same with
these differences:

- Steps 2 and 3: you need no configuration. On the page **API setup with Instagram login** copy the **Instagram app ID**
  and the **Instagram app secret**. They are not the same as the two values under **App settings > Basic**. The
  permissions are called `instagram_business_basic`, `instagram_business_manage_messages` and
  `instagram_business_manage_comments`.
- Step 4: add `--login instagram` to `dmtrigger init`.
- Step 6: the section **Configure webhooks** is on the same page.
- Step 7: the addresses belong into **Set up Instagram business login > Business login settings** on the same page.
- The access is valid for 60 days. The service renews it by itself when fewer than 20 days are left.

## Accounts that already use a Facebook Login token

They keep working without any change. Their token starts with `EAA`, stays in the credentials directory and is replaced
there. For them **Settings** shows how to replace the token on the server instead of the buttons **Connect Instagram**,
**Renew access** and **Disconnect**. When such an account needs the deauthorize and data deletion addresses,
set `public_url` and enter the same two addresses as in step 7 in the settings of the app. Meta sends the id of the
Facebook user who created the token, so the bot asks Meta once for every token whose it is. The values `app_id` and
`app_secret` must belong to the app that issued the token, otherwise Meta does not answer this question.
