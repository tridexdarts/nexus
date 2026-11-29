# web-terminal — a terminal in the browser

Once the board is on the network, open

    http://<board-ip>:7681/

The page is just a terminal. It asks for the password of `tridex` (the one
set in the setup portal), then type commands, e.g. `sudo apt install <program>`.
A wrong password ends the session; press Enter to try again.

**Root:** `tridex` is in the group `sudo`, so `sudo -i` (same password) gives
a root shell with full access to the board. `root` itself is locked in the
image and cannot log in; the package depends on `sudo` for this.

It is [ttyd](https://github.com/tsl0922/ttyd), running as the unprivileged
user `nexus-terminal` (sysusers), and for every session
[nexus-terminal-login](nexus-terminal-login): `su -l tridex`. The account is
set in the unit (`NEXUS_TERMINAL_USER`).

Not `login`: since Debian trixie that is util-linux's, which closes its
terminal and calls `vhangup()` before prompting. On ttyd's pseudo-terminal
ttyd usually sees that hang-up and stops reading, so the page stayed grey and
empty in most sessions.

ttyd is not in
Debian trixie, so the package carries the upstream static build, pinned to a
version and SHA-256 in [debian/rules](../debian/rules). To update ttyd, bump
`TTYD_VERSION`/`TTYD_SHA256` there and release.

## Install

Packaged as `nexus-web-terminal` (arm64; see [packaging/apt/](../packaging/apt/README.md)):

```bash
sudo apt install nexus-web-terminal     # or "nexus" for everything
```

| File | Installed to |
|---|---|
| ttyd 1.7.7 (`ttyd.aarch64`) | `/usr/lib/nexus-web-terminal/ttyd` |
| `nexus-terminal-login` | `/usr/lib/nexus-web-terminal/` |
| `nexus-web-terminal.service` | `/usr/lib/systemd/system/` (enabled and started on install) |

## Things to know

- **Not reachable from the setup hotspot.** The hotspot is open, so the
  service denies 10.41.0.0/24 (`IPAddressDeny`, enforced by the kernel).
  Over Ethernet it stays reachable while the hotspot is up.
- **Plain HTTP.** No certificate warning for users, but the login password
  crosses the LAN unencrypted. Fine on a home Wi-Fi with WPA2/3; on a shared
  network add `--ssl --ssl-cert … --ssl-key …` to the service.
- **The `tridex` password is the key to the board.** Anyone on the LAN who
  knows it gets a shell, and with `sudo` a root shell.

## Debugging

```bash
systemctl status nexus-web-terminal
journalctl -u nexus-web-terminal -f
```
