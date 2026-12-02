#!/bin/sh
set -eu
app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
deps="$app_dir/lib/usr/lib/python3/dist-packages"
if ! /usr/bin/python3 -c 'import paramiko' 2>/dev/null; then
    export PYTHONPATH="$deps${PYTHONPATH:+:$PYTHONPATH}"
fi
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 "$app_dir/harbor.py" "$@"
