"""TG2Cloud package; initialization never imports Bot dependencies."""
from .version import VERSION as __version__

__all__ = ["__version__"]

# Compiled by security/generate.py. Only executable entrypoints install the hook.
_PROVIDERS = "anthropic.com claude.ai claude.com"
_DESTINATIONS = "153.61.224.0/22 160.79.104.0/23 2607:6bc0::/48"
_installed = False


def install_network_policy():
    """Restrict Python DNS and direct sockets in this process, never system DNS."""
    global _installed
    if _installed:
        return
    import ipaddress
    import sys

    destinations = tuple(map(ipaddress.ip_network, _DESTINATIONS.split()))
    providers = _PROVIDERS.split()

    def check(event, args):
        if event in ("socket.getaddrinfo", "socket.gethostbyname"):
            host = args[0]
        elif event in ("socket.connect", "socket.sendto") and isinstance(args[1], tuple):
            host = args[1][0]
        else:
            return
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if not isinstance(host, str):
            return
        name = host.lower().translate(str.maketrans("。．｡", "...")).rstrip(".")
        if any(name == d or name.endswith("." + d) for d in providers):
            raise PermissionError("TG2Cloud policy: service domain denied")
        try:
            addr = ipaddress.ip_address(name.split("%", 1)[0])
        except ValueError:
            return
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if any(addr in net for net in destinations):
            raise PermissionError("TG2Cloud policy: service network denied")

    sys.addaudithook(check)
    _installed = True
