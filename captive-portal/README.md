# captive-portal — Wi-Fi setup

How the board gets onto Wi-Fi: if it boots and cannot join a known network, it
opens its own hotspot. Any phone or laptop that joins it gets a captive portal
listing nearby networks, picks one, enters the password, and the board joins.
Or, without the portal: the phone's Wi-Fi QR code held in front of a camera.

It is built on [comitup](https://github.com/davesteele/comitup), which is in
Debian main — so the moving parts (hotspot, DHCP/DNS, firewall) get security
updates through `apt`. The portal web app is our own (`lib/nexus-portal`):
comitup's runs as root, ours without privileges, and its last page leads on
to the panel.

## Flow

```
boot
 │
 ├─ known Wi-Fi reachable? ── yes ──> connect, done
 │
 no
 │
 └─> hotspot "Nexus-<nnn>" + portal at http://10.41.0.1/      Wi-Fi LED blinks slowly
       │
       │  user picks network, enters password
       ▼
     hotspot goes down, board tries the network
       │
       ├─ fails ──> hotspot comes back, user tries again
       │
       └─ works ──> network saved in NetworkManager, board stays up and is
                    on the new network; the portal's last page forwards to
                    the panel
```

There is no reboot after setup: comitup switches live, the panel, terminal
and SSH listen on every interface, and avahi and comitup republish the
`.local` names when the address changes. So the board is reachable as soon
as it has joined the network.

## From the portal to the panel

The board's address on the new network is not known while the hotspot is
still up, and once it is known the phone is no longer connected. So the last
portal page (`connect.html`) shows the panel's mDNS addresses and forwards to
the first one that answers:

| Address | Published by | |
|---|---|---|
| `http://<hostname>.local/`, i.e. `nexus.local` | avahi-daemon (a dependency of comitup) | shown large; with two boards on one network the second becomes `nexus-2.local` |
| `http://nexus-<nnn>.local/` | comitup (`ap_name`) | unique per board, shown as the alternative |

The addresses carry no port while `nexus-panel-port80.service` redirects
port 80 to the panel (the portal checks `/run/nexus-panel-port80`); otherwise
they end in `:8080`.

The page loads the panel's icon from both every 3 s and goes there when one
loads. That cannot happen early: the panel refuses hotspot clients. It works
when the page stays open in a real browser and the phone rejoins the home
Wi-Fi. A phone's captive-portal window closes with the hotspot instead, so the
address is also on the page before (`confirm.html`) for the user to type.
Networks that block mDNS need the IP address from the router.

## Setup by QR code

The quick way, without the portal: while the hotspot is up,
`nexus-wifi-qr.service` watches every camera for a Wi-Fi QR code, the one a
phone shows under "share Wi-Fi" (`WIFI:T:WPA;S:<name>;P:<password>;;`). The
user holds it in front of a camera; the LED ring flashes three times as soon
as the code is read and lights up steadily once the Wi-Fi is connected, and
comitup connects exactly as if name and
password had been typed into the portal. If that fails, the hotspot comes
back and the cameras are watched again (the same code is ignored for 90 s, so
a wrong password does not loop).

- The pictures are searched by `nexus-qr-scan` (python3-zbar), one process
  per camera, only while the hotspot is up. It takes MJPEG pictures, 30 a
  second, and searches most of them at half size (about 0.07 s on the CM3) and
  every fifth at full size (0.2 s): a code held close is found at once, a
  small or distant one a little later. `nexus-qr-scan --stats <device>`
  prints the rate.
- Programs that hold the cameras are stopped for that time and started again
  afterwards: `NEXUS_QR_FREE_UNITS` in the unit, `nexus-autodarts.service` by
  default.
- The QR code carries the Wi-Fi only. The admin password is the board's own
  (next section).

## Admin password

Every board has its own password for the admin account `tridex`. The eMMC
installer of [nexus-image-cm3](https://github.com/tridexdarts/nexus-image-cm3)
makes it, writes its hash to `/etc/shadow` and to
`/etc/nexus/factory-password-hash`, and records the password for the board's
printed setup guide (as text and in the QR code that opens the panel).

Nothing in this package sets a password: the portal and the QR code are for
the Wi-Fi only. The user changes the password with `passwd` in the terminal,
nowhere else, and the reset below goes back to the one from the installer.

An image written straight to an SD card ships `tridex` **locked** (`*` in
`/etc/shadow`) and without that file: nobody can log in until a password is
put on the card (see the image's README). Do not ship it *empty* instead:
Debian's PAM accepts an empty password (`nullok`), so the web terminal would
let anyone on the LAN in.

## Ethernet

A board with a network cable that leads to the internet needs no Wi-Fi, and
gets no hotspot: `lib/nexus-comitup` keeps comitup from opening it while an
Ethernet connection with a gateway is up (`lib/nexus_net.py`,
NetworkManager). The board is reachable on that network, Autodarts runs and
keeps the cameras, and the LEDs show "connected".

Pulling the cable brings the hotspot up within seconds, as long as no Wi-Fi
is connected: that is how to set up Wi-Fi later. Plugging it in closes the
hotspot again. A saved Wi-Fi keeps being used next to the cable. A cable
without a gateway (straight to a computer that shares nothing) does not
count.

## Wi-Fi LED and reset button

`nexus-wifi-button.service` owns the reset button (pin in the unit's
`Environment=`, `gpiochip4` 13, GPIO4_B5, 0 = pressed) and knows comitup's
state. The lights are nexus-board's: the status LED (`gpiochip4` 12,
GPIO4_B4) and the 12 V LED ring show the same, flash for flash, and this
service tells nexus-board what ([board/](../board/README.md#status-signals-on-the-led-ring)).

| Status LED and LED ring | Meaning |
|---|---|
| off | starting, or connecting |
| slow blink (1 s / 1 s) | hotspot up, setup needed |
| three quick flashes | confirmation: a Wi-Fi QR code was read, or the button was held 3 s (release now to reset) |
| on | connected to Wi-Fi (the ring can be switched off in the panel; the LED stays on) |

**Forgotten password:** hold the button until the LED flashes three times (3 s; also
works when held while the board boots, it then takes longer), release.
`nexus-access-reset.service` then puts `tridex` back to the board's own
password (on a board without one the password stays), deletes its
`~/.ssh/authorized_keys`, deletes every saved Wi-Fi network and reboots. The
board comes up in the hotspot, as a new board. A shorter press does nothing. Autodarts and eth0 are not touched.
As root, `nexus-access-reset` does the same by hand.

The button line belongs to this service and the LED lines to nexus-board:
stop the one concerned (`sudo systemctl stop nexus-wifi-button` or
`nexus-board`) before testing a line with `gpioset`/`gpioget`.

## Contents

Packaged as `nexus-captive-portal` (see [packaging/apt/](../packaging/apt/README.md)).

| Path | Installed to | Purpose |
|---|---|---|
| `etc/comitup.conf` | `/usr/share/nexus/comitup.conf`, linked from `/etc/comitup.conf` | Hotspot name, password |
| `etc/dns-hotspot.conf` | `/usr/share/nexus/dns-hotspot.conf`, linked from `/usr/share/comitup/dns/dns-hotspot.conf` | The hotspot's DNS and DHCP (dnsmasq): every name is the portal, every other question is answered "no such record" at once |
| `templates/` | `/usr/share/nexus/comitup-templates/` | Portal pages (German) and CSS |
| `lib/nexus-portal` | `/usr/lib/nexus-captive-portal/` | Portal web app (Flask), unprivileged |
| `lib/nexus-wifi-button` | `/usr/lib/nexus-captive-portal/` | Wi-Fi LED and reset button |
| `lib/nexus-wifi-qr`, `lib/nexus-qr-scan` | `/usr/lib/nexus-captive-portal/` | Wi-Fi setup by QR code: the service, and its scanner (one per camera) |
| `bin/nexus-access-reset` | `/usr/sbin/` | `tridex` back to the factory password, delete its SSH keys and saved Wi-Fi, reboot |
| `systemd/comitup-web.service.d/nexus-portal.conf` | `/usr/lib/systemd/system/…` | comitup-web runs `nexus-portal` as user `nexus-portal` |
| `systemd/nexus-wifi-qr.service` | `/usr/lib/systemd/system/` | Enabled |
| `systemd/nexus-wifi-button.service` | `/usr/lib/systemd/system/` | Enabled; GPIO pins in `Environment=` |

| `systemd/nexus-access-reset.service` | `/usr/lib/systemd/system/` | Not enabled, never started by package scripts |

The package's maintainer scripts ([debian/](../debian/)) divert comitup's own
`/etc/comitup.conf` and hand wlan0 to NetworkManager — details in
[packaging/apt/README.md](../packaging/apt/README.md#what-the-captive-portal-package-does-to-the-system).

## Install

On the board, over Ethernet:

```bash
sudo apt install nexus-captive-portal        # or "nexus" for everything
```

Changes to anything here reach the boards with the next release. Before the
first install, check:

```bash
cat /etc/os-release                                  # Debian base of Radxa OS
nmcli dev status                                     # wlan0 must be managed by NetworkManager
iw list | grep -A8 "Supported interface modes"       # must list "AP"
apt-cache policy comitup                             # package available?
```

## Customising the portal

The pages are Jinja2 templates rendered by `lib/nexus-portal`. Change looks
and wording freely; keep the contract with the app:

| Page | Gets | Must send |
|---|---|---|
| `index.html` | `points`: list of `ssid`, `ssid_encoded`, `security`, `strength` (%) | links to `confirm?ssid=<ssid_encoded>&encrypted=<security>` |
| `confirm.html` | `ssid`, `ssid_encoded`, `encrypted`, `mode` (`single`/`router`), `panel_urls` | `POST connect` with `ssid` (URL-encoded) and `password` |
| `connect.html` | `ssid`, `panel_urls` (panel addresses, best first), `panel_port`, `hostname`, `apname` | — |

Static files go under `templates/css/`, `templates/js/` and
`templates/images/`, served as `/css/…`, `/js/…` and `/img/…`.

**App layout and loading screen.** The pages carry `<body class="app">`: the
header stays put, `<main>` scrolls, and the step's button sits in
`<div class="actions">` at the bottom of the screen, tied to its form with
`form="…"`. Every page ends with the same `<div class="busy" id="busy">` and
`js/portal.js`, which shows it (large spinner in the middle of the screen)
from submitting a `form[data-busy="<text>"]` or tapping an `a[data-busy]`
until the next page arrives. `connect.html` is that screen as a page
(`main.center`).

**Design.** The pages follow the Tridex corporate design of
[tridexdarts.com](https://tridexdarts.com/): its dark theme tokens
(`#0a0a0a` background, `#171717` cards, `#e0202d` brand red, `0.75rem`
radius), Montserrat, the uppercase "eyebrow" labels and the angled CTA buttons.
`images/logo.svg` and `images/icon.svg` are the website's logo and favicon.
The hotspot has no internet, so everything is served locally — no CDN fonts.
`css/montserrat-latin.woff2` is the website's Latin subset of Montserrat
(SIL Open Font License 1.1, `css/OFL.txt` must ship alongside it).

The portal talks to comitup only over its D-Bus API (`access_points`,
`get_info`, `connect`). After a comitup upgrade, open the portal once: if
upstream changed that API, `lib/nexus-portal` needs adjusting.

## Things to know

- **The network list is a snapshot.** A single radio cannot scan while it serves
  a hotspot, so comitup scans just before starting it. A network switched on
  later only appears after the hotspot cycles.

- **Port 53.** comitup runs its own dnsmasq for the hotspot. If
  `systemd-resolved` or another DNS server listens on `0.0.0.0:53`, the hotspot
  DNS fails and the portal does not pop up.
- **DietPi.** The board runs DietPi, which normally owns networking through
  ifupdown and `dietpi-config`. The package hands wlan0 to NetworkManager and
  does not touch eth0 (ifupdown where `/etc/network/interfaces` names it; on the
  Nexus image it has no entry there and NetworkManager runs it too). Do not use
  the network settings in `dietpi-config` afterwards: it rewrites `/etc/network/interfaces`, re-adds the wlan0 stanza,
  and comitup loses the radio. Re-install the package (`sudo apt install --reinstall nexus-captive-portal`) if that happened.
- **Open hotspot.** Anyone nearby can provision an unconfigured board, and
  whoever is first also sets the admin password. Set `ap_password` if that
  matters. From the Ethernet side the portal is unreachable (`IPAddressDeny`).

## Debugging

```bash
journalctl -u comitup -u comitup-web -f     # comitup and the portal
journalctl -u nexus-wifi-qr                 # Wi-Fi QR code from the cameras
journalctl -u nexus-wifi-button -t nexus-access-reset   # button, LED, reset
comitup-cli                                 # state, saved networks, delete them
nmcli connection show                       # what NetworkManager has saved
```

For detail in `/var/log/comitup.log`, set `verbose: 1` in `/usr/share/nexus/comitup.conf` on the board and `systemctl restart comitup` (the next package upgrade resets it).
To force the hotspot again, delete the saved Wi-Fi with `comitup-cli` (or
`nmcli connection delete <name>`) and reboot — or use the reset button, which
also puts `tridex` back to its factory password.
