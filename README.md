# Harbor SSH

**English** · [한국어](manual/README.ko.md) · [日本語](manual/README.ja.md)

Harbor SSH brings SSH terminals, SFTP file transfers and live server monitoring into one desktop workspace for Linux Mint and Windows. Save a host once, then open its shell, files or dashboard from the same connection profile.

[Install](#guide-1) · [App menu](#guide-2) · [Hosts](#guide-3) · [Terminal](#guide-4) · [Commands](#guide-5) · [Dashboard](#guide-6) · [Files](#guide-7) · [Security](#guide-8) · [Backup](#guide-9) · [Updates](#guide-10) · [Help](#guide-11)

![Home with Atlas Web selected](manual/images/en/home.png)

> Preview guide for v0.1.11. Earlier releases may lack some features. Screenshots use Linux Mint with example hosts, metrics and update prompts. Windows layouts may differ.

<a id="guide-1"></a>

## 1. Install

Use the package matching your system from [Releases](https://github.com/mycodehive/harbor/releases). The filenames below use v0.1.11 as an example.

- **Linux Mint 22.x or Ubuntu 24.04, x86-64** — In the download directory, run `sudo apt install ./harbor-ssh_0.1.11_amd64.deb`. Open **Harbor SSH** from the applications menu.
- **Windows 10 or 11, x64** — Extract the entire `harbor-ssh-0.1.11-windows-x64.zip` archive. Run `Harbor-SSH.exe` with its accompanying files in place. The executable is unsigned.

From 0.1.10, Linux and Windows require an Ed25519 signature on SHA256SUMS and verify the package digest. For installation from older versions, download SHA256SUMS and SHA256SUMS.sig alongside the package and follow the [verification guide](SECURITY.md).

<a id="guide-2"></a>

## 2. App menu

Click **HARBOR / SSH** at the upper left. **Manual** opens the guide for the current language in your browser.

![Application menu](manual/images/en/menu.png)

### Language and theme

**Switch to English** by opening **HARBOR / SSH → 언어 / Language → English**. The first launch uses Korean. Changing the language keeps your connections open and takes effect immediately. Harbor remembers your choice. Host names, groups, snippets and server output stay as entered. System dialogs may use the OS language.

![Language picker](manual/images/en/language.png)

Use **Theme** to choose Clear Bay, Fresh Leaves, Sand or Evening Harbor. The choice applies to open terminals and persists across launches.

![Theme picker](manual/images/en/theme.png)

<a id="guide-3"></a>

## 3. Hosts

### Add your first host

1. Choose **Add host**. Enter a name, server address, port and username. Choose password authentication or select a private key file.
2. Enter a password to save it in the Linux keyring or Windows Credential Manager for SSH and SFTP. Leave it blank on a new host to be prompted when connecting. When editing the same login, a blank field keeps the saved password. Use **Remove saved password** to delete it. Key passphrases are never saved.
3. Click a host once to select it. Choose **Connect via SSH** or **Open SFTP** on Home. Double-click to start SSH directly. Verify the host key fingerprint with the server administrator before accepting it. SSH and SFTP share trusted keys. If the key changes, verify the change before removing only that host’s old entry from `known_hosts`.

![Host settings and authentication](manual/images/en/host.png)

Linux local forwarding example: enter `8888:localhost:80` on one line. During the SSH session, open `http://localhost:8888` on your computer to reach port 80 on the server.

### Groups and favorites

Use **Manage groups** to separate personal and work servers. Deleting a group moves its hosts to **Ungrouped**. Search by host name, address or group. Right-click a host to edit, duplicate, favorite or connect to it.

![Manage groups](manual/images/en/groups.png)

![Host context menu](manual/images/en/host-menu.png)

### Quick connect

Press Ctrl+K, type a saved host name or address, then press Enter for the first match. On Linux, use **Quick connect** for a one-time SSH session without saving the host.

![Temporary SSH connection](manual/images/en/quick.png)

<a id="guide-4"></a>

## 4. Terminal

Opening or selecting an SSH tab puts the cursor in the terminal. Tab names show up to 12 characters, including the ellipsis. The full host name appears above the terminal.

![Connected terminal](manual/images/en/terminal.png)

Drag tabs to rearrange them. Right-click to duplicate, reconnect, close or close others. Keepalive runs every 30 seconds. After a dropped connection Harbor retries after 3, 6 and 12 seconds. A new shell does not resume running commands.

![Tab actions](manual/images/en/tab-menu.png)

Right-click the terminal to copy, paste or change font size. Use Left Ctrl + wheel to zoom. Copy with Ctrl+Shift+C and paste with Ctrl+Shift+V.

![Terminal context menu](manual/images/en/terminal-menu.png)

Use **Ctrl+Shift+F** to find output. Linux selects the match in the terminal. Windows opens a results window.

![Search terminal output](manual/images/en/search.png)

<a id="guide-5"></a>

## 5. Commands

### Command history

Open Command history or press Ctrl+Shift+H. Filter by text or favorites, copy, delete, or save a snippet. Double-click to insert into the original tab without running. Use an empty prompt. Ctrl+R still searches shell history.

![Search history and reuse commands](manual/images/en/history.png)

Harbor keeps up to 500 distinct commands per host in memory by default. It uses visible single-line prompts after Enter and single-line broadcast commands. Custom prompts or wrapped lines may be missed. It does not import server history. Sensitive patterns are filtered but detection is incomplete. Choose Off to clear and disable history, or set an app password and choose encrypted retention for 1, 7, 30 or 90 days on saved hosts. Clearing Harbor history leaves server history and saved snippets intact.

### Snippets

Choose **Snippets → Add**, enter a name and command, then save. Try `df -h` to check disk space.

![Snippet editor](manual/images/en/snippet.png)

- Click a **Snippet** to insert it into the active SSH terminal. Press Enter to run it. With no active terminal, Harbor copies the command to the clipboard.

![Snippet sidebar](manual/images/en/snippets.png)

### Run on all tabs

- **Run on all tabs** sends a command to the current shell in every connected SSH tab. Check that each shell is at an empty prompt before submitting. Output stays in each tab. Sending just `clear` clears each display and moves the prompt to the first line.

![Broadcast command](manual/images/en/batch.png)

<a id="guide-6"></a>

## 6. Dashboard

Click CPU / RAM / DISK above a terminal to open its dashboard. Choose 1, 5 or 15 minutes, pause the view, or switch process ranking between CPU and resident memory. Samples refresh about every three seconds. Extra counters are collected only while the dashboard is open. Linux servers provide per-core and disk I/O data. macOS servers provide a subset. A dash means no sample is available. Locking uses the startup screen and hides the dashboard until you unlock.

![Live resource charts and processes](manual/images/en/dashboard.png)

<a id="guide-7"></a>

## 7. Files

### Transfer files and folders

Open **Remote files** or **SFTP**. Linux shows a collapsible panel with the last remote folder. Windows opens a separate window. Open the destination first, select a file or folder in the opposite pane and click **Upload →** or **← Download**. Transfers stop on name conflicts or symbolic links.

![Local and remote panes](manual/images/en/files.png)

Right-click a remote item and choose **Copy** or **Move**. Right-click the destination folder and choose **Paste**. **Copy path** places the absolute path on the clipboard.

![Remote file operations](manual/images/en/file-menu.png)

### Edit remote text

Double-click a text file to edit it. Use Ctrl+F to find text and Ctrl+S to save. The editor accepts UTF-8 or UTF-16 with a BOM up to 4 MiB. It stops if the original changes. Saving requires write access to the folder and server support for the OpenSSH atomic rename extension.

The Linux editor also shows line numbers and supports Ctrl+H for replacement.

![Find and replace in the Linux editor](manual/images/en/editor.png)

<a id="guide-8"></a>

## 8. Security

### App password and lock

Set an app password of at least eight characters under **Security** on Linux or **App password** on Windows to encrypt saved hosts and snippets. Losing that password prevents recovery. **Lock** keeps open sessions connected.

![Set app password](manual/images/en/security.png)

Set an app password to encrypt hosts and snippets. Without one, the vault relies on file permissions. Existing vaults remain readable. New or changed passwords use stronger scrypt settings that require v0.1.9 or later. Export an encrypted backup before downgrading.

![Unlock the workspace](manual/images/en/lock.png)

Under **HARBOR / SSH → Auto-lock and clipboard**, change the default five-minute idle lock (requires a password) and 30-second clipboard timer. Zero disables a timer. Locking hides the workspace while sessions and edits remain in memory. Clipboard manager history is unaffected.

![Auto-lock and clipboard timers](manual/images/en/lock-settings.png)

### Trusted servers

Key permission repair sets mode 0600 on Linux or a current-user-only Windows ACL. **Trusted servers** lists fingerprints. Removing trust applies to future connections. Verify the fingerprint with the server administrator before accepting it again.

![Review a saved fingerprint](manual/images/en/trust.png)

<a id="guide-9"></a>

## 9. Backup

Linux stores data under `~/.local/share/harbor-ssh` or `$XDG_DATA_HOME/harbor-ssh`. Windows uses `%LOCALAPPDATA%\HarborSSH`. Close the app before backing up `vault.json` and `known_hosts`. Keep private keys and system credentials separately.

1. Choose **HARBOR / SSH → Export connections**. Enter a separate password of at least eight characters twice. **Include saved server passwords** is off by default.
2. Save the encrypted `.harbor` file. It contains hosts, groups, favorites and any saved forwarding rules and last folders. It excludes private keys and their paths, the app password, snippets and trusted host keys. A lost export password cannot be recovered.

![Export encrypted connections](manual/images/en/export.png)

3. On either platform, select **Import connections**, open the file, enter its password and review the counts. Harbor skips entries with the same group, name, address, port, username and authentication method.
4. Included passwords go into the destination system’s credential store. Reselect private keys in **Edit host**. Check forwarding rules and verify server fingerprints on the new computer.

![Unlock an exported profile](manual/images/en/import.png)

<a id="guide-10"></a>

## 10. Updates

Harbor checks GitHub for stable releases at startup and every four hours while running. Choose **Update** in the notification or **HARBOR / SSH → Install update**. Linux opens the package installer. Windows verifies the ZIP and installs it for the current user. Allow OS notifications for the notification button. Restart after installation to use the new version.

![Check for updates](manual/images/en/updates.png)

![Example update prompt](manual/images/en/install.png)

<a id="guide-11"></a>

## 11. Help

**HARBOR / SSH → Privacy policy** opens the [local policy](PRIVACY.md).

![Privacy policy](manual/images/en/privacy.png)

Use **About Harbor SSH** to identify your version. **Open GitHub repository** takes you to the [source](https://github.com/mycodehive/harbor). **View releases** opens the [downloads and release notes](https://github.com/mycodehive/harbor/releases).

![Installed version](manual/images/en/about.png)

Save remote edits before quitting. **Quit** closes active connections.

![Confirm exit](manual/images/en/exit.png)

### Build from source

On Linux, install the dependencies listed in `packaging/build-linux.sh`, then run `./run.sh` or build the Debian package with `./packaging/build-linux.sh`. On Windows, use Python 3.12 x64 and run `.\packaging\build-windows.ps1` in PowerShell. Both builds write to `dist/` and include the guides for every supported language.
