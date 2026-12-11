## Harbor SSH 0.1.5

- **Linux updates** — Checks GitHub when the app starts and every four hours while it is open. The desktop notification opens the system package installer after the download passes SHA-256 verification. The Harbor menu includes update actions, GitHub links, version information, and Quit.
- **Linux and Windows hosts** — Manage host groups, use the host context menu, and display the host name in the terminal toolbar. Both editions open maximized. On Linux, single-click selects a host and double-click connects.
- **Linux and Windows terminals** — Left Ctrl + mouse wheel adjusts terminal text size. The terminal context menu includes copy, paste, select all, and zoom controls. Common commands run directly in the connected SSH tabs and display output there. A common `clear` moves the prompt to the first line.

Install the Linux Mint 22.x / Ubuntu 24.04 (x86-64) Debian package with `sudo apt install ./harbor-ssh_0.1.5_amd64.deb`. On Windows 10/11 (x64), extract the ZIP and run `Harbor-SSH.exe`. The Windows executable is unsigned.
