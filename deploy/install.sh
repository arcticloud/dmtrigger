#!/bin/sh
# Install or update dmtrigger on the server. Run as root from the unpacked release directory:
#   sh deploy/install.sh <account>
# Secrets are NOT copied by this script: /etc/dmtrigger/secrets/<account>/{access_token,app_secret,verify_token}
# must exist (root:root 0600, symlinks to the real files are fine). With login = "instagram" the access token comes
# from the panel, so access_token may be empty. panel_secret is optional: with the same one in several accounts, one key
# opens all of them.
set -eu
ACC="${1:?account name}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

install -d -m 0755 /opt/dmtrigger /opt/dmtrigger/bin
rm -rf /opt/dmtrigger/src.new && cp -r "$SRC/src" /opt/dmtrigger/src.new
find /opt/dmtrigger/src.new -name __pycache__ -prune -exec rm -rf {} +
rm -rf /opt/dmtrigger/src.old && { [ -d /opt/dmtrigger/src ] && mv /opt/dmtrigger/src /opt/dmtrigger/src.old || true; }
mv /opt/dmtrigger/src.new /opt/dmtrigger/src
chmod -R a+rX,go-w /opt/dmtrigger/src
# the unit below is the same for all accounts and LoadCredential needs the file, so every account gets one before the unit
# changes; an empty one means that nobody comes in from other accounts
for d in /etc/dmtrigger/secrets/*; do
  [ ! -d "$d" ] || [ -e "$d/panel_secret" ] || (umask 077 && : > "$d/panel_secret")
done
install -m 0755 "$SRC/deploy/dmtrigger-run" /opt/dmtrigger/bin/dmtrigger-run
install -m 0644 "$SRC/deploy/dmtrigger@.service" /etc/systemd/system/dmtrigger@.service

install -d -m 0755 /etc/dmtrigger
install -m 0644 "$SRC/accounts/$ACC/account.toml" "/etc/dmtrigger/$ACC.toml"
if grep -Eq '^[[:space:]]*login[[:space:]]*=[[:space:]]*"instagram"' "/etc/dmtrigger/$ACC.toml"; then
  FILES="app_secret verify_token"
  # LoadCredential needs the file; an empty one means "not connected yet"
  [ -e "/etc/dmtrigger/secrets/$ACC/access_token" ] || (umask 077 && : > "/etc/dmtrigger/secrets/$ACC/access_token")
elif grep -Eq '^[[:space:]]*channel[[:space:]]*=[[:space:]]*"(telegram|vk|max)"' "/etc/dmtrigger/$ACC.toml"; then
  FILES="access_token verify_token"
  # Telegram, VK and MAX have no app secret, but LoadCredential needs the file
  [ -e "/etc/dmtrigger/secrets/$ACC/app_secret" ] || (umask 077 && : > "/etc/dmtrigger/secrets/$ACC/app_secret")
elif grep -Eq '^[[:space:]]*channel[[:space:]]*=[[:space:]]*"web"' "/etc/dmtrigger/$ACC.toml"; then
  FILES=""
  # the chat on a site has no secrets, but LoadCredential needs the files
  [ -d "/etc/dmtrigger/secrets/$ACC" ] || install -d -m 0700 "/etc/dmtrigger/secrets/$ACC"
  for f in access_token app_secret verify_token panel_secret; do
    [ -e "/etc/dmtrigger/secrets/$ACC/$f" ] || (umask 077 && : > "/etc/dmtrigger/secrets/$ACC/$f")
  done
else
  FILES="access_token app_secret verify_token"
fi
for f in $FILES; do
  test -s "/etc/dmtrigger/secrets/$ACC/$f" || { echo "missing /etc/dmtrigger/secrets/$ACC/$f" >&2; exit 1; }
done

systemctl daemon-reload
systemctl enable "dmtrigger@$ACC" >/dev/null
systemctl restart "dmtrigger@$ACC"
sleep 2
systemctl is-active "dmtrigger@$ACC"
