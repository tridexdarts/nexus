# board — LED ring and camera port LEDs

`nexus-board.service` holds the Nexus PCB's LED GPIOs for as long as it runs.
With libgpiod v2 only the process holding a line can rely on its level, so a
short-lived `gpioset` (or a udev `RUN` script, which may not run long) cannot
keep an LED on.

| LED | GPIO (`gpiochip4`) | Behaviour |
|---|---|---|
| LED ring | line 8 | on/off on request until the next restart (always starts "on"); also shows the board's state, see below |
| USB 1 (USB3_HOST1, `fd000000.usb`) | line 10 (GPIO4_B2) | on while a camera is plugged in |
| USB 2 (USB2_HOST3, `fd880000.usb` + `fd8c0000.usb`) | line 11 (GPIO4_B3) | on while a camera is plugged in |
| USB 3 (USB2_HOST2, `fd800000.usb` + `fd840000.usb`) | line 9 (GPIO4_B1) | on while a camera is plugged in |

1 = LED on. The pins are set in the unit's `Environment=`
([nexus-board.service](nexus-board.service)); `NEXUS_CAMERA_PORTS` maps a
label to the USB controller(s) the port's data lines are wired to (their
names under `/sys/devices/platform`) and to its LED line. A USB 2 host port
has two controllers, EHCI for high-speed and OHCI for full-speed devices.

Ports are not named by bus number (`2-1`): the kernel numbers the buses in
the order the controllers start, so the numbers are not tied to a connector,
and a high-speed camera on the USB 3 host port appears on that controller's
USB 2 bus. Up to 0.2.2 the ports were bus numbers, and only one of the three
matched its connector.

A camera being plugged in or pulled shows within a few milliseconds: the
daemon listens to the kernel's device events (uevents) and looks at the ports
when one arrives, and every two seconds besides. `watch` on the socket keeps
the connection open and sends the status again on every change; the panel
passes that on to the open page as server-sent events.

**Camera** means a USB device with a video interface (class `0x0e`, what UVC
webcams report) on that port, directly or behind a hub on it. A USB stick
does not light the LED. The ports are checked every second, so the LEDs are
right from boot on and after unplugging.

The Wi-Fi LED and the Wi-Fi reset button (lines 12, 13) belong to
`nexus-wifi-button` in [captive-portal/](../captive-portal/README.md#wi-fi-led-and-reset-button).

## Status signals on the LED ring

The ring and the status LED next to the Wi-Fi button also show what the
board is doing. One state machine in nexus-board drives both, from the same
clock, and it is in exactly one of these states at any time:

| State | Ring and status LED | Leaves it |
|---|---|---|
| `start` | off | like `off`; if nobody ever reports anything, after 90 s → `on` |
| `off` | off: connecting to the Wi-Fi, or resetting | `hotspot` → `setup`, `connected` → `on` |
| `setup` | slow blinking (1 s / 1 s): the setup hotspot is up | `off` → `off`, `connected` → `on` |
| `confirm` | three quick flashes: "understood" | when the flashes are done → `hold`; nothing interrupts them |
| `hold` | off | `off` → `off`, `connected` → `on`; after 8 s → `off` |
| `on` | ring: its on/off setting; status LED: on | `off` → `off`, `hotspot` → `setup` |

From every state but `confirm` the event `confirm` leads to `confirm`. An
event that is not listed for a state changes nothing. That is what `hold` is
for: after a confirmation the hotspot is still up for a few seconds (comitup
needs them to leave it, a reset to restart the board), and that must not
start the blinking again.

The events come from the other services, as `nexus-board signal <event>` or
`signal <event>` on the socket:

| Event | Sent by |
|---|---|
| `off`, `hotspot`, `connected` | nexus-wifi-button: the Wi-Fi's state, every two seconds; only `off` once a reset has started |
| `confirm` | nexus-wifi-qr (a Wi-Fi QR code was read), nexus-wifi-button (reset button held long enough), once each |

The only difference between ring and status LED is in the state `on`: the
status LED is on, the ring shows its setting, which the panel can switch
off. Without the other services (nexus-board installed alone) the machine
goes from `start` to `on` and the ring is a plain light.

The LED's line is pulled up: the LED is lit whenever nothing drives the pin
low. On the Nexus image it is therefore a kernel LED, declared in the device
tree overlay and switched off by the kernel early in the start; nexus-board
drives it through `/sys/class/leds/nexus-status` (`NEXUS_STATUS_LED`) and
leaves it off when it stops. Without that LED (other images) it takes GPIO
line 12 itself (`NEXUS_STATUS_LED_LINE`), and the LED is lit from power-on
until the service runs.

The on/off setting is "on" after every start and is not kept across restarts,
so a steadily lit ring means one thing: the board is on the Wi-Fi (and nobody
switched the ring off in the panel since).

## Control

```bash
sudo nexus-board               # LED ring: on / USB 1: camera / USB 2: - …
sudo nexus-board ring off      # or on
```

The web panel shows the same in its "Board" card and switches the ring. Both
go through `/run/nexus-board.sock` (`nexus-board.socket`), root only, one
request per line, JSON reply:

| Request | Reply |
|---|---|
| `status` | `{"ring": true, "cameras": [{"port": "USB 1", "camera": true}, …]}` (`ring` is `null` without GPIO) |
| `ring on`, `ring off` | the same, after switching |
| anything else | `{"error": "…"}` |

`nexus-software` (Autodarts) cannot switch the ring. To allow it later, give
the socket a group (`SocketGroup=`, `SocketMode=0660`) and add the user.

## Debugging

```bash
journalctl -u nexus-board -f              # ring switched, camera connected/gone
lsusb -t                                  # which bus a camera sits on
readlink -f /sys/bus/usb/devices/usb2     # the controller behind bus 2
cat /sys/bus/usb/devices/2-1*:*/bInterfaceClass  # 0e = video
```

While the service runs, `gpioset` on lines 8–11 fails with "busy": `sudo
systemctl stop nexus-board` first.
