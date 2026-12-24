# One Meta app for several customers

DM Trigger runs one instance for each Instagram account. Every instance has its own database, its own port and its own
panel, so a problem with one account does not touch the others. A Meta app, however, has only one webhook address, one
login address, and one address each for its two callbacks. The router is a small program that stands in front of the
instances and passes every request from Meta on to the right one.

You need the router when customers connect their accounts through your Meta app. For that Meta also has to give your app
Advanced Access, see [app-review.md](app-review.md). If you run DM Trigger for one account, you do not need the router.

## What it does

| Request | What happens |
|---|---|
| Webhooks | The router checks Meta's signature and looks up which instance has the account. If one delivery contains events of several accounts, each instance gets only its own part. |
| The login | The login link contains the name of the instance, so the browser comes back to the instance where the login began. The instance itself decides whether the link is valid. |
| Somebody removes the app or asks for their data to be deleted | The router keeps the request on disk and brings it to every instance. An instance that is down is asked again until it accepts. After that the router deletes the request, which contains the id of the person. |
| The status page of a deletion | It shows one status for all instances together. It says "in progress" until every instance has finished. |

The router tells Meta that a webhook has arrived only after the instance has stored it. When an instance is down, Meta
gets an error and delivers the webhook again later.

## Set it up

These steps are for a Linux server with systemd, where the program is already installed in `/opt/dmtrigger`. Run them as root
in the folder of the release.

1. Create the folder and put the two secrets into it. `app_secret` is the **App secret** of your Meta app from
   **App settings > Basic**. You choose `verify_token` yourself, the command with `openssl` creates a random one.

   ```
   install -d -m 0755 /etc/dmtrigger-router
   install -d -m 0700 /etc/dmtrigger-router/credentials
   umask 077
   openssl rand -hex 24 > /etc/dmtrigger-router/credentials/verify_token
   nano /etc/dmtrigger-router/credentials/app_secret
   ```

2. Create `/etc/dmtrigger-router/router.toml` with your own address, the App ID and the configuration ID from step 3 of
   [meta-setup.md](meta-setup.md). The file contains no secrets, and the service has to be able to read it.

   ```toml
   listen_port = 8700
   public_url = "https://bot.example.com"
   app_id = "1234567890123456"
   config_id = "1234567890123457"
   ```

   ```
   chmod 644 /etc/dmtrigger-router/router.toml
   ```

   In an app with the older Instagram login, leave `config_id` out and use the Instagram app ID and the Instagram app
   secret.

3. Start the router:

   ```
   install -m 0644 deploy/dmtrigger-router.service /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now dmtrigger-router
   ```

4. Point your HTTPS server at the router. With Caddy:

   ```
   {
       servers {
           timeouts {
               read_body 5s
           }
       }
   }

   bot.example.com {
       respond /router/* 404
       reverse_proxy 127.0.0.1:8700
   }
   ```

   The public address must lead only to the router and never straight to an instance. The router asks the instances for
   their account ids under the path `/router/`. It signs these questions, and an instance refuses all others, but the
   path has no business on the internet, so keep it closed there.

5. Enter these addresses in the dashboard of your Meta app. [meta-setup.md](meta-setup.md) shows where each one goes.

   | Field | Value |
   |---|---|
   | Webhook callback URL | `https://bot.example.com/webhook` |
   | Verify token | the content of `verify_token` |
   | OAuth redirect URI | `https://bot.example.com/connect/callback` |
   | Deauthorize callback URL | `https://bot.example.com/meta/deauthorize` |
   | Data deletion request URL | `https://bot.example.com/meta/data-deletion` |

When you update DM Trigger, restart the router as well: `systemctl restart dmtrigger-router`.

If you also use the optional credential `meta_app_secret`, put the same file into the folders of the router and of every
instance, and add a `LoadCredential` line for it to both units.

## Add a customer

```
python3 -I /opt/dmtrigger/bin/dmtrigger-run router add anna --config /etc/dmtrigger-router/router.toml --panel-url https://anna.example.com
```

This creates the instance in `/etc/dmtrigger-router/instances/anna`, chooses two free ports for it and adds it to
`router.toml`. Then it prints the commands that start the instance and create the key for its panel. The router notices the
new instance by itself. Start the instance right away, because the router cannot be sure about unknown accounts while one
of its instances does not answer.

`--panel-url` is the address under which the customer opens the panel. After the login the browser goes there.
Your HTTPS server has to pass this address on to the panel port that the command prints, and [SECURITY.md](../SECURITY.md)
explains how to protect a panel that is reachable from the internet. With `--username` only the account with this name can
be connected.

You can also move an instance that already runs behind the router. Set `public_url` in its `account.toml` to the address
of the router, add the line `router_name = "anna"`, use the same `login`, `app_id`, `config_id` and
secret as the router, and restart it. Then add it to `router.toml`:

```toml
[[instance]]
name = "anna"
port = 8711
```

`port` is the `listen_port` of the instance, not the port of its panel. Only Instagram accounts can run behind the router.

## Remove a customer

1. If the customer wants the data deleted, open the panel and choose **Disconnect and delete all data**.
2. Stop the instance: `systemctl disable --now dmtrigger@anna`.
3. Delete its `[[instance]]` block from `router.toml`.
4. Delete the files of the instance:

   ```
   rm /etc/dmtrigger/anna.toml /etc/dmtrigger/secrets/anna
   rm -r /etc/dmtrigger-router/instances/anna /var/lib/private/dmtrigger/anna
   ```

Do not skip the last step. When a deletion request is still waiting for an instance that is no longer in `router.toml`,
the router waits one more day and then counts the instance as finished, because it expects its data to be gone.

## Good to know

- The router reads `router.toml` again when the file changes, and also after `systemctl reload dmtrigger-router`. This applies
  to the list of instances. Other settings need a restart. If the file has a mistake, the router writes it to the log and
  keeps the instances it had.
- If the same Instagram account is connected in two instances, neither of them gets its webhooks. The log names both
  instances. Disconnect the account in one of them.
- A webhook for an account that no instance knows is dropped. If an instance does not answer at that moment, Meta gets an
  error instead and delivers again, because the account may belong to that instance.
- The router passes on only the requests in the table above. Counted links (`track_links`), payment notifications and the
  booking calendar need a public address of their own and do not work under the address of the router.
- `https://bot.example.com/health` answers `ok` while the router runs. It does not say whether the instances run.
