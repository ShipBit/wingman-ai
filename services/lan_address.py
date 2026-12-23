"""The addresses other devices on the home network reach this computer at, for the cockpit on a tablet."""

import ipaddress
import socket


def lan_addresses() -> list[str]:
    """This computer's IPv4 addresses, the likeliest first (rank). A VPN, a virtual machine or a container network
    adds more; the client lets the player switch."""
    route = None
    try:
        # Connecting a UDP socket sends nothing; it only picks the interface the default route uses.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            route = probe.getsockname()[0]
    except OSError:
        pass
    named: list[str] = []
    try:
        named = [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return rank(named, route)


def rank(addresses: list[str], route: str | None = None) -> list[str]:
    """The usable ones, each once: home ranges (192.168) first, then 10.x, then 172.16-31 (mostly containers and
    virtual machines); within a range the order given, `route` first.

    `route`, the address the default route uses, counts whatever its range: some home networks use one that is not
    private. It then comes before 172.16-31."""
    order = {"192": 0, "10": 1}
    placed: dict[str, int] = {}
    for address in dict.fromkeys([route, *addresses] if route else addresses):
        ip = ipaddress.ip_address(address)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        if ip.is_private:
            placed[address] = order.get(address.split(".")[0], 3)
        elif address == route:
            placed[address] = 2
    return sorted(placed, key=placed.__getitem__)
