#!/usr/bin/env bash
# setup-rclone.sh - make the two rclone sign-ins photosync needs: "gphotos" (Google Photos) and
# "gdrive" (Google Drive, full access, to read and delete Takeout exports).
#
# Run it on a computer with a web browser and rclone 1.70 or newer:
#   ./setup-rclone.sh [path/to/rclone.conf]        (default: ./config/rclone.conf)
#   RCLONE=/path/to/rclone ./setup-rclone.sh ...   (to use a particular rclone)
#
# It asks for the OAuth client ID and secret of your own Google Cloud project (Desktop app
# client), writes them into a temporary rclone.conf (never on a command line), then opens the
# browser twice for you to sign in and allow access. Only when both sign-ins and checks work is
# the file moved into place, so after an error you can simply run the script again.
# rclone.conf then holds the sign-in tokens: keep it private.
set -euo pipefail

conf=${1:-./config/rclone.conf}
rclone=${RCLONE:-rclone}

die() { printf 'setup-rclone: %s\n' "$*" >&2; exit 1; }

command -v "$rclone" >/dev/null || die "rclone not found (set RCLONE=/path/to/rclone)"
version=$("$rclone" version | awk 'NR == 1 { sub(/^v/, "", $2); print $2 }')
IFS=. read -r major minor _ <<<"${version%%-*}"
((major > 1 || (major == 1 && minor >= 70))) || die "rclone $version is too old; 1.70 or newer is needed"

if [[ -s $conf ]] && grep -qE '^\[(gphotos|gdrive)\]' "$conf"; then
  die "$conf already has a gphotos or gdrive remote; use '$rclone config reconnect <remote>: --config $conf' to sign in again"
fi

read -rp "OAuth client ID: " client_id
read -rsp "OAuth client secret (not shown): " client_secret
echo
# Pasted values often carry spaces or a stray line end.
client_id=$(tr -d '[:space:]' <<<"$client_id")
client_secret=$(tr -d '[:space:]' <<<"$client_secret")
[[ $client_id == *.apps.googleusercontent.com ]] || die "that does not look like a Google OAuth client ID"
[[ -n $client_secret ]] || die "no client secret given"

umask 077
mkdir -p "$(dirname -- "$conf")"
# Work in a private local folder: deleting files on a NAS share can leave copies (with tokens) in
# its recycle bin.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tmp=$work/rclone.conf
cat >"$tmp" <<EOF
[gphotos]
type = google photos
client_id = $client_id
client_secret = $client_secret
read_only = false

[gdrive]
type = drive
client_id = $client_id
client_secret = $client_secret
scope = drive

EOF

fail() { die "$1. Nothing was saved; check the client ID and secret, then run the script again."; }

for remote in gphotos gdrive; do
  echo
  echo "== Sign in for '$remote': answer Y to 'Use web browser', then sign in and allow access =="
  "$rclone" config reconnect "$remote:" --config "$tmp" || fail "the $remote sign-in failed"
done

echo
echo "== Checks =="
"$rclone" lsd gdrive: --config "$tmp" --max-depth 1 >/dev/null || fail "gdrive does not answer"
echo "gdrive: OK"
"$rclone" lsd gphotos:album --config "$tmp" >/dev/null || fail "gphotos does not answer"
echo "gphotos: OK"

if [[ -s $conf ]]; then
  cat "$tmp" >>"$conf"
else
  cp "$tmp" "$conf"
fi
chmod 600 "$conf" 2>/dev/null || true
echo "Done: $conf"
