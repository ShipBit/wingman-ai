"""The addresses other devices on the home network reach this computer at, for the cockpit on a tablet."""

import ipaddress
import socket


def lan_addresses() -> list[str]:
    """IPv4 addresses in private networks, the likeliest first: the one the default route uses, then home router
    ranges. A VPN, a virtual machine or a container network adds more; the client lets the player switch."""
    found: list[str] = []
    try:
        # Connecting a UDP socket sends nothing; it only picks the interface the default route uses.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return rank(found)


def rank(addresses: list[str]) -> list[str]:
    """The usable ones, each once: home ranges (192.168) first, then 10.x, then 172.16-31 (mostly containers and
    virtual machines); within a range the order given."""
    usable = []
    for address in dict.fromkeys(addresses):
        ip = ipaddress.ip_address(address)
        if ip.is_private and not ip.is_loopback and not ip.is_link_local:
            usable.append(address)
    order = {"192": 0, "10": 1}
    return sorted(usable, key=lambda address: order.get(address.split(".")[0], 2))
