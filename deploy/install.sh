#!/bin/sh
# Install or update dmtrigger on the server. Run as root from the unpacked release directory:
#   sh deploy/install.sh <account>
# Secrets are NOT copied by this script: /etc/dmtrigger/secrets/<account>/{access_token,app_secret,verify_token}
# must exist (root:root 0600, symlinks to the real files are fine). With login = "instagram" the access token comes
# from the panel, so access_token may be empty.
set -eu
ACC="${1:?account name}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

install -d -m 0755 /opt/dmtrigger /opt/dmtrigger/bin
rm -rf /opt/dmtrigger/src.new && cp -r "$SRC/src" /opt/dmtrigger/src.new
find /opt/dmtrigger/src.new -name __pycache__ -prune -exec rm -rf {} +
rm -rf /opt/dmtrigger/src.old && { [ -d /opt/dmtrigger/src ] && mv /opt/dmtrigger/src /opt/dmtrigger/src.old || true; }
mv /opt/dmtrigger/src.new /opt/dmtrigger/src
chmod -R a+rX,go-w /opt/dmtrigger/src
install -m 0755 "$SRC/deploy/dmtrigger-run" /opt/dmtrigger/bin/dmtrigger-run
install -m 0644 "$SRC/deploy/dmtrigger@.service" /etc/systemd/system/dmtrigger@.service

install -d -m 0755 /etc/dmtrigger
install -m 0644 "$SRC/accounts/$ACC/account.toml" "/etc/dmtrigger/$ACC.toml"
if grep -Eq '^[[:space:]]*login[[:space:]]*=[[:space:]]*"instagram"' "/etc/dmtrigger/$ACC.toml"; then
  FILES="app_secret verify_token"
  # LoadCredential needs the file; an empty one means "not connected yet"
  [ -e "/etc/dmtrigger/secrets/$ACC/access_token" ] || (umask 077 && : > "/etc/dmtrigger/secrets/$ACC/access_token")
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
