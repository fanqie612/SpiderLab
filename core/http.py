"""One bounded HTTP request to an approved IP, with no automatic redirects."""

from collections.abc import Callable
from contextlib import closing
from gzip import BadGzipFile, GzipFile
from io import BufferedReader, RawIOBase
from time import monotonic
from urllib.parse import urlsplit
import zlib

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import HTTPError, ReadTimeoutError
from urllib3.util import Timeout

from core.safety import UrlSafetyGuard
from core.urls import UrlPolicy
from interfaces import FetchResult


_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 5
_HTML_TYPES = {"text/html", "application/xhtml+xml"}


class FetchError(RuntimeError):
    def __init__(
        self, code: str, message: str, *,
        http_status: int | None = None, retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.retryable = retryable


class _PinnedAdapter(HTTPAdapter):
    def __init__(self, address: str) -> None:
        super().__init__(max_retries=0)
        self._address = address

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        host, pool = self.build_connection_pool_key_attributes(request, verify, cert)
        if host["scheme"] == "https":
            pool.update(server_hostname=host["host"], assert_hostname=host["host"])
        host["host"] = self._address
        return self.poolmanager.connection_from_host(**host, pool_kwargs=pool)


class _WireBody(RawIOBase):
    """Bound the bytes read from the transport before decoding."""

    def __init__(self, response: requests.Response, max_bytes: int, deadline: float) -> None:
        super().__init__()
        self.response = response
        self.remaining = max_bytes
        self.deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if monotonic() >= self.deadline:
            raise FetchError("REQUEST_TIMEOUT", "读取响应正文超时", retryable=True)
        chunk = self.response.raw.read1(min(len(buffer), self.remaining + 1), decode_content=False)
        if monotonic() >= self.deadline:
            raise FetchError("REQUEST_TIMEOUT", "读取响应正文超时", retryable=True)
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise FetchError("BODY_TOO_LARGE", "传输正文超过大小限制", http_status=self.response.status_code)
        buffer[:len(chunk)] = chunk
        return len(chunk)


def _read_limited(stream, max_bytes: int, status: int) -> bytes:
    body = bytearray()
    while chunk := stream.read1(min(65536, max_bytes + 1 - len(body))):
        body.extend(chunk)
        if len(body) > max_bytes:
            raise FetchError("BODY_TOO_LARGE", "响应正文超过大小限制", http_status=status)
    return bytes(body)


def _read_body(response: requests.Response, max_bytes: int, deadline: float) -> bytes:
    length = response.headers.get("Content-Length", "")
    if length.isascii() and length.isdecimal():
        digits = length.lstrip("0") or "0"
        if len(digits) > len(str(max_bytes)) or int(digits) > max_bytes:
            raise FetchError("BODY_TOO_LARGE", "响应正文超过大小限制", http_status=response.status_code)
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise FetchError("UNSUPPORTED_CONTENT", "响应使用不受支持的正文编码", http_status=response.status_code)

    raw = _WireBody(response, max_bytes, deadline)
    with BufferedReader(raw) as wire:
        if encoding == "identity":
            return _read_limited(wire, max_bytes, response.status_code)
        try:
            with GzipFile(fileobj=wire) as decoded:
                body = _read_limited(decoded, max_bytes, response.status_code)
            if raw.remaining == max_bytes:
                raise BadGzipFile("Empty gzip stream")
            return body
        except (BadGzipFile, EOFError, zlib.error) as exc:
            raise FetchError("UNSUPPORTED_CONTENT", "gzip 响应正文无效或不完整", http_status=response.status_code) from exc


class Downloader:
    def __init__(self, safety: UrlSafetyGuard, user_agent: str) -> None:
        self._safety = safety
        self._user_agent = user_agent
        self._urls = UrlPolicy()

    def fetch(self, url: str, timeout_ms: int, max_html_bytes: int) -> FetchResult:
        return self.request(url, timeout_ms, max_html_bytes)

    def request(
        self, url: str, timeout_ms: int, max_bytes: int, *,
        robots: bool = False, before_send: Callable[[], None] | None = None,
        safety: UrlSafetyGuard | None = None,
    ) -> FetchResult:
        try:
            url = self._urls.normalize(url)
            addresses = (safety or self._safety).resolve(url)
        except ValueError as exc:
            raise FetchError("SCOPE_OR_IP_BLOCKED", str(exc)) from exc
        headers = {
            "Host": urlsplit(url).netloc,
            "User-Agent": self._user_agent,
            "Accept-Encoding": "gzip, identity",
        }
        try:
            request = requests.Request("GET", url, headers=headers).prepare()
        except requests.RequestException as exc:
            raise FetchError("HTTP_CLIENT_ERROR", "无法构建 HTTP 请求") from exc
        if before_send is not None:
            before_send()
        seconds = timeout_ms / 1000
        deadline = monotonic() + seconds
        try:
            # Send through the adapter directly. No session redirection, cookies or environment proxy.
            with closing(_PinnedAdapter(addresses[0])) as adapter:
                with adapter.send(request, stream=True, verify=True, timeout=Timeout(total=seconds)) as response:
                    status = response.status_code
                    location = response.headers.get("Location") if status in _REDIRECTS else None
                    body = b""
                    if 200 <= status < 300 and not (robots and status in (204, 205)):
                        media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                        allowed = {"text/plain"} if robots else _HTML_TYPES
                        if media_type not in allowed:
                            raise FetchError("UNSUPPORTED_CONTENT", "响应内容类型不受支持", http_status=status)
                        body = _read_body(response, max_bytes, deadline)
                    return FetchResult(url, status, response.headers.copy(), body, location)
        except (requests.exceptions.Timeout, ReadTimeoutError) as exc:
            raise FetchError("REQUEST_TIMEOUT", "HTTP 请求超时", retryable=True) from exc
        except requests.exceptions.SSLError as exc:
            raise FetchError("CONNECTION_ERROR", "TLS 证书或连接验证失败") from exc
        except (requests.RequestException, HTTPError, OSError) as exc:
            raise FetchError("CONNECTION_ERROR", "HTTP 连接失败或响应中断", retryable=True) from exc


def follow_redirects(
    url: str, read: Callable[[str], FetchResult], urls: UrlPolicy,
) -> FetchResult:
    for hop in range(_MAX_REDIRECTS + 1):
        response = read(url)
        if response.status_code not in _REDIRECTS:
            return response
        if hop == _MAX_REDIRECTS or not response.redirect_location:
            break
        try:
            url = urls.normalize(response.redirect_location, url)
        except ValueError as exc:
            raise FetchError("SCOPE_OR_IP_BLOCKED", "重定向地址无效") from exc
    raise FetchError(
        "HTTP_CLIENT_ERROR", "重定向超过限制或缺少目标地址", http_status=response.status_code,
    )
