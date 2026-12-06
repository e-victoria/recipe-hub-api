import ipaddress
import socket
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

# A pasted link is fetched once, then handed to the assistant as plain text.
MAX_REDIRECTS = 3
MAX_BYTES = 1_000_000
MAX_TEXT = 20_000
TIMEOUT_SECONDS = 8
_REDIRECTS = {301, 302, 303, 307, 308}


class PageFetchError(Exception):
    """`detail` is a stable string safe to show to the client. It never includes a page body."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class Fetched:
    status: int
    headers: Mapping[str, str]
    body: bytes


Resolver = Callable[[str], list[str]]
Fetcher = Callable[[str], Fetched]


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = value.split("%", 1)[0].strip("[]")
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _is_blocked(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
    )


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def visible_text(body: bytes) -> str:
    parser = _VisibleText()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    return " ".join(parser.parts)[:MAX_TEXT]


def resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise PageFetchError("page unavailable") from error
    found: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in found:
            found.append(ip)
    return found


class _ReturnErrors(urllib.request.HTTPErrorProcessor):
    """Leave 3xx and 4xx responses alone so redirects can be checked one hop at a time."""

    def http_response(self, request: urllib.request.Request, response: object) -> object:
        return response

    https_response = http_response


def fetch_url(url: str) -> Fetched:
    request = urllib.request.Request(url, headers={"User-Agent": "RecipeHub/1.0"}, method="GET")
    opener = urllib.request.build_opener(_ReturnErrors)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_BYTES)
            return Fetched(response.status, dict(response.headers), body)
    except (TimeoutError, urllib.error.URLError, OSError):
        raise PageFetchError("page unavailable") from None


def _allowed_target(hostname: str, resolve: Resolver) -> None:
    """Resolve `hostname` and reject blocked addresses before anything is fetched."""
    try:
        ips = resolve(hostname)
    except PageFetchError:
        raise
    except OSError:
        raise PageFetchError("page unavailable") from None
    literal = _parse_ip(hostname)
    if literal is not None and _is_blocked(literal):
        raise PageFetchError("url not allowed")
    for ip in ips:
        addr = _parse_ip(ip)
        if addr is None or _is_blocked(addr):
            raise PageFetchError("url not allowed")
    if not ips and literal is None:
        raise PageFetchError("page unavailable")


def load_text(url: str, *, resolve: Resolver = resolve_host, fetch: Fetcher = fetch_url) -> str:
    """Visible text of an http(s) page, following at most 3 redirects.

    Each hop is resolved and rejected if it points at a loopback, private, link-local,
    multicast or unspecified address. Nothing is fetched for a rejected hop.
    """
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        parts = urlsplit(current)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise PageFetchError("url not allowed")
        _allowed_target(parts.hostname, resolve)
        try:
            fetched = fetch(current)
        except PageFetchError:
            raise
        except (TimeoutError, OSError):
            raise PageFetchError("page unavailable") from None
        if fetched.status in _REDIRECTS:
            if hop == MAX_REDIRECTS:
                raise PageFetchError("page unavailable")
            location = _header(fetched.headers, "location")
            if not location:
                raise PageFetchError("page unavailable")
            current = urljoin(current, location)
            continue
        if fetched.status != 200:
            raise PageFetchError("page unavailable")
        text = visible_text(fetched.body).strip()
        if not text:
            raise PageFetchError("page empty")
        return text
    raise PageFetchError("page unavailable")


class PageLoader:
    """What the import route calls. Tests replace this so they never touch the network."""

    def __init__(self, resolve: Resolver = resolve_host, fetch: Fetcher = fetch_url) -> None:
        self._resolve = resolve
        self._fetch = fetch

    def text(self, url: str) -> str:
        return load_text(url, resolve=self._resolve, fetch=self._fetch)


def get_page_loader() -> PageLoader:
    return PageLoader()
