#!/bin/bash
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
exec /usr/bin/python3 -IB "$(dirname "$(readlink -f "$0")")/main.py" "$@"
