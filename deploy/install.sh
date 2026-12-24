#!/bin/sh
# Install or update dmtrigger on the server. Run as root from the unpacked release directory:
#   sh deploy/install.sh <account>
# Secrets are NOT copied by this script: /etc/dmtrigger/secrets/<account>/{access_token,app_secret,verify_token}
# must exist (root:root 0600, symlinks to the real files are fine). With login = "unified" or "instagram" the access token comes
# from the panel, so access_token may be empty. panel_secret is optional: with the same one in several accounts, one key
# opens all of them.
# Unpack the release into a folder that only root can change: d=$(mktemp -d /root/dmtrigger-rel.XXXXXX)
# DESTDIR is for tests only: a fake root to install into, without the check of the release folder.
set -eu
export LC_ALL=C                                 # a-z below means only these letters
ACC="${1:?account name}"
case "$ACC" in ''|*[!a-z0-9_-]*) echo "bad account name" >&2; exit 1;; esac
SRC="$(cd -P "$(dirname "$0")/.." && pwd -P)"
ROOT="${DESTDIR:-}"
OWNER=0
if [ -n "$ROOT" ]; then
  OWNER="$(id -u)"
else
  # whoever can change the release, or swap one of the folders above it, would run code as root
  dir="$SRC"
  while :; do
    loose="$(find "$dir" -prune \( ! -user 0 -o -perm /022 \) -print)"
    [ -z "$loose" ] || { echo "$dir can be changed by others: unpack the release where only root can write" >&2; exit 1; }
    [ "$dir" != / ] || break
    dir="$(dirname "$dir")"
  done
fi

install -d -m 0755 "$ROOT/opt/dmtrigger" "$ROOT/opt/dmtrigger/bin"
rm -rf "$ROOT/opt/dmtrigger/src.new" && cp -r "$SRC/src" "$ROOT/opt/dmtrigger/src.new"
find "$ROOT/opt/dmtrigger/src.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$ROOT/opt/dmtrigger/src.old" && { [ -d "$ROOT/opt/dmtrigger/src" ] && mv "$ROOT/opt/dmtrigger/src" "$ROOT/opt/dmtrigger/src.old" || true; }
mv "$ROOT/opt/dmtrigger/src.new" "$ROOT/opt/dmtrigger/src"
chmod -R a+rX,go-w "$ROOT/opt/dmtrigger/src"
# the unit below is the same for all accounts and LoadCredential needs the file, so every account gets one before the unit
# changes; an empty one means that nobody comes in from other accounts
for d in "$ROOT/etc/dmtrigger/secrets/"*; do
  [ ! -d "$d" ] || [ -e "$d/panel_secret" ] || (umask 077 && : > "$d/panel_secret")
done
install -m 0755 "$SRC/deploy/dmtrigger-run" "$ROOT/opt/dmtrigger/bin/dmtrigger-run"
install -m 0644 "$SRC/deploy/dmtrigger@.service" "$ROOT/etc/systemd/system/dmtrigger@.service"
if [ -d "$SRC/webui/dist" ]; then
  rm -rf "$ROOT/opt/dmtrigger/webui.new" && cp -r "$SRC/webui/dist" "$ROOT/opt/dmtrigger/webui.new"
  chmod -R a+rX,go-w "$ROOT/opt/dmtrigger/webui.new"
  rm -rf "$ROOT/opt/dmtrigger/webui" && mv "$ROOT/opt/dmtrigger/webui.new" "$ROOT/opt/dmtrigger/webui"
  echo 'panel copied; to serve it, put this line under [control] in account.toml: static_dir = "/opt/dmtrigger/webui"'
fi

install -d -m 0755 "$ROOT/etc/dmtrigger"
install -m 0644 "$SRC/accounts/$ACC/account.toml" "$ROOT/etc/dmtrigger/$ACC.toml"
if grep -Eq '^[[:space:]]*login[[:space:]]*=[[:space:]]*"(instagram|unified)"' "$ROOT/etc/dmtrigger/$ACC.toml"; then
  FILES="app_secret verify_token"
  # LoadCredential needs the file; an empty one means "not connected yet"
  [ -e "$ROOT/etc/dmtrigger/secrets/$ACC/access_token" ] || (umask 077 && : > "$ROOT/etc/dmtrigger/secrets/$ACC/access_token")
elif grep -Eq '^[[:space:]]*channel[[:space:]]*=[[:space:]]*"(telegram|vk|max)"' "$ROOT/etc/dmtrigger/$ACC.toml"; then
  FILES="access_token verify_token"
  # Telegram, VK and MAX have no app secret, but LoadCredential needs the file
  [ -e "$ROOT/etc/dmtrigger/secrets/$ACC/app_secret" ] || (umask 077 && : > "$ROOT/etc/dmtrigger/secrets/$ACC/app_secret")
elif grep -Eq '^[[:space:]]*channel[[:space:]]*=[[:space:]]*"web"' "$ROOT/etc/dmtrigger/$ACC.toml"; then
  FILES=""
  # the chat on a site has no secrets, but LoadCredential needs the files
  [ -d "$ROOT/etc/dmtrigger/secrets/$ACC" ] || install -d -m 0700 "$ROOT/etc/dmtrigger/secrets/$ACC"
  for f in access_token app_secret verify_token panel_secret; do
    [ -e "$ROOT/etc/dmtrigger/secrets/$ACC/$f" ] || (umask 077 && : > "$ROOT/etc/dmtrigger/secrets/$ACC/$f")
  done
else
  FILES="access_token app_secret verify_token"
fi
loose="$(find -L "$ROOT/etc/dmtrigger/secrets/$ACC" \( -perm /077 -o ! -user "$OWNER" \) -print)"
[ -z "$loose" ] || { echo "only root may read the secrets, run chown root and chmod go= on:" "$loose" >&2; exit 1; }
for f in $FILES; do
  test -s "$ROOT/etc/dmtrigger/secrets/$ACC/$f" || { echo "missing $ROOT/etc/dmtrigger/secrets/$ACC/$f" >&2; exit 1; }
done

systemctl daemon-reload
systemctl enable "dmtrigger@$ACC" >/dev/null
# the code is shared, so every running account gets the new one; start is for an account that was not running
systemctl try-restart 'dmtrigger@*.service'
systemctl start "dmtrigger@$ACC"
sleep 2
systemctl is-active "dmtrigger@$ACC"
