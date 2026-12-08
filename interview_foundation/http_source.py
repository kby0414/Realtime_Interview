import ipaddress
import re
import socket
import ssl
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPConnection, HTTPException
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from protego import Protego


MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
MAX_REDIRECTS = 4
FETCH_TIMEOUT = 12.0
BOT = "RealtimeInterview"
REDIRECTS = {301, 302, 303, 307, 308}
WEB_MEDIA = {"text/html", "application/xhtml+xml", "text/plain"}
AUTH_QUERY_FIELDS = {
    "access_token", "api_key", "apikey", "auth", "authorization", "password", "signature", "token",
    "x-amz-credential", "x-amz-signature", "x-goog-credential", "x-goog-signature",
}
SPECIAL_NETS = tuple(ipaddress.ip_network(block) for block in (
    "192.0.0.0/24", "192.88.99.0/24", "2001::/23", "2002::/16",
))
GLOBAL_IPV6 = ipaddress.ip_network("2000::/3")
_dns_slots = BoundedSemaphore(4)


class CollectionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PublicURL:
    url: str
    origin: str
    host: str
    scheme: str
    port: int
    target: str


@dataclass(frozen=True)
class WebDocument:
    url: str
    body: bytes
    media_type: str
    charset: str | None


@dataclass(frozen=True)
class Reply:
    status: int
    headers: Message
    body: bytes = b""


def _public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    global_unicast = address.is_global and not (address.is_multicast or address.is_reserved)
    return (
        global_unicast
        and (address.version == 4 or address in GLOBAL_IPV6)
        and not any(address in block for block in SPECIAL_NETS)
    )


def parse_public_url(value: str) -> PublicURL:
    value = value.strip()
    try:
        if len(value) > 4096 or re.search(r"[\x00-\x20\x7f\\]|\s|%(?![0-9A-Fa-f]{2})", value):
            raise ValueError
        parts = urlsplit(value)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().removesuffix(".")
        if parts.scheme not in {"http", "https"} or not host or "%" in host or parts.netloc.endswith(":"):
            raise ValueError
        if parts.username is not None or parts.password is not None:
            raise CollectionError("url_credentials", "인증정보가 포함된 주소는 사용할 수 없습니다.")
        port = 443 if parts.scheme == "https" else 80
        if parts.port not in (None, port):
            raise CollectionError("blocked_port", "기본 HTTP·HTTPS 포트의 공개 주소를 입력하세요.")
        fragment_query = parts.fragment.rsplit("?", 1)[-1]
        if any(
            key.casefold() in AUTH_QUERY_FIELDS
            for segment in (parts.query, fragment_query)
            for key, _ in parse_qsl(segment, keep_blank_values=True, max_num_fields=256)
        ):
            raise CollectionError("url_credentials", "인증정보가 포함된 주소는 사용할 수 없습니다.")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
                raise CollectionError("blocked_address", "공개 인터넷 주소만 수집할 수 있습니다.")
            if len(host) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError
            url_host = host
        else:
            if not _public_ip(address):
                raise CollectionError("blocked_address", "공개 인터넷 주소만 수집할 수 있습니다.")
            url_host = f"[{host}]" if address.version == 6 else host
        origin = f"{parts.scheme}://{url_host}"
        safe = "/:@!$&'()*+,;=-._~%"
        target = quote(parts.path or "/", safe=safe)
        if "?" in value.partition("#")[0]:
            target += "?" + quote(parts.query, safe=safe + "?[]")
        fragment = "#" + quote(parts.fragment, safe=safe + "?[]") if parts.fragment else ""
        return PublicURL(origin + target + fragment, origin, host, parts.scheme, port, target)
    except (ValueError, UnicodeError) as exc:
        raise CollectionError("invalid_url", "올바른 HTTP 또는 HTTPS 채용공고 주소를 입력하세요.") from exc


def _time_left(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise CollectionError("timeout", "수집 시간이 초과되었습니다. 주소를 확인하거나 공고 내용을 직접 입력하세요.")
    return seconds


def _resolve(url: PublicURL, deadline: float) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(url.host)]
    except ValueError:
        pass
    if not _dns_slots.acquire(timeout=_time_left(deadline)):
        raise CollectionError("timeout", "주소 확인 시간이 초과되었습니다.")
    result = Queue(maxsize=1)

    def lookup() -> None:
        try:
            records = socket.getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
            result.put(list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records)))
        except (OSError, ValueError):
            result.put([])
        finally:
            _dns_slots.release()

    Thread(target=lookup, daemon=True).start()
    try:
        addresses = result.get(timeout=_time_left(deadline))
    except Empty as exc:
        raise CollectionError("timeout", "주소 확인 시간이 초과되었습니다.") from exc
    if not addresses:
        raise CollectionError("dns_failed", "사이트 주소를 확인할 수 없습니다.")
    if not all(_public_ip(address) for address in addresses):
        raise CollectionError("blocked_address", "사이트 주소가 공개 인터넷을 벗어난 대상으로 연결됩니다.")
    return addresses


class PinnedConnection(HTTPConnection):
    def __init__(self, url: PublicURL, address: ipaddress.IPv4Address | ipaddress.IPv6Address, deadline: float):
        super().__init__(url.host, url.port, timeout=_time_left(deadline))
        self.address = address
        self.deadline = deadline
        self.tls = url.scheme == "https"
        self.peer_socket: socket.socket | None = None

    def connect(self) -> None:
        family = socket.AF_INET6 if self.address.version == 6 else socket.AF_INET
        raw = socket.socket(family, socket.SOCK_STREAM)
        self.peer_socket = raw
        try:
            raw.settimeout(_time_left(self.deadline))
            raw.connect((str(self.address), self.port))
            peer = ipaddress.ip_address(raw.getpeername()[0])
            if peer != self.address or not _public_ip(peer):
                raise CollectionError("blocked_address", "실제 연결 대상이 검증한 공개 주소와 일치하지 않습니다.")
            raw.settimeout(_time_left(self.deadline))
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host) if self.tls else raw
            self.peer_socket = self.sock
        except Exception:
            raw.close()
            raise

    def abort(self) -> None:
        if self.peer_socket is not None:
            with suppress(OSError):
                self.peer_socket.shutdown(socket.SHUT_RDWR)


def _read_limited(response, limit: int, deadline: float) -> bytes:
    length = response.headers.get("Content-Length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 12:
            raise CollectionError("invalid_response", "응답 용량 정보를 확인할 수 없습니다.")
        if int(length) > limit:
            raise CollectionError("too_large", "수집 가능한 문서 용량을 초과했습니다.")
    content = bytearray()
    while len(content) <= limit:
        _time_left(deadline)
        part = response.read1(min(64 * 1024, limit + 1 - len(content)))
        if not part:
            if length is not None and len(content) != int(length) and not response.chunked:
                raise CollectionError("invalid_response", "문서 응답이 완료되기 전에 연결이 끝났습니다.")
            return bytes(content)
        content.extend(part)
    raise CollectionError("too_large", "수집 가능한 문서 용량을 초과했습니다.")


def _request(url: PublicURL, deadline: float, limit: int, allowed_media: set[str]) -> Reply:
    addresses = _resolve(url, deadline)
    failure = None
    for address in addresses:
        with closing(PinnedConnection(url, address, deadline)) as connection:
            timer = Timer(_time_left(deadline), connection.abort)
            timer.daemon = True
            timer.start()
            try:
                connection.request("GET", url.target, headers={
                    "User-Agent": f"{BOT}/1.0", "Accept": ", ".join(sorted(allowed_media)),
                    "Accept-Encoding": "identity", "Connection": "close",
                })
                with connection.getresponse() as response:
                    _time_left(deadline)
                    if response.status != 200:
                        return Reply(response.status, response.headers)
                    media = response.headers.get_content_type()
                    encoding = response.headers.get("Content-Encoding", "identity").lower()
                    if "Content-Type" not in response.headers or media not in allowed_media or encoding not in {"identity", ""}:
                        raise CollectionError("unsupported_content", "지원하는 형식의 공개 문서 응답이 아닙니다.")
                    body = _read_limited(response, limit, deadline)
                    _time_left(deadline)
                    return Reply(response.status, response.headers, body)
            except (OSError, HTTPException) as exc:
                _time_left(deadline)
                if isinstance(exc, TimeoutError):
                    raise CollectionError("timeout", "사이트 응답 시간이 초과되었습니다.") from exc
                failure = exc
            finally:
                timer.cancel()
    raise CollectionError("connection_failed", "사이트에 안전하게 연결할 수 없습니다. 공고 내용을 직접 입력할 수 있습니다.") from failure


def _follow(
    start: PublicURL, deadline: float, limit: int, allowed_media: set[str],
    allowed: Callable[[PublicURL], None] | None = None,
) -> tuple[PublicURL, Reply]:
    current = start
    seen = set()
    for hop in range(MAX_REDIRECTS + 1):
        if current.origin + current.target in seen:
            break
        seen.add(current.origin + current.target)
        if allowed is not None:
            allowed(current)
        response = _request(current, deadline, limit, allowed_media)
        if response.status not in REDIRECTS:
            return current, response
        location = response.headers.get("Location")
        if not location or hop == MAX_REDIRECTS:
            break
        try:
            destination = urljoin(current.url, location)
        except ValueError as exc:
            raise CollectionError("invalid_url", "이동 대상의 주소 형식이 올바르지 않습니다.") from exc
        current = parse_public_url(destination)
    raise CollectionError("redirect_limit", "페이지 이동을 완료하지 못했습니다. 공고 내용을 직접 입력할 수 있습니다.")


def fetch_public(url: PublicURL) -> WebDocument:
    deadline = monotonic() + FETCH_TIMEOUT
    policies: dict[str, Protego | None] = {}

    def check_policy(target: PublicURL) -> None:
        if target.origin not in policies:
            robots_url = parse_public_url(target.origin + "/robots.txt")
            _, policy = _follow(robots_url, deadline, MAX_ROBOTS_BYTES, {"text/plain"})
            if policy.status == 200:
                policies[target.origin] = Protego.parse(policy.body.decode("utf-8-sig", errors="replace"))
            elif policy.status in {404, 410}:
                policies[target.origin] = None
            else:
                raise CollectionError("robots_unavailable", "사이트의 자동 수집 정책을 확인할 수 없습니다.")
        rules = policies[target.origin]
        if rules is not None and not rules.can_fetch(target.origin + target.target, BOT):
            raise CollectionError("robots_denied", "사이트의 자동 수집 정책에 따라 이 페이지를 수집할 수 없습니다.")

    final, reply = _follow(url, deadline, MAX_DOCUMENT_BYTES, WEB_MEDIA, check_policy)
    if reply.status != 200:
        code = "access_limited" if reply.status in {401, 403, 429} else "http_error"
        raise CollectionError(code, f"사이트가 문서를 제공하지 않았습니다(HTTP {reply.status}). 공고 내용을 직접 입력할 수 있습니다.")
    return WebDocument(final.url, reply.body, reply.headers.get_content_type(), reply.headers.get_content_charset())
