"""Canonical request URLs, scope and link classification."""

from ipaddress import ip_address
import re
from string import ascii_letters, digits
from urllib.parse import SplitResult, quote, urlsplit, urlunsplit


_HOST_AND_PORT = re.compile(r"(?:\[[^\]]+\]|[^:\[\]\\]+)(?::[0-9]*)?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PERCENT = re.compile(r"%([0-9a-fA-F]{2})")
_BAD_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
_UNRESERVED = frozenset(ascii_letters + digits + "-._~")
DEFAULT_PORTS = {"http": 80, "https": 443}


def _split(url: str) -> SplitResult:
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError("URL 不能包含空白或控制字符")
    return urlsplit(url)


def _authority(parsed: SplitResult) -> str:
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL 不能包含用户名或密码")
    port = parsed.port
    if not parsed.hostname or port == 0 or not _HOST_AND_PORT.fullmatch(parsed.netloc):
        raise ValueError("URL 的主机或端口无效")
    host = parsed.hostname.removesuffix(".")
    if parsed.netloc.startswith("["):
        if "%" in host:
            raise ValueError("IPv6 地址不能包含区域标识")
        address = ip_address(host)
        if address.version != 6:
            raise ValueError("方括号内须为 IPv6 地址")
        host = f"[{address.compressed}]"
    else:
        host = host.encode("idna").decode("ascii").lower()
        if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError("URL 的主机名无效")
    return f"{host}:{port}" if port is not None and port != DEFAULT_PORTS[parsed.scheme] else host


def normalize_octets(value: str, safe: str) -> str:
    """Preserve encoded delimiters and decode only RFC 3986 unreserved octets."""
    escaped = quote(_BAD_PERCENT.sub("%25", value), safe=safe + "%")

    def replace(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else match[0].upper()

    return _PERCENT.sub(replace, escaped)


def _normalized_path(path: str) -> str:
    segments: list[str] = []
    parts = normalize_octets(path or "/", "/:@!$&'()*+,;=").split("/")
    for index, part in enumerate(parts[1:], start=1):
        if part == ".." and segments:
            segments.pop()
        if part not in (".", ".."):
            segments.append(part)
        elif index == len(parts) - 1:
            segments.append("")
    # A leading double slash is also treated as a single slash by HTTP servers.
    return "/" + "/".join(segments).lstrip("/")


class UrlPolicy:
    def normalize(self, raw_url: str, base_url: str | None = None) -> str:
        parsed = _split(raw_url)
        if not parsed.scheme and base_url is not None:
            base = urlsplit(self.normalize(base_url))
            if raw_url.startswith("//"):
                parsed = parsed._replace(scheme=base.scheme)
            else:
                path = parsed.path
                if path and not path.startswith("/"):
                    path = base.path.rpartition("/")[0] + "/" + path
                query = parsed.query if path or "?" in raw_url.partition("#")[0] else base.query
                parsed = parsed._replace(
                    scheme=base.scheme, netloc=base.netloc, path=path or base.path, query=query,
                )
        if parsed.scheme not in DEFAULT_PORTS:
            raise ValueError("URL 必须是 HTTP(S) 地址")
        return urlunsplit((
            parsed.scheme, _authority(parsed), _normalized_path(parsed.path),
            normalize_octets(parsed.query, "/?:@!$&'()*+,;=[]"), "",
        ))

    def within_scope(self, url: str, seed_url: str) -> bool:
        return urlsplit(self.normalize(url)).hostname == urlsplit(self.normalize(seed_url)).hostname

    def is_pdf_url(self, url: str) -> bool:
        return urlsplit(self.normalize(url)).path.lower().endswith(".pdf")


def url_origin(normalized_url: str) -> str:
    parsed = urlsplit(normalized_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def normalize_seed_url(url: str) -> str:
    return UrlPolicy().normalize(url)
