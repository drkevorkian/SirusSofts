#!/bin/sh
set -eu
# The server, not the caller, determines the address. No client command is evaluated.
[ "${SSH_ORIGINAL_COMMAND:-}" = refresh ] || exit 1
set -f
set -- ${SSH_CONNECTION:-}
[ "$#" -eq 4 ] || exit 1
printf '%s\n' "$1" | /usr/bin/sudo -n /usr/local/sbin/sirus-ip-apply
