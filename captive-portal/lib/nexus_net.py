"""Shared by nexus-comitup, nexus-wifi-button and nexus-wifi-qr: is the board
on a network by cable?

A board with a network cable that leads to the internet needs no Wi-Fi: no
setup hotspot is opened, the LEDs show "connected", and the cameras stay with
the programs that use them. All three ask here, so they always agree.
"""

import dbus

NM = "org.freedesktop.NetworkManager"
ETHERNET, ACTIVATED = 1, 100     # NM_DEVICE_TYPE_ETHERNET, NM_DEVICE_STATE_ACTIVATED


def wired(bus=None):
    """True while an Ethernet device is connected and has a gateway, i.e. a
    way out of its network. A cable to nowhere (no address, or only a link
    to another computer without a gateway) does not count."""
    try:
        bus = bus or dbus.SystemBus()
        manager = dbus.Interface(bus.get_object(NM, "/org/freedesktop/NetworkManager"), NM)
        for path in manager.GetDevices(timeout=1.0):
            props = dbus.Interface(bus.get_object(NM, path), "org.freedesktop.DBus.Properties")
            if int(props.Get(NM + ".Device", "DeviceType", timeout=1.0)) != ETHERNET:
                continue
            if int(props.Get(NM + ".Device", "State", timeout=1.0)) != ACTIVATED:
                continue
            for family in ("Ip4Config", "Ip6Config"):
                config = str(props.Get(NM + ".Device", family, timeout=1.0))
                if config == "/":
                    continue
                cprops = dbus.Interface(bus.get_object(NM, config), "org.freedesktop.DBus.Properties")
                if str(cprops.Get(f"{NM}.{family[:2].upper()}{family[2:]}", "Gateway", timeout=1.0)):
                    return True
    except dbus.exceptions.DBusException:
        pass
    return False
