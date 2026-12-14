#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
version=$(cat VERSION)
arch=$(dpkg --print-architecture)
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT HUP INT TERM
app="$stage/usr/lib/harbor-ssh"
install -d "$app" "$stage/DEBIAN" "$stage/usr/bin" dist
cc -std=c11 -Wall -Wextra -Werror -O2 launcher.c -o "$app/harbor-ssh"
ln -s ../lib/harbor-ssh/harbor-ssh "$stage/usr/bin/harbor-ssh"
install -m 0755 run.sh ssh_prompt.py "$app/"
install -m 0644 command_history.py PRIVACY*.md release_key.py dashboard.py protection.py server_usage.py i18n.py messages.py profiles.py themes.py batch_commands.py credentials.py files.py harbor.py remote_editor.py remote_text.py remote_transfer.py snippets.py storage.py style.css transport.py ui.py updater.py VERSION "$app/"
install -Dm644 packaging/io.local.HarborSSH.desktop "$stage/usr/share/applications/io.local.HarborSSH.desktop"
install -Dm644 harbor-ssh.png "$stage/usr/share/icons/hicolor/256x256/apps/harbor-ssh.png"
manuals=$(python3 packaging/check_readmes.py)
for manual in $manuals SECURITY.md PRIVACY*.md manual/images/*/*.png; do
    install -Dm644 "$manual" "$stage/usr/share/doc/harbor-ssh/$manual"
done
cat > "$stage/DEBIAN/control" <<CONTROL
Package: harbor-ssh
Version: $version
Architecture: $arch
Maintainer: CodeHive <mycodehive@users.noreply.github.com>
Depends: python3, python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, gir1.2-gtksource-4, gir1.2-vte-2.91, gir1.2-secret-1, openssh-client, python3-cryptography, python3-paramiko
Description: Harbor SSH and SFTP desktop client
 Includes a tabbed terminal, remote text editor, and desktop keyring integration.
CONTROL
dpkg-deb --root-owner-group --build "$stage" "dist/harbor-ssh_${version}_${arch}.deb"
