from __future__ import annotations

import logging
from collections.abc import Callable

from twisted.internet import protocol, reactor
from twisted.internet.interfaces import IConnector, IListeningPort
from twisted.python.failure import Failure

from .credentials import CredentialStore
from .http_proxy import (
    MAX_HEADER_SIZE,
    HttpProxyError,
    basic_credentials,
    build_connect_established,
    build_origin_request,
    build_response,
    parse_request_head,
    parse_response_head,
    request_has_body,
    request_wants_persistent_connection,
    resolve_target,
)
from .log import safe_log_text
from .socks import (
    CMD_CONNECT,
    MAX_AUTH_SIZE,
    MAX_GREETING_SIZE,
    METHOD_NO_ACCEPTABLE,
    METHOD_NO_AUTH,
    METHOD_USERPASS,
    REP_COMMAND_NOT_SUPPORTED,
    REP_SUCCEEDED,
    SocksProtocolError,
    build_auth_reply,
    build_method_reply,
    build_reply,
    failure_code,
    parse_auth_request,
    parse_connect_request,
    parse_greeting,
)
from .stream import MAX_PENDING_BUFFER, StreamProtocol, open_target

PROTOCOL_CHOICES = ("both", "socks5", "http")
MAX_SOCKS_REQUEST_SIZE = 4 + 1 + 255 + 2


class ProxyConnection(StreamProtocol):
    def __init__(
        self,
        *,
        peer_label: str,
        credentials: CredentialStore | None,
        protocols: frozenset[str],
        connect_timeout: float,
        logger: logging.Logger,
    ) -> None:
        super().__init__(logger, f"proxy client {peer_label}")
        self._credentials = credentials
        self._protocols = protocols
        self._connect_timeout = connect_timeout
        self._mode: str | None = None
        self._state = "detect"
        self._buffer = bytearray()
        self._connector: IConnector | None = None
        self._defer_client_data = False
        self._http_persistent = False
        self._http_method = ""
        self._http_response_buffer = bytearray()
        self._http_response_headers_done = False
        self._http_keepalive_active = False
        self._http_response_length: int | None = None
        self._http_response_received = 0
        self._http_response_started = False
        self._last_authenticated_user: str | None = None

    def _record_auth_success(self, mode: str, username: bytes) -> None:
        display = safe_log_text(username)
        if display == self._last_authenticated_user:
            return
        self._last_authenticated_user = display
        self.log.info(
            "%s: %s authentication succeeded for user %r",
            self.label,
            mode,
            display,
        )

    def connectionMade(self) -> None:
        super().connectionMade()
        self.log.debug("%s: accepted", self.label)

    def dataReceived(self, data: bytes) -> None:
        if self._state == "forwarding":
            if self._defer_client_data:
                self._buffer_client_data(data)
            else:
                super().dataReceived(data)
            return
        if self._state == "closing":
            return
        if self._state == "connecting":
            if self._defer_client_data:
                self._buffer_client_data(data)
            elif self.peer is not None and not self.peer.closed:
                self.peer.deliver(data)
            return
        self._buffer.extend(data)
        try:
            self._process_buffer()
        except SocksProtocolError as exc:
            self._reject_socks(exc.reply_code, str(exc))
        except Exception:
            self.log.exception("%s: unexpected error while handling proxy request", self.label)
            self._state = "closing"
            self.close_from_peer()

    def deliver(self, data: bytes) -> None:
        if self.closed or self._state == "closing":
            return
        if self._http_persistent:
            if not self._http_response_headers_done:
                self._http_response_buffer.extend(data)
                self._process_http_response()
                return
            self._deliver_http_body(data)
            self._complete_http_exchange_if_done()
            return
        super().deliver(data)

    def connectionLost(self, reason: Failure | None = None) -> None:
        if not self.closed:
            self.log.debug(
                "%s: closed (mode=%s, recv=%d sent=%d bytes)",
                self.label,
                self._mode or "unknown",
                self.bytes_received,
                self.bytes_sent,
            )
        super().connectionLost(reason)

    def _buffer_client_data(self, data: bytes) -> None:
        if len(self._buffer) + len(data) > MAX_PENDING_BUFFER:
            self.log.warning(
                "%s: buffered client data exceeded %d bytes, closing connection",
                self.label,
                MAX_PENDING_BUFFER,
            )
            self._state = "closing"
            self.close_from_peer()
            return
        self._buffer.extend(data)

    def _process_http_response(self) -> None:
        while True:
            separator = self._http_response_buffer.find(b"\r\n\r\n")
            if separator < 0:
                if len(self._http_response_buffer) > MAX_HEADER_SIZE:
                    self._abort_http_exchange("upstream response headers too large")
                return
            head = bytes(self._http_response_buffer[:separator])
            del self._http_response_buffer[: separator + 4]
            try:
                plan = parse_response_head(
                    head,
                    allow_keep_alive=True,
                    request_method=self._http_method,
                )
            except HttpProxyError as exc:
                self._abort_http_exchange(exc.message)
                return
            if plan.informational:
                self._http_response_started = True
                StreamProtocol.deliver(self, plan.head)
                continue
            self._http_response_headers_done = True
            self._http_keepalive_active = plan.keep_alive
            self._http_response_length = plan.body_length
            self._http_response_received = 0
            self._http_response_started = True
            StreamProtocol.deliver(self, plan.head)
            remaining = bytes(self._http_response_buffer)
            self._http_response_buffer.clear()
            if remaining:
                self._deliver_http_body(remaining)
            self._complete_http_exchange_if_done()
            return

    def _complete_http_exchange_if_done(self) -> None:
        if not self._http_persistent or not self._http_keepalive_active:
            return
        if self._http_response_length is None:
            return
        if self._http_response_received < self._http_response_length:
            return
        self.log.debug("%s: HTTP exchange finished; reusing client connection", self.label)
        target, self.peer = self.peer, None
        if target is not None:
            target.peer = None
            target.on_lost = None
            target.close_from_peer()
        self._reset_http_exchange()
        try:
            self._process_buffer()
        except Exception:
            self.log.exception("%s: error while processing next HTTP request", self.label)
            self._state = "closing"
            self.close_from_peer()

    def _deliver_http_body(self, data: bytes) -> None:
        if not data or self.closed or self._state == "closing":
            return
        if self._http_response_length is not None:
            remaining = self._http_response_length - self._http_response_received
            if remaining <= 0:
                return
            if len(data) > remaining:
                data = data[:remaining]
            self._http_response_received += len(data)
        StreamProtocol.deliver(self, data)

    def _abort_http_exchange(self, message: str) -> None:
        self.log.warning("%s: %s", self.label, message)
        if not self._http_response_started:
            self._write_client(build_response(502))
        self._state = "closing"
        self.close_from_peer()

    def _on_http_exchange_end(self, stream: StreamProtocol) -> None:
        if self.closed or self._state != "forwarding":
            return
        if not self._http_response_headers_done:
            self._abort_http_exchange("upstream closed before sending complete response headers")
            return
        if (
            self._http_response_length is not None
            and self._http_response_received < self._http_response_length
        ):
            self.log.warning(
                "%s: upstream response truncated (%d of %d body bytes)",
                self.label,
                self._http_response_received,
                self._http_response_length,
            )
            self._state = "closing"
            self.close_from_peer()
            return
        if not self._http_keepalive_active:
            self._state = "closing"
            self.close_from_peer()
            return
        self.log.debug("%s: HTTP exchange finished; reusing client connection", self.label)
        self._reset_http_exchange()
        try:
            self._process_buffer()
        except Exception:
            self.log.exception("%s: error while processing next HTTP request", self.label)
            self._state = "closing"
            self.close_from_peer()

    def _reset_http_exchange(self) -> None:
        self._state = "http_head"
        self._http_persistent = False
        self._defer_client_data = False
        self._http_method = ""
        self._http_response_buffer.clear()
        self._http_response_headers_done = False
        self._http_keepalive_active = False
        self._http_response_length = None
        self._http_response_received = 0
        self._http_response_started = False

    def _process_buffer(self) -> None:
        while True:
            if self._state == "detect":
                if not self._buffer:
                    return
                if self._buffer[0] == 5:
                    if "socks5" not in self._protocols:
                        self.log.debug("%s: SOCKS5 is not enabled on this listener", self.label)
                        self._shutdown_client()
                        return
                    self._mode = "socks5"
                    self._state = "socks_greeting"
                else:
                    if "http" not in self._protocols:
                        self.log.debug("%s: HTTP proxy is not enabled on this listener", self.label)
                        self._shutdown_client()
                        return
                    self._mode = "http"
                    self._state = "http_head"
                continue

            if self._state == "socks_greeting":
                if len(self._buffer) > MAX_GREETING_SIZE:
                    raise SocksProtocolError("greeting too large")
                greeting = parse_greeting(self._buffer)
                if greeting is None:
                    return
                del self._buffer[: greeting.consumed]
                if self._credentials is not None:
                    if METHOD_USERPASS not in greeting.methods:
                        self.log.warning(
                            "%s: SOCKS5 authentication failed: no acceptable method offered",
                            self.label,
                        )
                        self._write_client(build_method_reply(METHOD_NO_ACCEPTABLE))
                        self._shutdown_client()
                        return
                    self._write_client(build_method_reply(METHOD_USERPASS))
                    self._state = "socks_auth"
                else:
                    if METHOD_NO_AUTH not in greeting.methods:
                        self.log.warning(
                            "%s: SOCKS5 connection rejected: client does not offer no-auth method",
                            self.label,
                        )
                        self._write_client(build_method_reply(METHOD_NO_ACCEPTABLE))
                        self._shutdown_client()
                        return
                    self._write_client(build_method_reply(METHOD_NO_AUTH))
                    self._state = "socks_request"
                continue

            if self._state == "socks_auth":
                if len(self._buffer) > MAX_AUTH_SIZE:
                    raise SocksProtocolError("authentication request too large")
                auth_request = parse_auth_request(self._buffer)
                if auth_request is None:
                    return
                del self._buffer[: auth_request.consumed]
                if self._credentials is not None and self._credentials.verify(
                    auth_request.username, auth_request.password
                ):
                    self._record_auth_success("SOCKS5", auth_request.username)
                    self._write_client(build_auth_reply(True))
                    self._state = "socks_request"
                    continue
                self._last_authenticated_user = None
                self.log.warning(
                    "%s: SOCKS5 authentication failed for user %r",
                    self.label,
                    safe_log_text(auth_request.username),
                )
                self._write_client(build_auth_reply(False))
                self._shutdown_client()
                return

            if self._state == "socks_request":
                request = parse_connect_request(self._buffer)
                if request is None:
                    if len(self._buffer) > MAX_SOCKS_REQUEST_SIZE:
                        raise SocksProtocolError("request too large")
                    return
                del self._buffer[: request.consumed]
                if request.cmd != CMD_CONNECT:
                    self.log.warning(
                        "%s: unsupported SOCKS5 command 0x%02x", self.label, request.cmd
                    )
                    self._write_client(build_reply(REP_COMMAND_NOT_SUPPORTED))
                    self._shutdown_client()
                    return
                self.log.info("%s: SOCKS5 CONNECT %s:%d", self.label, request.host, request.port)
                self._begin_connect(
                    request.host,
                    request.port,
                    lambda: self._write_client(build_reply(REP_SUCCEEDED)),
                )
                return

            if self._state == "http_head":
                separator = self._buffer.find(b"\r\n\r\n")
                if separator < 0:
                    if len(self._buffer) > MAX_HEADER_SIZE:
                        self._fail_http(HttpProxyError(400, "request headers too large"))
                    return
                head = bytes(self._buffer[:separator])
                del self._buffer[: separator + 4]
                self._handle_http_head(head)
                return

            return

    def _handle_http_head(self, head: bytes) -> None:
        try:
            request = parse_request_head(head)
        except HttpProxyError as exc:
            self._fail_http(exc)
            return
        if self._credentials is not None:
            provided = basic_credentials(request)
            if provided is None:
                self._last_authenticated_user = None
                self.log.warning(
                    "%s: HTTP proxy authentication failed: "
                    "missing or malformed Proxy-Authorization header",
                    self.label,
                )
                self._fail_http(HttpProxyError(407, "proxy authentication required"))
                return
            if not self._credentials.verify(*provided):
                self._last_authenticated_user = None
                self.log.warning(
                    "%s: HTTP proxy authentication failed for user %r",
                    self.label,
                    safe_log_text(provided[0]),
                )
                self._fail_http(HttpProxyError(407, "proxy authentication required"))
                return
            self._record_auth_success("HTTP proxy", provided[0])
        try:
            target = resolve_target(request)
        except HttpProxyError as exc:
            self._fail_http(exc)
            return
        if target.connect:
            self.log.info("%s: HTTP CONNECT %s:%d", self.label, target.host, target.port)
            self._begin_connect(
                target.host,
                target.port,
                lambda: self._write_client(build_connect_established()),
            )
            return
        origin_head = build_origin_request(request, target.path)
        persistent = request_wants_persistent_connection(request) and not request_has_body(request)
        self._http_persistent = persistent
        self._defer_client_data = persistent
        self._http_method = request.method.upper()
        self.log.info("%s: HTTP %s %s:%d", self.label, request.method, target.host, target.port)

        def send_request() -> None:
            if self.peer is not None:
                self.peer.deliver(origin_head)

        self._begin_connect(target.host, target.port, send_request)

    def _begin_connect(self, host: str, port: int, action: Callable[[], None]) -> None:
        self._state = "connecting"
        if self._defer_client_data:
            early_data = b""
        else:
            early_data = bytes(self._buffer)
            self._buffer.clear()

        def on_connected() -> None:
            try:
                action()
            except Exception:
                self.log.exception("%s: failed to write response after connect", self.label)
                self._shutdown_client()
                return
            self._state = "forwarding"

        def on_failed(failure: Failure) -> None:
            self._handle_target_failure(failure)

        target, self._connector = open_target(
            self,
            host,
            port,
            logger=self.log,
            timeout=self._connect_timeout,
            on_connected=on_connected,
            on_failed=on_failed,
            on_lost=self._on_http_exchange_end if self._http_persistent else None,
            close_peer_on_lost=not self._http_persistent,
        )
        if early_data:
            target.deliver(early_data)

    def _handle_target_failure(self, failure: Failure) -> None:
        message = failure.getErrorMessage()
        if self.closed:
            self.log.debug("%s: late target failure after close: %s", self.label, message)
            return
        self.log.warning("%s: target connect failed: %s", self.label, message)
        self._state = "closing"
        if self._mode == "socks5":
            self._write_client(build_reply(failure_code(failure)))
        else:
            self._write_client(build_response(502))
        self.close_from_peer()

    def _reject_socks(self, reply_code: int, message: str) -> None:
        if self._state in ("closing", "forwarding"):
            return
        self.log.warning("%s: SOCKS5 protocol error: %s", self.label, message)
        self._state = "closing"
        self._write_client(build_reply(reply_code))
        self.close_from_peer()

    def _fail_http(self, error: HttpProxyError) -> None:
        self.log.warning("%s: HTTP error %d: %s", self.label, error.status, error.message)
        self._state = "closing"
        self._write_client(error.to_response())
        self.close_from_peer()

    def _write_client(self, data: bytes) -> None:
        if self.closed or self.transport is None:
            return
        try:
            self.transport.write(data)
        except RuntimeError:
            self.log.debug("%s: client transport is already closed", self.label)

    def _shutdown_client(self) -> None:
        self._state = "closing"
        self.close_from_peer()


class ProxyFactory(protocol.ServerFactory):
    def __init__(
        self,
        *,
        credentials: CredentialStore | None,
        protocols: frozenset[str],
        connect_timeout: float,
        logger: logging.Logger,
    ) -> None:
        self._credentials = credentials
        self._protocols = protocols
        self._connect_timeout = connect_timeout
        self._log = logger

    def buildProtocol(self, addr: object) -> ProxyConnection:
        host = getattr(addr, "host", "unknown")
        port = getattr(addr, "port", 0)
        return ProxyConnection(
            peer_label=f"{host}:{port}",
            credentials=self._credentials,
            protocols=self._protocols,
            connect_timeout=self._connect_timeout,
            logger=self._log,
        )


def start_proxy(
    host: str,
    port: int,
    *,
    credentials: CredentialStore | None,
    protocols: frozenset[str],
    connect_timeout: float = 10.0,
    logger: logging.Logger | None = None,
) -> IListeningPort:
    log = logger or logging.getLogger("twistunnel.proxy")
    factory = ProxyFactory(
        credentials=credentials,
        protocols=protocols,
        connect_timeout=connect_timeout,
        logger=log,
    )
    return reactor.listenTCP(port, factory, interface=host)
