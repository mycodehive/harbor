# Harbor SSH

**English** · [한국어](README.ko.md) · [日本語](README.ja.md)

Harbor SSH is a desktop SSH and SFTP client for Linux Mint and Windows. Organize servers into groups, run commands across open terminals, and edit remote files directly from a session.

## Server dashboard

Click CPU / RAM / DISK above a terminal to open its dashboard. Choose 1, 5 or 15 minutes, pause the view, or switch process ranking between CPU and resident memory. Samples refresh about every three seconds. Extra counters are collected only while the dashboard is open. Linux servers provide per-core and disk I/O data. macOS servers provide a subset. A dash means no sample is available. Locking uses the startup screen and hides the dashboard until you unlock.

## Security · v0.1.9

Set an app password to encrypt hosts and snippets. Without one, the vault relies on file permissions. Existing vaults remain readable. New or changed passwords use stronger scrypt settings that require v0.1.9 or later. Export an encrypted backup before downgrading.

Under **HARBOR / SSH → Auto-lock and clipboard**, change the default five-minute idle lock (requires a password) and 30-second clipboard timer. Zero disables a timer. Locking hides the workspace while sessions and edits remain in memory. Clipboard manager history is unaffected.

Key permission repair sets mode 0600 on Linux or a current-user-only Windows ACL. **Trusted servers** lists fingerprints. Removing trust applies to future connections. Verify the fingerprint with the server administrator before accepting it again.

## Workspace · v0.1.8

Press Ctrl+K, type a saved host and press Enter for the first match. Drag tabs or right-click to duplicate, reconnect, close or close others. Ctrl+Shift+F searches terminal output (Linux scrollback or the Windows results window). Command history starts reverse search in compatible shells at the prompt (Ctrl+R). SSH keepalives run every 30 seconds. After a lost connection, Harbor retries after 3, 6 and 12 seconds. A new shell does not restore running commands. In Remote files select a file or folder and use the arrow buttons between the local and remote directories. Existing entries and symbolic links stop the copy.

## Install v0.1.9

Download the package for your system from [GitHub Releases](https://github.com/mycodehive/harbor/releases/tag/v0.1.9). The release includes SHA256SUMS for both downloads.

- **Linux Mint 22.x or Ubuntu 24.04, x86-64** — In the download directory, run `sudo apt install ./harbor-ssh_0.1.9_amd64.deb`. Open **Harbor SSH** from the applications menu.
- **Windows 10 or 11, x64** — Extract the entire `harbor-ssh-0.1.9-windows-x64.zip` archive. Run `Harbor-SSH.exe` with its accompanying files in place. The executable is unsigned.

**Switch to English** by opening **HARBOR / SSH → 언어 / Language → English**. The first launch uses Korean. Changing the language keeps your connections open and takes effect immediately. Harbor remembers your choice. Host names, groups, snippets and server output stay as entered. System dialogs may use the OS language.

Use **Theme** to choose Clear Bay, Fresh Leaves, Sand or Evening Harbor. The choice applies to open terminals and persists across launches.

## Connect to a server

1. Choose **Add host**. Enter a name, server address, port and username. Choose password authentication or select a private key file.
2. Enter a password to save it in the Linux keyring or Windows Credential Manager for SSH and SFTP. Leave it blank on a new host to be prompted when connecting. When editing the same login, a blank field keeps the saved password. Use **Remove saved password** to delete it. Key passphrases are never saved.
3. Click a host once to select it. Choose **Connect via SSH** or **Open SFTP** on Home. Double-click to start SSH directly. Verify the host key fingerprint with the server administrator before accepting it. SSH and SFTP share trusted keys. If the key changes, verify the change before removing only that host’s old entry from `known_hosts`.

Use **Manage groups** to separate personal and work servers. Deleting a group moves its hosts to **Ungrouped**. Search by host name, address or group. Right-click a host to edit, duplicate, favorite or connect to it.

## Work in terminals

Opening or selecting an SSH tab puts the cursor in the terminal. Tab names show up to 12 characters, including the ellipsis. The full host name appears above the terminal.

Below the host name, **CPU**, **RAM** and **DISK** show server-wide usage every three seconds on Linux and macOS hosts. CPU covers all cores and needs two samples. Disk usage combines local filesystems by capacity. A dash means the reading is unavailable. Each tab runs read-only queries on a separate channel of the same SSH connection.

- Click a **Snippet** to insert it into the active SSH terminal. Press Enter to run it. With no active terminal, Harbor copies the command to the clipboard.
- **Run on all tabs** sends a command to the current shell in every connected SSH tab. Check that each shell is at an empty prompt before submitting. Output stays in each tab. Sending just `clear` clears each display and moves the prompt to the first line.
- Hold **Left Ctrl** and scroll to change the font size. New sessions inherit the last size. Right-click for clipboard and zoom commands. Use Ctrl+Shift+C and Ctrl+Shift+V to copy and paste.

## Transfer and edit files

Open **Remote files** in an SSH tab or start SFTP from Home. Upload or download individual files. Right-click an item, choose **Copy** or **Move**, then **Paste** in the destination folder. Remote copies can include directories. Existing names are not overwritten. **Copy path** copies the absolute remote path.

Double-click a text file to edit it. Use Ctrl+F to find text and Ctrl+S to save. The editor accepts UTF-8 or UTF-16 with a BOM up to 4 MiB. It stops if the original changes. Saving requires write access to the folder and server support for the OpenSSH atomic rename extension.

**Platform differences** — Windows opens a separate SFTP window. Linux has a collapsible file panel, per-host folder restoration, line numbers and Ctrl+H for replacement. Linux also provides Quick connect, Ctrl+Shift+F terminal search, and local port forwarding. Enter one rule per line, such as `8888:localhost:80`.

## Move connections between computers

1. Choose **HARBOR / SSH → Export connections**. Enter a separate password of at least eight characters twice. **Include saved server passwords** is off by default.
2. Save the encrypted `.harbor` file. It contains hosts, groups, favorites and any saved forwarding rules and last folders. It excludes private keys and their paths, the app password, snippets and trusted host keys. A lost export password cannot be recovered.
3. On either platform, select **Import connections**, open the file, enter its password and review the counts. Harbor skips entries with the same group, name, address, port, username and authentication method.
4. Included passwords go into the destination system’s credential store. Reselect private keys in **Edit host**. Check forwarding rules and verify server fingerprints on the new computer.

## Local data and updates

Set an app password of at least eight characters under **Security** on Linux or **App password** on Windows to encrypt saved hosts and snippets. Losing that password prevents recovery. **Lock** keeps open sessions connected.

Linux stores data under `~/.local/share/harbor-ssh` or `$XDG_DATA_HOME/harbor-ssh`. Windows uses `%LOCALAPPDATA%\HarborSSH`. Close the app before backing up `vault.json` and `known_hosts`. Keep private keys and system credentials separately.

Harbor checks GitHub for stable releases at startup and every four hours while running. Choose **Update** in the notification or **HARBOR / SSH → Install update**. Linux opens the package installer. Windows verifies the ZIP and installs it for the current user. Allow OS notifications for the notification button. Restart after installation to use the new version.

## Build from source

On Linux, install the dependencies listed in `packaging/build-linux.sh`, then run `./run.sh` or build the Debian package with `./packaging/build-linux.sh`. On Windows, use Python 3.12 x64 and run `.\packaging\build-windows.ps1` in PowerShell. Both builds write to `dist/` and include the guides for every supported language.
