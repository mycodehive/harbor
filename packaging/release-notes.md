## Harbor SSH 0.1.6

- Windows checks for stable updates at startup and every four hours while Harbor SSH is open.
- The Windows notification's **Update** action starts a per-user installation after SHA-256 verification. Existing SSH sessions keep running. Restart Harbor SSH to use the installed version.
- The Windows **HARBOR / SSH** menu includes update actions, GitHub links, version information, and Quit. Linux continues to use the desktop notification and system package installer.

Install the Linux Mint 22.x / Ubuntu 24.04 (x86-64) Debian package with `sudo apt install ./harbor-ssh_0.1.6_amd64.deb`. On Windows 10/11 (x64), extract the ZIP and run `Harbor-SSH.exe`. The executable is unsigned.
