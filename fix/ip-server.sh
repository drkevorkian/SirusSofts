#!/bin/bash
# Ubuntu UFW + systemd. No changes by default.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
exec /usr/bin/python3 -I ./ip-install.py "$@"
