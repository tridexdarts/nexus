# board — LED ring and camera port LEDs

`nexus-board.service` holds the Nexus PCB's LED GPIOs for as long as it runs.
With libgpiod v2 only the process holding a line can rely on its level, so a
short-lived `gpioset` (or a udev `RUN` script, which may not run long) cannot
keep an LED on.

| LED | GPIO (`gpiochip4`) | Behaviour |
|---|---|---|
| LED ring | line 8 | on/off on request; last state survives a reboot, a new board starts with it on |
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

**Camera** means a USB device with a video interface (class `0x0e`, what UVC
webcams report) on that port, directly or behind a hub on it. A USB stick
does not light the LED. The ports are checked every second, so the LEDs are
right from boot on and after unplugging.

The Wi-Fi LED and the Wi-Fi reset button (lines 12, 13) belong to
`nexus-wifi-button` in [captive-portal/](../captive-portal/README.md#wi-fi-led-and-reset-button).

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
