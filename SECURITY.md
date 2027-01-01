# Security

## How to report a problem

Open the **Security** tab of this repository on GitHub and choose **Report a vulnerability**, or go straight to
[the private form](../../security/advisories/new). Only the maintainers can read the report. Please do not open a public
issue for a problem that could be used against running servers.

Write which version or commit you used, what an attacker can do, and how to repeat it. A failing test or a short script
helps most. Test on your own server with your own Instagram account, and remove tokens, message texts and other people's
ids from the report.

We publish the fix together with an advisory and name you in it if you want that.

## Supported versions

| Version | Security fixes |
|---|---|
| The latest release and the `main` branch | Yes |
| Older releases | No, please update |

## What DM Trigger defends against

DM Trigger has two network listeners. Port 8701 receives webhooks and callbacks from Meta and is reachable from the internet.
Port 8702 serves the panel and its API and is meant for the operator.

| Who | What they may do | What DM Trigger does about the rest |
|---|---|---|
| Anybody on the internet | Reach port 8701 through the HTTPS proxy | A webhook or a form without a valid Meta signature is rejected before its content is parsed. Request size, header time and the number of connections are limited. |
| A customer whose instance runs behind the router | Use their own panel and their own account | Each instance has its own database, and the router gives it only the events of its own account. If two instances have the same account, neither gets its events. |
| A person who writes or comments on Instagram | Send any text and tap buttons | A button works only for the person who received it. One person can start at most 30 automatic flow runs an hour, and a flow stops after 20 messages without an answer. STOP and a human takeover are checked again right before each message. |
| A website open in the operator's browser | Nothing | The API needs a bearer token and does not use cookies. Other origins are refused unless they are listed in the settings, and the panel cannot be put into a frame. |
| Somebody with an API token | What the scope of the token allows: `read`, `operator`, `write` or `admin` | Tokens are stored as hashes and can be revoked one by one. |
| Somebody with a key that works in all accounts | The same role in every account that has the same `panel_secret` and lists this one | The key itself never leaves its account. The browser carries a signed ticket, which works once, within a minute and for one address. It becomes a key that ends after 12 hours and cannot create other keys. Closing the first key ends it at once in every account that answers; the panel names the others. The owner of a single account cannot create a key for all of them. |
| The author of a flow | Send messages, and make HTTPS requests to the hosts in `http_hosts` | Every other host is refused, and so are private addresses and redirects. |
| A service that receives events | The events and the personal data that the owner chose for its address, for as long as the address exists | Only a key with the scope `admin` can add, change or delete an address. The owner gets the alert `event_hook_changed` when an address is added, or when its destination or its personal data changes. Closing a key does not delete the addresses that were added with it. Private addresses and redirects are refused, and every request is signed. |

The router ([docs/router.md](docs/router.md)) is an optional third listener, for one Meta app with several customers. It
takes the place of port 8701 on the internet, listens only on `127.0.0.1` and passes requests only to instances on the
same computer. It checks Meta's signature before it reads a request, and the instance checks it again. The instances
tell it their account ids only when the question is signed with the app secret, is less than a minute old and has not been
used before. It does not store webhooks or tokens. A deletion request contains the id of a person, so the router deletes
it as soon as every instance has accepted it. All instances share the app secret: whoever controls the server account of
one instance can forge requests to the others, so give customers a key for their panel and never access to the server.

These parties are trusted completely:

- root and the user that runs the service, because they can read the database and the credentials;
- root and the service user on the admin socket, because they can create an `admin` token without a password;
- Meta, and your HTTPS proxy, which sees all requests in clear text.

The database is not encrypted. [PRIVACY.md](PRIVACY.md) lists what it contains.

## How to run it safely

1. **Put an HTTPS proxy in front of port 8701.** Both ports listen on `127.0.0.1` by default. Keep that setting and let
   Caddy, nginx or a similar server handle TLS. [docs/meta-setup.md](docs/meta-setup.md) has a working Caddy example.
2. **Keep the panel off the public internet.** Open it through an SSH tunnel and then visit <http://127.0.0.1:8702>:

   ```
   ssh -L 8702:127.0.0.1:8702 you@your-server
   ```

   A VPN such as WireGuard or Tailscale works as well. If the panel must have a public address, serve it over HTTPS and
   add a login of its own in the proxy, for example Authelia, Cloudflare Access or client certificates. HTTP basic
   authentication does not work here, because the panel already uses the `Authorization` header for its token.
3. **Give every program its own token with the smallest scope.** A dashboard needs `read`. Revoke tokens that nobody
   uses. The panel keeps its token in the browser tab until the tab is closed, so do not sign in on a shared computer.
4. **Protect the credentials.** `credentials/` and the state directory should be readable only by the user of the
   service. `dmtrigger init` and the systemd unit set this up. Never commit these files. If the app secret leaks, reset it in
   the Meta dashboard, because whoever has it can forge webhooks and deletion requests.
5. **Treat the admin socket like the root password of DM Trigger.** Root and the user of the service have full control over it
   and can create `admin` tokens. This is intended, because the first token has to come from somewhere. On systemd the
   socket is also open to the group in `DMTRIGGER_ADMIN_GROUP`, which may only read the status and recent flows, and add,
   list, enable or disable code words. A code word sends messages from your account, so add only people and programs
   that you trust with that, or remove that line from the unit if you do not need the group.
6. **Keep `http_hosts` short** and list only servers that you control or trust.
7. **Use the supplied Docker or systemd files.** They run DM Trigger without root, with a read-only file system and with limits
   for memory and processes.
8. **Encrypt backups and update regularly.** A backup contains private conversations and the access token.
