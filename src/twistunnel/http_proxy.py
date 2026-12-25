from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from urllib.parse import urlsplit

from .endpoints import SpecError, parse_host_port

MAX_HEADER_SIZE = 64 * 1024
HOP_BY_HOP_HEADERS = frozenset(
    {
        "proxy-authorization",
        "proxy-connection",
        "connection",
        "keep-alive",
    }
)

REASONS = {
    200: "Connection Established",
    400: "Bad Request",
    407: "Proxy Authentication Required",
    501: "Not Implemented",
    502: "Bad Gateway",
    504: "Gateway Timeout",
}


class HttpProxyError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

    def to_response(self) -> bytes:
        extra: list[tuple[str, str]] = []
        if self.status == 407:
            extra.append(("Proxy-Authenticate", 'Basic realm="twistunnel"'))
        return build_response(self.status, body=(self.message + "\n").encode("utf-8"), extra=extra)


@dataclass(frozen=True)
class ParsedHttpRequest:
    method: str
    target: str
    version: str
    raw_headers: tuple[tuple[str, bytes], ...]
    headers: dict[str, bytes]


@dataclass(frozen=True)
class HttpTarget:
    connect: bool
    host: str
    port: int
    path: str


def parse_request_head(head: bytes) -> ParsedHttpRequest:
    lines = head.split(b"\r\n")
    if not lines or not lines[0]:
        raise HttpProxyError(400, "empty request line")
    parts = lines[0].split(b" ")
    if len(parts) != 3:
        raise HttpProxyError(400, "malformed request line")
    try:
        method = parts[0].decode("ascii")
        target = parts[1].decode("latin-1")
        version = parts[2].decode("ascii")
    except UnicodeDecodeError as exc:
        raise HttpProxyError(400, "request line is not valid ASCII") from exc
    if not method or not version.startswith("HTTP/"):
        raise HttpProxyError(400, "malformed request line")
    raw_headers: list[tuple[str, bytes]] = []
    headers: dict[str, bytes] = {}
    for line in lines[1:]:
        if not line:
            continue
        if line[:1] in (b" ", b"\t"):
            raise HttpProxyError(400, "obsolete header folding is not supported")
        name, sep, value = line.partition(b":")
        if not sep or not name.strip():
            raise HttpProxyError(400, "malformed header line")
        try:
            lower = name.strip().decode("ascii").lower()
        except UnicodeDecodeError as exc:
            raise HttpProxyError(400, "header name is not valid ASCII") from exc
        raw_headers.append((lower, line))
        headers.setdefault(lower, value.strip())
    return ParsedHttpRequest(
        method=method,
        target=target,
        version=version,
        raw_headers=tuple(raw_headers),
        headers=headers,
    )


def resolve_target(request: ParsedHttpRequest) -> HttpTarget:
    if request.method.upper() == "CONNECT":
        try:
            host, port = parse_host_port(request.target, default_port=443)
        except SpecError as exc:
            raise HttpProxyError(400, f"invalid CONNECT target: {exc}") from exc
        return HttpTarget(connect=True, host=host, port=port, path="")
    raw_target = request.target
    if "://" in raw_target:
        try:
            parsed = urlsplit(raw_target)
            port = parsed.port
        except ValueError as exc:
            raise HttpProxyError(400, f"invalid request target: {exc}") from exc
        if parsed.scheme.lower() != "http":
            raise HttpProxyError(400, "only http:// absolute URIs are supported; use CONNECT")
        if not parsed.hostname:
            raise HttpProxyError(400, "missing host in request target")
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return HttpTarget(
            connect=False,
            host=parsed.hostname,
            port=port or 80,
            path=path,
        )
    host_header = request.headers.get("host")
    if host_header is None:
        raise HttpProxyError(400, "missing Host header")
    try:
        host, port = parse_host_port(host_header.decode("latin-1"), default_port=80)
    except SpecError as exc:
        raise HttpProxyError(400, f"invalid Host header: {exc}") from exc
    if not raw_target.startswith("/") and raw_target != "*":
        raise HttpProxyError(400, "invalid request target")
    return HttpTarget(connect=False, host=host, port=port, path=raw_target)


@dataclass(frozen=True)
class ResponsePlan:
    head: bytes
    keep_alive: bool
    body_length: int | None
    informational: bool = False


def _header_tokens(request: ParsedHttpRequest, names: tuple[str, ...]) -> set[str]:
    tokens: set[str] = set()
    for lower, raw_line in request.raw_headers:
        if lower not in names:
            continue
        _, _, value = raw_line.partition(b":")
        tokens.update(
            part.strip().lower().decode("latin-1") for part in value.split(b",") if part.strip()
        )
    return tokens


def request_wants_persistent_connection(request: ParsedHttpRequest) -> bool:
    if request.version != "HTTP/1.1":
        return False
    tokens = _header_tokens(request, ("connection", "proxy-connection"))
    if tokens & {"close", "upgrade"}:
        return False
    return "upgrade" not in request.headers


def request_has_body(request: ParsedHttpRequest) -> bool:
    if "transfer-encoding" in request.headers:
        return True
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is None:
        return False
    try:
        return int(raw_content_length.strip()) > 0
    except ValueError:
        return True


def parse_response_head(
    head: bytes,
    *,
    allow_keep_alive: bool,
    request_method: str,
) -> ResponsePlan:
    lines = head.split(b"\r\n")
    if not lines or not lines[0].startswith(b"HTTP/"):
        raise HttpProxyError(502, "malformed upstream response status line")
    status_parts = lines[0].split(b" ", 2)
    if len(status_parts) < 2 or not status_parts[1].isdigit():
        raise HttpProxyError(502, "malformed upstream response status line")
    status = int(status_parts[1])
    if 100 <= status < 200 and status != 101:
        return ResponsePlan(
            head=head + b"\r\n\r\n", keep_alive=True, body_length=0, informational=True
        )

    kept_lines: list[bytes] = []
    content_length: int | None = None
    invalid_content_length = False
    chunked = False
    upgrade = status == 101
    for line in lines[1:]:
        if not line:
            continue
        name, separator, value = line.partition(b":")
        if not separator or not name.strip():
            raise HttpProxyError(502, "malformed upstream response header")
        lower = name.strip().decode("latin-1").lower()
        if lower in HOP_BY_HOP_HEADERS or lower == "keep-alive":
            tokens = {part.strip().lower() for part in value.split(b",") if part.strip()}
            if lower == "connection" and b"upgrade" in tokens:
                upgrade = True
            continue
        if lower == "content-length":
            try:
                parsed_length = int(value.strip())
                if parsed_length < 0:
                    raise ValueError
            except ValueError:
                invalid_content_length = True
            else:
                if content_length is not None and content_length != parsed_length:
                    invalid_content_length = True
                content_length = parsed_length
            kept_lines.append(line)
            continue
        if lower == "transfer-encoding":
            tokens = {part.strip().lower() for part in value.split(b",")}
            if b"chunked" in tokens:
                chunked = True
            kept_lines.append(line)
            continue
        kept_lines.append(line)

    bodyless = request_method == "HEAD" or status in (204, 304) or 100 <= status < 200
    framed = bodyless or chunked or (content_length is not None and not invalid_content_length)
    keep_alive = bool(allow_keep_alive and framed and not upgrade and not invalid_content_length)
    connection_line = b"Connection: keep-alive" if keep_alive else b"Connection: close"
    rewritten = b"\r\n".join([lines[0], *kept_lines, connection_line]) + b"\r\n\r\n"
    if bodyless:
        body_length: int | None = 0
    elif chunked:
        body_length = None
    elif content_length is not None and not invalid_content_length:
        body_length = content_length
    else:
        body_length = None
    return ResponsePlan(head=rewritten, keep_alive=keep_alive, body_length=body_length)


def basic_credentials(request: ParsedHttpRequest) -> tuple[bytes, bytes] | None:
    raw = request.headers.get("proxy-authorization")
    if raw is None:
        return None
    parts = raw.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != b"basic":
        return None
    try:
        decoded = base64.b64decode(parts[1].strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    username, sep, password = decoded.partition(b":")
    if not sep:
        return None
    return username, password


def build_origin_request(request: ParsedHttpRequest, path: str) -> bytes:
    lines = [f"{request.method} {path} {request.version}".encode("latin-1")]
    for lower, raw_line in request.raw_headers:
        if lower in HOP_BY_HOP_HEADERS:
            continue
        lines.append(raw_line)
    lines.append(b"Connection: close")
    return b"\r\n".join(lines) + b"\r\n\r\n"


def build_response(
    status: int,
    *,
    body: bytes = b"",
    extra: list[tuple[str, str]] | None = None,
) -> bytes:
    reason = REASONS.get(status, "Error")
    lines = [f"HTTP/1.1 {status} {reason}"]
    if extra:
        for name, value in extra:
            lines.append(f"{name}: {value}")
    lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def build_connect_established() -> bytes:
    return b"HTTP/1.1 200 Connection Established\r\n\r\n"
