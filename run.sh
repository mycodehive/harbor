#!/bin/sh
set -eu
app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# When updating an older per-user copy through the Debian installer, keep
# existing desktop shortcuts working by starting the newer system package.
if [ "$app_dir" != /usr/lib/harbor-ssh ] && [ -x /usr/bin/harbor-ssh ] &&
    [ -r /usr/lib/harbor-ssh/VERSION ] && [ -r "$app_dir/VERSION" ] &&
    /usr/bin/dpkg --compare-versions "$(cat /usr/lib/harbor-ssh/VERSION)" gt "$(cat "$app_dir/VERSION")"; then
    exec /usr/bin/harbor-ssh "$@"
fi
deps="$app_dir/lib/usr/lib/python3/dist-packages"
if ! /usr/bin/python3 -c 'import paramiko' 2>/dev/null; then
    export PYTHONPATH="$deps${PYTHONPATH:+:$PYTHONPATH}"
fi
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 "$app_dir/harbor.py" "$@"
