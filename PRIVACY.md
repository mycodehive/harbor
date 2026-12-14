Harbor SSH privacy policy
v0.1.11 · 14 December 2026

Command history
Harbor keeps up to 500 distinct commands per host in memory by default. It uses visible single-line prompts after Enter and single-line broadcast commands. Custom prompts or wrapped lines may be missed. It does not import server history. Sensitive patterns are filtered but detection is incomplete. Choose Off to clear and disable history, or set an app password and choose encrypted retention for 1, 7, 30 or 90 days on saved hosts. Clearing Harbor history leaves server history and saved snippets intact.

Local storage
Harbor stores host names, addresses, ports, usernames, groups, key paths, forwarding rules, snippets and preferences on this computer. An app password encrypts vault.json. Without one, the file is plaintext. The trust list (known_hosts), theme, language and separate key files are outside this encryption. Optional saved server passwords use Linux Secret Service or Windows Credential Manager.

Connections and monitoring
Authentication data, commands and files go to the selected SSH or SFTP server. Servers may log connections and commands. Harbor queries resource counters during sessions and requests process names and filesystem details when the dashboard is open. Graph history stays in session memory. Locking hides the workspace without clearing memory or disconnecting. Clipboard managers may retain copied data.

External services
Harbor requests public release metadata from GitHub at startup, every four hours while running and on manual checks. It retrieves the checksum manifest and signature for new releases and downloads packages when you choose to install. GitHub and download providers may receive your IP address, request time, file path and user agent. Update requests exclude host profiles, passwords, private keys and terminal output. Harbor sends no automatic analytics or crash reports.
https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement

Retention and deletion
Linux uses $XDG_DATA_HOME/harbor-ssh (default ~/.local/share/harbor-ssh). Windows uses %LOCALAPPDATA%\HarborSSH. Delete individual entries and trusted keys in the app. For full removal, quit, back up what you need and remove app data, OS credentials, update caches, exports and downloads separately. Exports, including any optional passwords, use a separate passphrase. Uninstalling may leave this data behind.

Contact the maintainers at https://github.com/mycodehive/harbor. Never include credentials or keys in public issues.
