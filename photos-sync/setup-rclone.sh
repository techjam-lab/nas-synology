#!/usr/bin/env bash
# setup-rclone.sh - make the two rclone sign-ins photosync needs: "gphotos" (Google Photos) and
# "gdrive" (Google Drive, full access, to read and delete Takeout exports).
#
# Run it on a computer with a web browser and rclone 1.70 or newer:
#   ./setup-rclone.sh [path/to/rclone.conf]        (default: ./config/rclone.conf)
#   RCLONE=/path/to/rclone ./setup-rclone.sh ...   (to use a particular rclone)
#
# It asks for the OAuth client ID and secret of your own Google Cloud project (Desktop app
# client), writes them into rclone.conf (never on a command line), then opens the browser twice
# for you to sign in and allow access. rclone.conf then holds the sign-in tokens: keep it private.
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
[[ $client_id == *.apps.googleusercontent.com ]] || die "that does not look like a Google OAuth client ID"
[[ -n $client_secret ]] || die "no client secret given"

umask 077
mkdir -p "$(dirname -- "$conf")"
cat >>"$conf" <<EOF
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
chmod 600 "$conf" 2>/dev/null || true

for remote in gphotos gdrive; do
  echo
  echo "== Sign in for '$remote': answer Y to 'Use web browser', then sign in and allow access =="
  "$rclone" config reconnect "$remote:" --config "$conf"
done

echo
echo "== Checks =="
"$rclone" lsd gdrive: --config "$conf" --max-depth 1 && echo "gdrive: OK"
"$rclone" lsd gphotos:album --config "$conf" >/dev/null && echo "gphotos: OK (albums made by this app are listed only after uploads)"
echo "Done: $conf"
