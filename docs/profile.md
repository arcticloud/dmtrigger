# Sign in with an e-mail and open several accounts

If you run DM Trigger for more than one Instagram account, or if other people work in your panels, they can sign in with an
e-mail instead of an access key. A person enters the address, gets a six-digit code in a letter and sees the accounts that
were opened for them. The access keys go on working as before.

The sign-in page is one more small service, called the profile. It knows the people and their accounts. The bots stay
separate, each with its own database, and they answer people on Instagram even when the profile is down.

## What you need

- Accounts that already know each other: [Several accounts in one panel](meta-setup.md#several-accounts-in-one-panel).
  All of them have the same `panel_secret`.
- A domain with HTTPS for the panels. The profile opens at its root, the accounts at paths below it:
  `https://panel.example.com` and `https://panel.example.com/shop`.
- A small address of your own that sends the letter. DM Trigger has no mail server inside. It sends this request, and any
  answer from 200 to 299 means that the letter is on its way:

  ```
  POST <mail_url>
  Authorization: Bearer <mail_key>
  Content-Type: application/json

  {"to": "anna@example.com", "code": "123456", "lang": "en"}
  ```

  `lang` is `en` or `ru`. A short function at your hosting that passes the code on to your mail service is enough.

Keep the accounts of different clients apart. All accounts behind one profile share `panel_secret`, and whoever can read
that file can open every one of them. Use one profile for accounts of one owner or one team.

## Set it up with systemd

The steps are for a server where the accounts were installed with `deploy/install.sh`. Run them as root.

1. Copy the settings and the service:

   ```sh
   install -d -m 0755 /etc/dmtrigger-profile
   install -d -m 0700 /etc/dmtrigger-profile/secrets
   install -m 0644 deploy/profile.toml /etc/dmtrigger-profile/profile.toml
   install -m 0644 deploy/dmtrigger-profile.service /etc/systemd/system/dmtrigger-profile.service
   ```

2. Open `/etc/dmtrigger-profile/profile.toml`. Write your address into `url`, the address that sends letters into `mail_url`, and
   one `[[accounts]]` table for each account.
3. Put two files into `/etc/dmtrigger-profile/secrets/`, readable by root only. `panel_secret` is a copy of the one the accounts have.
   `mail_key` is the key your mail address expects.
4. In the `account.toml` of every account add the profile under `[panel]`, then restart the accounts:

   ```toml
   [panel]
   profile = "https://panel.example.com"
   ```

5. Let the web server pass the root of the domain to port 8745 and the paths to the accounts. With Caddy:

   ```
   panel.example.com {
       redir /shop /shop/
       handle_path /shop/* {
           reverse_proxy 127.0.0.1:8702
       }
       handle {
           reverse_proxy 127.0.0.1:8745
       }
   }
   ```

6. Start the service with `systemctl enable --now dmtrigger-profile` and add yourself as the first owner. The comment in
   `deploy/dmtrigger-profile.service` has the whole command. Run it exactly like that, otherwise the database will belong to root and the
   service will not be able to open it.

Without `mail_url` the codes are written to the log of the service. That is handy for a first try on a test server, but everybody who
can read the log can then sign in.

## Who may do what

| Role | What the person can do |
|---|---|
| `owner` | everything, and gives access to this account to other people |
| `editor` | changes flows and code words, answers people |
| `operator` | answers people in the inbox |
| `viewer` | only looks |

Roles are set for each account, so the same person can be an owner in one and only look at another. In the list of accounts an owner opens
the menu beside the account, enters an e-mail and chooses the role. When access is taken away, the person is also signed out of that
account.

Somebody who has an access key can sign in with an e-mail and add the accounts of that key to their list. Closing the key later
does not take these accounts away: the list of people shows who came with a key, and you end their access there.

"Add an account" writes down the username and nothing more. You still connect the new account yourself.

## Good to know

- A code works for ten minutes, once, and only in the browser where it was asked for. After five wrong tries a new one is needed.
- One person gets at most five letters an hour and ten a day. An address that nobody has added gets no letter, and the page does not say so.
- A sign-in lasts 30 days from the last visit.
- The profile keeps e-mail addresses in its own file `profile.db`. Add it to your backup.
