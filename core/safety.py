"""Resolve a target once and permit HTTP connections only to approved addresses."""

from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
import socket
from urllib.parse import urlsplit

from core.urls import DEFAULT_PORTS, UrlPolicy
from interfaces import AccessMode


_DEMO_ADDRESSES = {ip_address("127.0.0.1"), ip_address("::1")}
_SPECIAL_NETWORKS = tuple(map(ip_network, (
    "192.0.0.0/24", "192.88.99.0/24", "2001::/23", "2002::/16", "64:ff9b::/96",
    "64:ff9b:1::/48", "100::/64", "3fff::/20",
)))


class UnsafeTarget(ValueError):
    """The URL has a forbidden or unverifiable network destination."""


class UrlSafetyGuard:
    def __init__(self, mode: AccessMode = "NORMAL") -> None:
        if mode not in ("NORMAL", "LOCAL_DEMO"):
            raise ValueError("未知的 URL 安全模式")
        self._mode = mode
        self._urls = UrlPolicy()

    def _allowed(self, address: IPv4Address | IPv6Address) -> bool:
        if address in _DEMO_ADDRESSES:
            return self._mode == "LOCAL_DEMO"
        if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return (
            address.is_global and not address.is_multicast and not address.is_reserved
            and not (isinstance(address, IPv6Address) and address.is_site_local)
            and not any(address in network for network in _SPECIAL_NETWORKS)
        )

    def resolve(self, url: str) -> tuple[str, ...]:
        try:
            parsed = urlsplit(self._urls.normalize(url))
            host = parsed.hostname
            try:
                addresses = (ip_address(host),)
            except ValueError:
                records = socket.getaddrinfo(
                    host, parsed.port or DEFAULT_PORTS[parsed.scheme], type=socket.SOCK_STREAM,
                )
                addresses = tuple(dict.fromkeys(ip_address(record[4][0]) for record in records))
        except (ValueError, OSError) as exc:
            raise UnsafeTarget("无法验证目标地址") from exc
        if not addresses or any(not self._allowed(address) for address in addresses):
            raise UnsafeTarget("目标解析到当前模式禁止访问的地址")
        return tuple(str(address) for address in addresses)

    def validate_public_target(self, url: str) -> None:
        self.resolve(url)
