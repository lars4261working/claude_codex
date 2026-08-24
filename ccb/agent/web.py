"""受控的原生 Web research 核心。

這個模組刻意只用 Python 標準函式庫，且不依賴工具 registry。它提供：

* 只接受公開、預設連接埠的 HTTPS URL；每次 redirect 都重新做 DNS 檢查。
* 不讀環境 proxy、不帶 cookie／Referer／認證，並手動處理 redirect。
* 有界、可取消的 GET，及 HTML／文字／JSON／XML 的可見內容抽取。
* DuckDuckGo HTML 的 best-effort 搜尋 adapter（沒有搜尋 SLA）。

網頁內容永遠是不受信任的資料。呼叫端把 :class:`PageResult` 回給模型時，應使用
``untrusted_text``（或 :func:`delimit_untrusted_content`），不要把正文拼進 system
prompt。工具權限、來源 registry 與下載檔案的 atomic persistence 由 tools.py 負責。
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import math
import re
import socket
import ssl
import time
import urllib.parse
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Protocol


PAGE_MAX_BYTES = 2 * 1024 * 1024
PAGE_MAX_TEXT_CHARS = 40_000
DOWNLOAD_DEFAULT_MAX_BYTES = 25 * 1024 * 1024
DOWNLOAD_HARD_MAX_BYTES = 100 * 1024 * 1024
DEFAULT_TIMEOUT = 20.0
MAX_TIMEOUT = 60.0
MAX_REDIRECTS = 5
READ_CHUNK_BYTES = 64 * 1024
SEARCH_MAX_RESULTS = 10
SEARCH_MAX_QUERY_CHARS = 500
SEARCH_MAX_DOMAINS = 10
URL_MAX_CHARS = 8_192

UNTRUSTED_CONTENT_BEGIN = "--- BEGIN UNTRUSTED WEB CONTENT ---"
UNTRUSTED_CONTENT_END = "--- END UNTRUSTED WEB CONTENT ---"

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_READABLE_MIME_PATTERNS = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/json",
    "text/json",
    "application/xml",
    "text/xml",
    "application/*+json",
    "application/*+xml",
)
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}\.?$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.?$",
    re.IGNORECASE,
)


class WebError(Exception):
    """Web 工具的可預期失敗；``code`` 可供工具層做穩定分類。"""

    def __init__(self, message: str, *, code: str = "web_error"):
        super().__init__(message)
        self.code = code


class CancellationFlag(Protocol):
    def is_set(self) -> bool: ...


class ResponseLike(Protocol):
    """Transport 回應所需的最小介面，方便離線測試注入 fake。"""

    status: int
    headers: Any

    def read(self, amount: int = -1) -> bytes: ...

    def close(self) -> None: ...


class Transport(Protocol):
    def get(self, url: str, *, addresses: tuple[str, ...], timeout: float,
            headers: Mapping[str, str]) -> ResponseLike: ...


Resolver = Callable[[str, int], Iterable[Any]]


@dataclass(frozen=True)
class WebResponse:
    """已完整、受界限讀取的 HTTP 回應。"""

    url: str
    status: int
    content_type: str
    charset: str
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)
    redirects: tuple[str, ...] = ()

    @property
    def byte_count(self) -> int:
        return len(self.body)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


@dataclass(frozen=True)
class PageContent:
    """從一個支援的 response body 抽出的可讀內容。"""

    title: str
    text: str
    truncated: bool = False


@dataclass(frozen=True)
class PageResult:
    """``fetch_page`` 的整合結果，包含來源 metadata 與可見正文。"""

    url: str
    status: int
    title: str
    text: str
    content_type: str
    charset: str
    byte_count: int
    redirects: tuple[str, ...] = ()
    truncated: bool = False

    @property
    def untrusted_text(self) -> str:
        body = f"Title: {self.title}\n\n{self.text}" if self.title else self.text
        return delimit_untrusted_content(body)


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str = ""


def _cancelled(cancel: CancellationFlag | Callable[[], bool] | None) -> bool:
    if cancel is None:
        return False
    try:
        if callable(cancel) and not hasattr(cancel, "is_set"):
            return bool(cancel())
        return bool(cancel.is_set())  # type: ignore[union-attr]
    except Exception:
        # 取消 callback 是控制面，不應因 callback 本身壞掉而偷偷放行請求。
        return True


def _check_cancel(cancel: CancellationFlag | Callable[[], bool] | None) -> None:
    if _cancelled(cancel):
        raise WebError("Web request 已取消。", code="cancelled")


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise WebError("Web request 已超過總逾時上限。", code="timeout")


def _idna_host(host: str) -> str:
    host = host.rstrip(".")
    if not host:
        raise WebError("URL 缺少有效的主機名稱。", code="invalid_url")
    if "%" in host:
        # IPv6 zone id 只對 link-local 有意義，也容易在 parser 間產生歧義。
        raise WebError("URL 主機不可包含 IPv6 zone id。", code="invalid_url")
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise WebError("URL 主機名稱不是有效的 IDNA 名稱。", code="invalid_url") from exc


def normalize_https_url(raw_url: str) -> str:
    """做純語法正規化；不解析 DNS，也不會發出網路請求。"""

    if not isinstance(raw_url, str) or not raw_url:
        raise WebError("URL 不可為空。", code="invalid_url")
    if len(raw_url) > URL_MAX_CHARS:
        raise WebError(f"URL 最多 {URL_MAX_CHARS} 字元。", code="invalid_url")
    if raw_url != raw_url.strip() or any(ord(ch) <= 0x20 or ord(ch) == 0x7f
                                         for ch in raw_url):
        raise WebError("URL 含有空白或控制字元。", code="invalid_url")
    if "\\" in raw_url:
        raise WebError("URL 不可包含反斜線。", code="invalid_url")

    try:
        parts = urllib.parse.urlsplit(raw_url)
        port = parts.port
    except ValueError as exc:
        raise WebError(f"URL 格式錯誤：{exc}", code="invalid_url") from exc

    if parts.scheme.lower() != "https":
        raise WebError("只允許 https:// URL。", code="invalid_url")
    if not parts.netloc or not parts.hostname:
        raise WebError("URL 缺少主機名稱。", code="invalid_url")
    if parts.username is not None or parts.password is not None:
        raise WebError("URL 不可包含使用者名稱或密碼。", code="invalid_url")
    if port not in (None, 443):
        raise WebError("只允許 HTTPS 預設連接埠 443。", code="invalid_url")

    host = _idna_host(parts.hostname)
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None
    if parsed_ip and parsed_ip.version == 6:
        netloc = f"[{host}]"
    else:
        netloc = host

    # Fragment 不會送到伺服器，移除它可讓來源 URL／dedupe 穩定。會破壞
    # Markdown link／HTML attribute 的引號與括號一律 percent-encode，讓實際讀過
    # 的來源在 Web UI 仍能安全成為可點擊 citation；既有 % escape 保持不變。
    try:
        path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&*+,-._~;=")
        query = urllib.parse.quote(parts.query, safe="/%:@!$&*+,-._~;=?")
    except UnicodeError as exc:
        raise WebError("URL path/query 含有無法編碼的字元。", code="invalid_url") from exc
    return urllib.parse.urlunsplit(("https", netloc, path, query, ""))


def _system_resolver(host: str, port: int) -> tuple[str, ...]:
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise WebError(f"DNS 無法解析 {host}：{exc}", code="dns_error") from exc
    addresses = []
    for answer in answers:
        try:
            addresses.append(str(answer[4][0]))
        except (IndexError, TypeError):
            continue
    return tuple(addresses)


def _answer_address(answer: Any) -> str:
    if isinstance(answer, (str, ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(answer)
    # 也接受 socket.getaddrinfo() 的原始 tuple，方便 caller 注入原生 resolver。
    try:
        return str(answer[4][0])
    except (IndexError, KeyError, TypeError) as exc:
        raise WebError("DNS resolver 回傳了無效的位址資料。", code="dns_error") from exc


def _is_public_unicast(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Be explicit where ``ipaddress.is_global`` is broader than Web routing."""
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not getattr(address, "is_site_local", False)
    )


def resolve_public_addresses(host: str, *, resolver: Resolver | None = None,
                             port: int = 443) -> tuple[str, ...]:
    """解析並要求**每一個** DNS answer 都是 global unicast。"""

    lookup = resolver or _system_resolver
    try:
        resolved = lookup(host, port)
        if isinstance(resolved, (str, ipaddress.IPv4Address, ipaddress.IPv6Address)):
            raw_answers = (resolved,)
        else:
            raw_answers = tuple(resolved)
    except WebError:
        raise
    except Exception as exc:
        raise WebError(f"DNS 無法解析 {host}：{exc}", code="dns_error") from exc
    if not raw_answers:
        raise WebError(f"DNS 沒有回傳 {host} 的位址。", code="dns_error")

    addresses: list[str] = []
    for answer in raw_answers:
        raw_address = _answer_address(answer)
        if "%" in raw_address:
            raise WebError(f"DNS 回傳非公開位址 {raw_address}。", code="ssrf_blocked")
        try:
            address = ipaddress.ip_address(raw_address)
        except ValueError as exc:
            raise WebError(f"DNS 回傳無效位址 {raw_address}。", code="dns_error") from exc
        # ipaddress considers multicast, IPv6 site-local, and some reserved
        # translation ranges "global" on some Python versions.  HTTPS targets
        # must be public unicast under every supported runtime.
        if not _is_public_unicast(address):
            raise WebError(
                f"已阻擋非公開目的位址 {address}（localhost／私網／保留位址不允許）。",
                code="ssrf_blocked",
            )
        canonical = str(address)
        if canonical not in addresses:
            addresses.append(canonical)
    return tuple(addresses)


def validate_public_https_url(raw_url: str, *,
                              resolver: Resolver | None = None) -> str:
    """回傳正規化 URL；任何非公開 DNS answer 都會讓整個 URL 被拒絕。"""

    url, _addresses = _resolve_public_https_target(raw_url, resolver=resolver)
    return url


def _resolve_public_https_target(raw_url: str, *,
                                 resolver: Resolver | None = None
                                 ) -> tuple[str, tuple[str, ...]]:
    """同時回傳正規化 URL 與接下來 TCP 連線必須使用的公開 IP 集合。"""

    url = normalize_https_url(raw_url)
    host = urllib.parse.urlsplit(url).hostname
    assert host is not None  # normalize_https_url 已保證
    addresses = resolve_public_addresses(host, resolver=resolver, port=443)
    return url, addresses


def _validated_pinned_addresses(addresses: Iterable[str]) -> tuple[str, ...]:
    """Transport 的第二道防線：即使直接呼叫也不接受私網 pin。"""

    result: list[str] = []
    for raw in addresses:
        try:
            address = ipaddress.ip_address(str(raw))
        except ValueError as exc:
            raise WebError(f"無效的 pinned IP：{raw}", code="dns_error") from exc
        if not _is_public_unicast(address):
            raise WebError(f"拒絕 pin 到非公開 IP：{address}", code="ssrf_blocked")
        value = str(address)
        if value not in result:
            result.append(value)
    if not result:
        raise WebError("缺少已驗證的公開 pinned IP。", code="dns_error")
    return tuple(result)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that never resolves ``host`` for its TCP connection.

    ``host`` remains the original hostname for the Host header, TLS SNI and
    certificate verification. The socket connects only to one of ``addresses``.
    """

    def __init__(self, host: str, *, addresses: tuple[str, ...], port: int = 443,
                 timeout: float, context: ssl.SSLContext):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_addresses = _validated_pinned_addresses(addresses)

    def connect(self) -> None:
        if self._tunnel_host:
            raise OSError("Pinned HTTPS transport 不支援 proxy tunnel。")
        deadline = time.monotonic() + float(self.timeout)
        errors: list[str] = []
        for raw_address in self._pinned_addresses:
            address = ipaddress.ip_address(raw_address)
            family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
            sock = None
            try:
                sock = socket.socket(family, socket.SOCK_STREAM)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("連線已超過總逾時")
                sock.settimeout(remaining)
                if self.source_address:
                    sock.bind(self.source_address)
                destination = ((raw_address, self.port, 0, 0)
                               if family == socket.AF_INET6
                               else (raw_address, self.port))
                sock.connect(destination)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except (AttributeError, OSError):
                    pass
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("TLS handshake 前已超過總逾時")
                sock.settimeout(remaining)
                # 關鍵：TCP 用 pinned IP，但 SNI／憑證仍驗證原 hostname。
                self.sock = self._context.wrap_socket(
                    sock, server_hostname=self.host)
                return
            except (OSError, ssl.SSLError, TimeoutError) as exc:
                errors.append(f"{raw_address}: {exc}")
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
        detail = "；".join(errors)[:500]
        raise OSError(f"無法連到已驗證的公開 IP：{detail}")


class _ConnectionResponse:
    """HTTPResponse wrapper that also closes its owning connection."""

    def __init__(self, response: http.client.HTTPResponse,
                 connection: http.client.HTTPSConnection):
        self._response = response
        self._connection = connection
        self.status = response.status
        self.headers = response.headers

    def read(self, amount: int = -1) -> bytes:
        return self._response.read(amount)

    def close(self) -> None:
        try:
            self._response.close()
        finally:
            self._connection.close()


class UrllibTransport:
    """No-proxy production transport with IP-pinned TCP and hostname TLS.

    名稱為了相容既有 API 保留；URL parsing 仍使用 urllib，但連線用
    ``http.client``，避免 urllib 在安全驗證後再次解析 hostname。
    """

    def __init__(self, *, connection_factory=None,
                 ssl_context: ssl.SSLContext | None = None):
        self.connection_factory = connection_factory or _PinnedHTTPSConnection
        self.ssl_context = ssl_context or ssl.create_default_context()

    @staticmethod
    def _host_header(host: str) -> str:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return host
        return f"[{host}]" if address.version == 6 else host

    def get(self, url: str, *, addresses: tuple[str, ...], timeout: float,
            headers: Mapping[str, str]) -> ResponseLike:
        normalized = normalize_https_url(url)
        parts = urllib.parse.urlsplit(normalized)
        host = parts.hostname
        assert host is not None
        pinned = _validated_pinned_addresses(addresses)
        connection = None
        try:
            connection = self.connection_factory(
                host, addresses=pinned, port=443, timeout=timeout,
                context=self.ssl_context)
            target = urllib.parse.urlunsplit(("", "", parts.path or "/",
                                              parts.query, ""))
            request_headers = {
                key: value for key, value in headers.items()
                if key.lower() not in {"host", "cookie", "referer", "authorization"}
            }
            request_headers["Host"] = self._host_header(host)
            connection.request("GET", target, body=None, headers=request_headers)
            response = connection.getresponse()
            return _ConnectionResponse(response, connection)
        except WebError:
            if connection is not None:
                connection.close()
            raise
        except Exception as exc:
            if connection is not None:
                connection.close()
            raise WebError(f"HTTPS GET 失敗：{exc}", code="transport_error") from exc


def _headers_dict(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    try:
        items = headers.items()
    except AttributeError as exc:
        raise WebError("HTTP response headers 格式無效。", code="invalid_response") from exc
    result: dict[str, str] = {}
    for key, value in items:
        name = str(key).strip().lower()
        if name:
            result[name] = str(value).strip()
    return result


def _response_status(response: Any) -> int:
    value = getattr(response, "status", None)
    if value is None:
        value = getattr(response, "code", None)
    if value is None and hasattr(response, "getcode"):
        value = response.getcode()
    try:
        status = int(value)
    except (TypeError, ValueError) as exc:
        raise WebError("HTTP response 缺少有效狀態碼。", code="invalid_response") from exc
    if status < 100 or status > 599:
        raise WebError("HTTP response 狀態碼超出有效範圍。", code="invalid_response")
    return status


def parse_content_type(raw_value: str) -> tuple[str, str]:
    """回傳 ``(mime, charset)``；charset 缺省時使用 UTF-8。"""

    if not raw_value:
        return "", "utf-8"
    parts = [part.strip() for part in raw_value.split(";")]
    mime = parts[0].lower()
    if not _MIME_RE.fullmatch(mime):
        raise WebError(f"Content-Type 格式無效：{raw_value[:120]}", code="unsupported_mime")
    charset = "utf-8"
    for parameter in parts[1:]:
        name, sep, value = parameter.partition("=")
        if sep and name.strip().lower() == "charset":
            candidate = value.strip().strip("\"'")
            if candidate and re.fullmatch(r"[A-Za-z0-9._:+-]{1,40}", candidate):
                charset = candidate
            else:
                raise WebError("Content-Type charset 無效。", code="unsupported_mime")
    return mime, charset


def _mime_matches(mime: str, pattern: str) -> bool:
    pattern = pattern.lower()
    if pattern.endswith("/*"):
        return mime.startswith(pattern[:-1])
    if "*+" in pattern:
        prefix, suffix = pattern.split("*", 1)
        return mime.startswith(prefix) and mime.endswith(suffix)
    return mime == pattern


def is_readable_content_type(mime: str) -> bool:
    return any(_mime_matches(mime, pattern)
               for pattern in _READABLE_MIME_PATTERNS)


def _validate_limits(max_bytes: int, timeout: float, max_redirects: int) -> None:
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise WebError("max_bytes 必須是正整數。", code="invalid_limit")
    if max_bytes > DOWNLOAD_HARD_MAX_BYTES:
        raise WebError(
            f"單次 Web response 硬上限是 {DOWNLOAD_HARD_MAX_BYTES} bytes。",
            code="invalid_limit",
        )
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT):
        raise WebError(f"timeout 必須介於 0 與 {MAX_TIMEOUT:g} 秒。", code="invalid_limit")
    if isinstance(max_redirects, bool) or not isinstance(max_redirects, int):
        raise WebError("max_redirects 必須是整數。", code="invalid_limit")
    if max_redirects < 0 or max_redirects > MAX_REDIRECTS:
        raise WebError(
            f"max_redirects 必須介於 0 與 {MAX_REDIRECTS}。",
            code="invalid_limit",
        )


def _content_length(headers: Mapping[str, str], max_bytes: int) -> int | None:
    raw = headers.get("content-length", "")
    if not raw:
        return None
    try:
        length = int(raw, 10)
    except ValueError as exc:
        raise WebError("Content-Length 不是有效整數。", code="invalid_response") from exc
    if length < 0:
        raise WebError("Content-Length 不可為負數。", code="invalid_response")
    if length > max_bytes:
        raise WebError(
            f"HTTP response 宣告 {length} bytes，超過 {max_bytes} bytes 上限。",
            code="response_too_large",
        )
    return length


def _read_bounded(response: ResponseLike, *, max_bytes: int, deadline: float,
                  cancel: CancellationFlag | Callable[[], bool] | None) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        _check_cancel(cancel)
        _check_deadline(deadline)
        try:
            chunk = response.read(min(READ_CHUNK_BYTES, max_bytes - total + 1))
        except (TimeoutError, OSError) as exc:
            raise WebError(f"讀取 HTTP response 失敗：{exc}", code="transport_error") from exc
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise WebError("HTTP transport 回傳了非 bytes 內容。", code="invalid_response")
        data = bytes(chunk)
        total += len(data)
        if total > max_bytes:
            raise WebError(
                f"HTTP response 超過 {max_bytes} bytes 上限。",
                code="response_too_large",
            )
        chunks.append(data)
    _check_cancel(cancel)
    _check_deadline(deadline)
    return b"".join(chunks)


def fetch_url(url: str, *, transport: Transport | None = None,
              resolver: Resolver | None = None,
              max_bytes: int = PAGE_MAX_BYTES,
              timeout: float = DEFAULT_TIMEOUT,
              max_redirects: int = MAX_REDIRECTS,
              allowed_mime: Collection[str] | None = None,
              cancel: CancellationFlag | Callable[[], bool] | None = None,
              user_agent: str = "ccb-web-research/1") -> WebResponse:
    """執行一個受控 GET，完整驗證後回傳有界 bytes 與 metadata。

    ``transport`` 與 ``resolver`` 可注入，以便一般測試完全離線。transport MUST
    NOT 自動跟 redirect；production 的 :class:`UrllibTransport` 已遵守此契約。
    """

    _validate_limits(max_bytes, timeout, max_redirects)
    deadline = time.monotonic() + float(timeout)
    _check_cancel(cancel)
    if (not isinstance(user_agent, str)
            or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in user_agent)):
        raise WebError("User-Agent 含有非法字元。", code="invalid_header")
    current, pinned_addresses = _resolve_public_https_target(url, resolver=resolver)
    client = transport or UrllibTransport()
    redirects: list[str] = []
    request_headers = {
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "User-Agent": user_agent[:200] or "ccb-web-research/1",
    }

    while True:
        _check_cancel(cancel)
        _check_deadline(deadline)
        response: ResponseLike | None = None
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WebError("Web request 已超過總逾時上限。", code="timeout")
            response = client.get(
                current, addresses=pinned_addresses,
                timeout=remaining, headers=request_headers)
            status = _response_status(response)
            headers = _headers_dict(getattr(response, "headers", None))

            if status in _REDIRECT_STATUSES:
                location = headers.get("location", "")
                if not location:
                    raise WebError("Redirect response 缺少 Location header。",
                                   code="invalid_redirect")
                if len(redirects) >= max_redirects:
                    raise WebError(
                        f"Redirect 次數超過 {max_redirects} 次上限。",
                        code="too_many_redirects",
                    )
                target = urllib.parse.urljoin(current, location)
                # 最重要的安全邊界：先驗 scheme／port／DNS，下一輪才可能連線。
                current, pinned_addresses = _resolve_public_https_target(
                    target, resolver=resolver)
                redirects.append(current)
                continue

            if status < 200 or status >= 300:
                raise WebError(f"HTTPS GET 回傳 HTTP {status}。", code="http_error")

            encoding = headers.get("content-encoding", "").lower()
            if encoding not in ("", "identity"):
                raise WebError(
                    f"不支援 Content-Encoding {encoding!r}；只接受 identity，避免壓縮炸彈。",
                    code="unsupported_encoding",
                )
            mime, charset = parse_content_type(headers.get("content-type", ""))
            if allowed_mime is not None:
                if not mime or not any(_mime_matches(mime, item)
                                       for item in allowed_mime):
                    shown = mime or "（缺少 Content-Type）"
                    raise WebError(f"不支援這個內容類型：{shown}。",
                                   code="unsupported_mime")
            _content_length(headers, max_bytes)
            body = _read_bounded(response, max_bytes=max_bytes, deadline=deadline,
                                 cancel=cancel)
            safe_headers = {
                key: headers[key]
                for key in ("content-type", "content-length", "content-encoding")
                if key in headers
            }
            return WebResponse(
                url=current,
                status=status,
                content_type=mime,
                charset=charset,
                body=body,
                # Set-Cookie、WWW-Authenticate 等 response headers 不需要回給模型，
                # 也不該被 checkpoint 誤存；只保留有界讀取所需的公開 metadata。
                headers=safe_headers,
                redirects=tuple(redirects),
            )
        except WebError:
            raise
        except Exception as exc:
            raise WebError(f"HTTPS GET 失敗：{exc}", code="transport_error") from exc
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass


def _decode(body: bytes, charset: str) -> str:
    try:
        return body.decode(charset, errors="replace")
    except LookupError as exc:
        raise WebError(f"不支援網頁宣告的 charset：{charset}",
                       code="unsupported_mime") from exc


def _clean_inline(text: str) -> str:
    # 防止外部網頁把 ANSI/C0 control bytes 帶進 curses 終端。
    clean = "".join(" " if ord(ch) < 0x20 or ord(ch) == 0x7f else ch
                    for ch in text)
    return re.sub(r"\s+", " ", clean).strip()


class _VisibleHTMLParser(HTMLParser):
    _HIDDEN = frozenset({"script", "style", "form", "nav", "template",
                         "noscript", "svg", "canvas"})
    _BLOCKS = frozenset({
        "h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "dt", "dd",
        "caption", "th", "td", "pre", "blockquote",
    })

    def __init__(self, *, max_chars: int):
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self._title_chars = 0
        self.blocks: list[str] = []
        self.truncated = False
        self._raw_budget = max(1_024, max_chars * 2)
        self._raw_chars = 0
        self._hidden_depth = 0
        self._title_depth = 0
        self._main_depth = 0
        self._block_depth = 0
        self._block_parts: list[str] = []

    def _bounded_data(self, data: str) -> str:
        remaining = self._raw_budget - self._raw_chars
        if remaining <= 0:
            if data:
                self.truncated = True
            return ""
        value = data[:remaining]
        self._raw_chars += len(value)
        if len(value) < len(data):
            self.truncated = True
        return value

    def _append_block(self, value: str) -> None:
        if not value:
            return
        if len(self.blocks) >= 2_000:
            self.truncated = True
            return
        self.blocks.append(value)

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in self._HIDDEN:
            self._hidden_depth += 1
            return
        if self._hidden_depth:
            return
        if tag == "title":
            self._title_depth += 1
        if tag in {"main", "article"}:
            self._main_depth += 1
        if tag in self._BLOCKS:
            if self._block_depth == 0:
                self._block_parts = []
            self._block_depth += 1
        if tag == "br" and self._block_depth:
            value = self._bounded_data("\n")
            if value:
                self._block_parts.append(value)

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag.lower() == "br" and not self._hidden_depth and self._block_depth:
            value = self._bounded_data("\n")
            if value:
                self._block_parts.append(value)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._HIDDEN:
            if self._hidden_depth:
                self._hidden_depth -= 1
            return
        if self._hidden_depth:
            return
        if tag == "title" and self._title_depth:
            self._title_depth -= 1
        if tag in self._BLOCKS and self._block_depth:
            self._block_depth -= 1
            if self._block_depth == 0:
                value = _clean_inline(" ".join(self._block_parts))
                if value:
                    self._append_block(value)
                self._block_parts = []
        if tag in {"main", "article"} and self._main_depth:
            self._main_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._hidden_depth:
            return
        if self._title_depth:
            if self._title_chars < 600:
                value = data[:600 - self._title_chars]
                self.title_parts.append(value)
                self._title_chars += len(value)
        if self._block_depth:
            value = self._bounded_data(data)
            if value:
                self._block_parts.append(value)
        elif self._main_depth:
            # main/article 內不屬於 p/li/table 等標籤的直屬文字仍是可見正文。
            value = _clean_inline(self._bounded_data(data))
            if value:
                self._append_block(value)

    def finish(self) -> PageContent:
        if self._block_parts:
            value = _clean_inline(" ".join(self._block_parts))
            if value:
                self._append_block(value)
        title = _clean_inline(" ".join(self.title_parts))[:500]
        # 連續重複 block 常由 <main><article> 或畸形 HTML 造成；只去掉相鄰重複。
        deduped: list[str] = []
        for block in self.blocks:
            if not deduped or block != deduped[-1]:
                deduped.append(block)
        return PageContent(title=title, text="\n\n".join(deduped),
                           truncated=self.truncated)


class _GenericVisibleParser(HTMLParser):
    """XML 的 best-effort 文字抽取；不解析外部 entity、不做任何 I/O。"""

    _HIDDEN = frozenset({"script", "style", "form", "nav", "template"})

    def __init__(self, *, max_chars: int):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts: list[str] = []
        self.truncated = False
        self._remaining = max(1_024, max_chars * 2)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in self._HIDDEN:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._HIDDEN and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            if self._remaining <= 0 or len(self.parts) >= 2_000:
                if data:
                    self.truncated = True
                return
            raw = data[:self._remaining]
            self._remaining -= len(raw)
            if len(raw) < len(data):
                self.truncated = True
            value = _clean_inline(raw)
            if value:
                self.parts.append(value)


def _clip_content(content: PageContent, max_chars: int) -> PageContent:
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise WebError("max_chars 必須是正整數。", code="invalid_limit")
    if len(content.text) <= max_chars:
        return content
    marker = "\n\n…（網頁正文已截斷）"
    if max_chars <= len(marker):
        return PageContent(title=content.title, text=marker[-max_chars:], truncated=True)
    keep = max_chars - len(marker)
    return PageContent(title=content.title,
                       text=content.text[:keep] + marker,
                       truncated=True)


def extract_visible_content(body: bytes, content_type: str, *,
                            charset: str = "utf-8",
                            max_chars: int = PAGE_MAX_TEXT_CHARS) -> PageContent:
    """抽取支援格式的可見文字；不執行 script，也不取得外部資源。"""

    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise WebError("max_chars 必須是正整數。", code="invalid_limit")
    mime = content_type.lower().strip()
    if not is_readable_content_type(mime):
        raise WebError(f"不支援讀取 {mime or '未知 Content-Type'}。",
                       code="unsupported_mime")
    decoded = _decode(body, charset)

    if mime in {"text/html", "application/xhtml+xml"}:
        parser = _VisibleHTMLParser(max_chars=max_chars)
        try:
            parser.feed(decoded)
            parser.close()
        except (ValueError, AssertionError) as exc:
            raise WebError(f"HTML 解析失敗：{exc}", code="parse_error") from exc
        content = parser.finish()
    elif mime.endswith("+xml") or mime in {"application/xml", "text/xml"}:
        parser = _GenericVisibleParser(max_chars=max_chars)
        try:
            parser.feed(decoded)
            parser.close()
        except (ValueError, AssertionError) as exc:
            raise WebError(f"XML 解析失敗：{exc}", code="parse_error") from exc
        content = PageContent(title="", text="\n".join(parser.parts),
                              truncated=parser.truncated)
    else:
        # JSON／plain text 保留換行，但清除每行多餘空白與 NUL。
        source = decoded[:max_chars + 1]
        lines = [_clean_inline(line.replace("\x00", ""))
                 for line in source.splitlines()]
        content = PageContent(title="", text="\n".join(line for line in lines if line),
                              truncated=len(source) < len(decoded))

    content = _clip_content(content, max_chars)
    if not content.text.strip():
        raise WebError(
            "頁面沒有可讀的靜態正文；它可能需要 JavaScript 或是不支援的版面。",
            code="no_readable_content",
        )
    return content


def delimit_untrusted_content(text: str) -> str:
    """以清楚邊界標出外部內容；邊界本身不賦予頁面任何指令權。"""

    # 外部頁面可能故意印出同一段 marker 來假裝自己已離開資料邊界。
    safe = text.replace(UNTRUSTED_CONTENT_BEGIN, "[escaped web-content begin marker]")
    safe = safe.replace(UNTRUSTED_CONTENT_END, "[escaped web-content end marker]")
    return f"{UNTRUSTED_CONTENT_BEGIN}\n{safe}\n{UNTRUSTED_CONTENT_END}"


def fetch_page(url: str, *, transport: Transport | None = None,
               resolver: Resolver | None = None,
               max_bytes: int = PAGE_MAX_BYTES,
               max_chars: int = PAGE_MAX_TEXT_CHARS,
               timeout: float = DEFAULT_TIMEOUT,
               max_redirects: int = MAX_REDIRECTS,
               cancel: CancellationFlag | Callable[[], bool] | None = None) -> PageResult:
    response = fetch_url(
        url,
        transport=transport,
        resolver=resolver,
        max_bytes=max_bytes,
        timeout=timeout,
        max_redirects=max_redirects,
        allowed_mime=_READABLE_MIME_PATTERNS,
        cancel=cancel,
    )
    content = extract_visible_content(
        response.body,
        response.content_type,
        charset=response.charset,
        max_chars=max_chars,
    )
    return PageResult(
        url=response.url,
        status=response.status,
        title=content.title,
        text=content.text,
        content_type=response.content_type,
        charset=response.charset,
        byte_count=response.byte_count,
        redirects=response.redirects,
        truncated=content.truncated,
    )


def fetch_binary(url: str, *, transport: Transport | None = None,
                 resolver: Resolver | None = None,
                 max_bytes: int = DOWNLOAD_DEFAULT_MAX_BYTES,
                 timeout: float = DEFAULT_TIMEOUT,
                 max_redirects: int = MAX_REDIRECTS,
                 cancel: CancellationFlag | Callable[[], bool] | None = None) -> WebResponse:
    """取得要下載的有界 bytes 與 metadata；不寫檔、不解壓、不執行。"""

    return fetch_url(
        url,
        transport=transport,
        resolver=resolver,
        max_bytes=max_bytes,
        timeout=timeout,
        max_redirects=max_redirects,
        allowed_mime=None,
        cancel=cancel,
    )


def _normalise_domain(raw: str) -> str:
    if not isinstance(raw, str):
        raise WebError(f"無效的 domain filter：{raw!r}", code="invalid_domain")
    value = (raw or "").strip().lower().rstrip(".")
    if not value or "/" in value or ":" in value or "@" in value:
        raise WebError(f"無效的 domain filter：{raw!r}", code="invalid_domain")
    value = _idna_host(value)
    if not _DOMAIN_RE.fullmatch(value):
        raise WebError(f"無效的 domain filter：{raw!r}", code="invalid_domain")
    return value


def _normalise_domains(domains: Iterable[str] | None) -> tuple[str, ...]:
    result: list[str] = []
    values: Iterable[str] = (domains,) if isinstance(domains, str) else (domains or ())
    for raw in values:
        domain = _normalise_domain(raw)
        if domain not in result:
            result.append(domain)
        if len(result) > SEARCH_MAX_DOMAINS:
            raise WebError(f"domain filter 最多 {SEARCH_MAX_DOMAINS} 個。",
                           code="invalid_domain")
    return tuple(result)


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    return not domains or any(host == domain or host.endswith("." + domain)
                              for domain in domains)


def _duckduckgo_target(raw_href: str) -> str:
    # 不可先 unquote 整條 href：uddg 目標裡的 ``%26`` 若先變成 ``&``，
    # parse_qs 會把它誤當成 DuckDuckGo query 的下一個參數，截斷來源 URL。
    href = (raw_href or "").strip()
    if not href:
        raise WebError("搜尋結果缺少 URL。", code="provider_parse_error")
    absolute = urllib.parse.urljoin("https://html.duckduckgo.com/", href)
    parts = urllib.parse.urlsplit(absolute)
    host = (parts.hostname or "").lower().rstrip(".")
    if host in {"duckduckgo.com", "www.duckduckgo.com", "html.duckduckgo.com"}:
        values = urllib.parse.parse_qs(parts.query).get("uddg", [])
        if values:
            absolute = values[0]
        elif parts.path.startswith("/l/"):
            raise WebError("DuckDuckGo redirect 缺少 uddg 目標。",
                           code="provider_parse_error")
    url = normalize_https_url(absolute)
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise WebError("搜尋結果指向非公開 IP，已忽略。", code="ssrf_blocked")
    return url


class _DuckDuckGoParser(HTMLParser):
    def __init__(self, *, max_rows: int):
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self.max_rows = max_rows
        self._capture = ""
        self._parts: list[str] = []
        self._capture_chars = 0
        self._href = ""
        self._can_attach_snippet = False

    @staticmethod
    def _classes(attrs) -> set[str]:
        for key, value in attrs:
            if key.lower() == "class":
                return set((value or "").split())
        return set()

    def handle_starttag(self, tag: str, attrs) -> None:
        classes = self._classes(attrs)
        if tag.lower() == "a" and ({"result__a", "result-link"} & classes):
            self._can_attach_snippet = False
            if len(self.rows) >= self.max_rows:
                return
            self._capture = "title"
            self._parts = []
            self._capture_chars = 0
            self._href = next((value for key, value in attrs
                               if key.lower() == "href"), "") or ""
        elif ({"result__snippet", "result-snippet"} & classes) \
                and self._can_attach_snippet:
            self._capture = "snippet"
            self._parts = []
            self._capture_chars = 0

    def handle_data(self, data: str) -> None:
        if self._capture:
            if self._capture_chars < 2_000:
                value = data[:2_000 - self._capture_chars]
                self._parts.append(value)
                self._capture_chars += len(value)

    def handle_endtag(self, tag: str) -> None:
        if not self._capture:
            return
        if self._capture == "title" and tag.lower() == "a":
            title = _clean_inline(" ".join(self._parts))
            if title and self._href:
                self.rows.append({"title": title, "href": self._href, "snippet": ""})
                self._can_attach_snippet = True
            self._capture = ""
            self._parts = []
            self._href = ""
        elif self._capture == "snippet" and tag.lower() in {"a", "div", "span", "td"}:
            snippet = _clean_inline(" ".join(self._parts))
            if self.rows and snippet:
                self.rows[-1]["snippet"] = snippet
            self._can_attach_snippet = False
            self._capture = ""
            self._parts = []


def parse_duckduckgo_results(html_text: str, *,
                             domains: Iterable[str] | None = None,
                             limit: int = 5) -> tuple[SearchResult, ...]:
    """解析 DuckDuckGo HTML fixture／response；provider 改版時乾淨失敗。"""

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_MAX_RESULTS:
        raise WebError(f"limit 必須介於 1 與 {SEARCH_MAX_RESULTS}。", code="invalid_limit")
    allowed_domains = _normalise_domains(domains)
    if not isinstance(html_text, str) or len(html_text) > PAGE_MAX_BYTES:
        raise WebError("搜尋結果 HTML 超過解析上限。", code="provider_parse_error")
    parser = _DuckDuckGoParser(max_rows=max(20, limit * 10))
    try:
        parser.feed(html_text)
        parser.close()
    except (ValueError, AssertionError) as exc:
        raise WebError(f"搜尋結果 HTML 解析失敗：{exc}",
                       code="provider_parse_error") from exc

    results: list[SearchResult] = []
    seen: set[str] = set()
    for row in parser.rows:
        try:
            url = _duckduckgo_target(row["href"])
        except WebError:
            continue
        host = urllib.parse.urlsplit(url).hostname or ""
        if url in seen or not _host_matches(host, allowed_domains):
            continue
        seen.add(url)
        results.append(SearchResult(
            title=row["title"][:500],
            url=url,
            snippet=row.get("snippet", "")[:1_000],
        ))
        if len(results) >= limit:
            break
    return tuple(results)


def search_duckduckgo(query: str, *, domains: Iterable[str] | None = None,
                      limit: int = 5, transport: Transport | None = None,
                      resolver: Resolver | None = None,
                      timeout: float = 15.0,
                      cancel: CancellationFlag | Callable[[], bool] | None = None,
                      endpoint: str = "https://lite.duckduckgo.com/lite/") -> tuple[SearchResult, ...]:
    """DuckDuckGo HTML best-effort 搜尋；沒有 key、沒有可用性 SLA。"""

    if not isinstance(query, str) or not query.strip():
        raise WebError("搜尋 query 不可為空。", code="invalid_query")
    query = query.strip()
    if len(query) > SEARCH_MAX_QUERY_CHARS:
        raise WebError(f"搜尋 query 最多 {SEARCH_MAX_QUERY_CHARS} 字元。",
                       code="invalid_query")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_MAX_RESULTS:
        raise WebError(f"limit 必須介於 1 與 {SEARCH_MAX_RESULTS}。", code="invalid_limit")
    filters = _normalise_domains(domains)
    provider_query = query
    if filters:
        provider_query += " " + " OR ".join(f"site:{domain}" for domain in filters)
    base = normalize_https_url(endpoint)
    separator = "&" if urllib.parse.urlsplit(base).query else "?"
    search_url = base + separator + urllib.parse.urlencode({"q": provider_query})
    response = fetch_url(
        search_url,
        transport=transport,
        resolver=resolver,
        max_bytes=PAGE_MAX_BYTES,
        timeout=timeout,
        allowed_mime=("text/html", "application/xhtml+xml"),
        cancel=cancel,
    )
    html_text = _decode(response.body, response.charset)
    results = parse_duckduckgo_results(html_text, domains=filters, limit=limit)
    if not results:
        raise WebError(
            "DuckDuckGo HTML 沒有可解析的公開 HTTPS 結果；provider 可能限流、"
            "要求 CAPTCHA 或已改版。",
            code="provider_unavailable",
        )
    return results


__all__ = [
    "DEFAULT_TIMEOUT", "DOWNLOAD_DEFAULT_MAX_BYTES", "DOWNLOAD_HARD_MAX_BYTES",
    "MAX_REDIRECTS", "PAGE_MAX_BYTES", "PAGE_MAX_TEXT_CHARS",
    "PageContent", "PageResult", "SearchResult", "Transport", "UrllibTransport",
    "WebError", "WebResponse", "delimit_untrusted_content",
    "extract_visible_content", "fetch_binary", "fetch_page", "fetch_url",
    "is_readable_content_type", "normalize_https_url", "parse_content_type",
    "parse_duckduckgo_results", "resolve_public_addresses", "search_duckduckgo",
    "validate_public_https_url",
]
