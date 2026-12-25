from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from twisted.internet import protocol, reactor
from twisted.internet.interfaces import IListeningPort
from twisted.python.failure import Failure

from ..credentials import verify_password
from ..log import safe_log_text
from .protocol import (
    MAX_CHUNK,
    MAX_FORWARDS,
    MSG_CLOSE,
    MSG_DATA,
    MSG_PING,
    MSG_PONG,
    MSG_REGISTER,
    MSG_REGISTER_ERR,
    MSG_REGISTER_OK,
    PROTOCOL_VERSION,
    Frame,
    FrameError,
    FrameParser,
    decode_json,
    encode_frame,
    encode_json_frame,
    encode_new_stream,
)
from .tls import load_server_tls_context

log = logging.getLogger("twistunnel.relay.server")


def _certificate_subject(cert: object) -> str:
    subject = getattr(cert, "get_subject", lambda: None)()
    components = getattr(subject, "get_components", lambda: [])()
    parts = [f"{_component_text(name)}={_component_text(value)}" for name, value in components]
    return ", ".join(parts) if parts else "unknown subject"


def _component_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


@dataclass
class RelayServerConfig:
    host: str = "0.0.0.0"
    port: int = 7000
    token: str | None = None
    handshake_timeout: float = 10.0
    tls_cert: Path | None = None
    tls_key: Path | None = None
    tls_client_ca: Path | None = None


class RelayExternalConnection(protocol.Protocol):
    def __init__(
        self,
        server_conn: RelayServerConnection,
        stream_id: int,
        forward_id: int,
        label: str,
        logger: logging.Logger,
    ) -> None:
        self._conn = server_conn
        self.stream_id = stream_id
        self._forward_id = forward_id
        self.label = label
        self._log = logger
        self.bytes_received = 0
        self._connected = False
        self._closed = False

    def connectionMade(self) -> None:
        self._connected = True
        if not self._conn.register_stream(self.stream_id, self):
            self.transport.loseConnection()
            return
        self._log.debug("%s: external connection established", self.label)
        self._conn.send_new_stream(self.stream_id, self._forward_id)

    def dataReceived(self, data: bytes) -> None:
        self.bytes_received += len(data)
        self._conn.send_stream_data(self.stream_id, data)

    def connectionLost(self, reason: Failure | None = None) -> None:
        self._closed = True
        self._connected = False
        self._log.info("%s: closed (recv=%d bytes)", self.label, self.bytes_received)
        self._conn.external_lost(self.stream_id, self)

    def deliver(self, data: bytes) -> None:
        if not data or self._closed or not self._connected or self.transport is None:
            return
        try:
            self.transport.write(data)
        except RuntimeError:
            self._closed = True

    def close_from_peer(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._connected and self.transport is not None:
            self.transport.loseConnection()


class RemoteListenerFactory(protocol.ServerFactory):
    def __init__(
        self,
        server_conn: RelayServerConnection,
        forward_id: int,
        bound_label: str,
        logger: logging.Logger,
    ) -> None:
        self._conn = server_conn
        self._forward_id = forward_id
        self._bound_label = bound_label
        self._log = logger

    def buildProtocol(self, addr: object) -> RelayExternalConnection:
        stream_id = self._conn.allocate_stream_id()
        host = getattr(addr, "host", "unknown")
        port = getattr(addr, "port", 0)
        label = f"relay stream {stream_id} ({host}:{port} -> {self._bound_label})"
        return RelayExternalConnection(self._conn, stream_id, self._forward_id, label, self._log)


class RelayServerConnection(protocol.Protocol):
    def __init__(
        self,
        config: RelayServerConfig,
        addr: object,
        logger: logging.Logger,
    ) -> None:
        self._config = config
        self._log = logger
        host = getattr(addr, "host", "unknown")
        port = getattr(addr, "port", 0)
        self._peer = f"{host}:{port}"
        self._parser = FrameParser()
        self._streams: dict[int, RelayExternalConnection] = {}
        self._listeners: dict[int, IListeningPort] = {}
        self._next_stream_id = 1
        self._registered = False
        self._closing = False
        self._bytes_received = 0
        self._bytes_sent = 0
        self._handshake_timeout_call = None

    def connectionMade(self) -> None:
        self._log.info("relay client connected from %s", self._peer)
        if self._config.tls_client_ca is not None and self.transport is not None:
            cert = None
            try:
                cert = self.transport.getPeerCertificate()
            except Exception:
                self._log.debug("failed to read client certificate", exc_info=True)
            if cert is None:
                self._log.info(
                    "relay client %s: TLS client certificate authentication succeeded",
                    self._peer,
                )
            else:
                self._log.info(
                    "relay client %s: TLS client certificate authentication succeeded (%s)",
                    self._peer,
                    safe_log_text(_certificate_subject(cert)),
                )
        if self._config.handshake_timeout > 0:
            self._handshake_timeout_call = reactor.callLater(
                self._config.handshake_timeout, self._on_handshake_timeout
            )

    def dataReceived(self, data: bytes) -> None:
        self._bytes_received += len(data)
        try:
            frames = self._parser.feed(data)
        except FrameError as exc:
            self._protocol_error(str(exc))
            return
        for frame in frames:
            try:
                self._handle_frame(frame)
            except FrameError as exc:
                self._protocol_error(str(exc))
                return

    def connectionLost(self, reason: Failure | None = None) -> None:
        self._closing = True
        if self._handshake_timeout_call is not None:
            call, self._handshake_timeout_call = self._handshake_timeout_call, None
            if call.active():
                call.cancel()
        for port_obj in self._listeners.values():
            try:
                deferred = port_obj.stopListening()
                if deferred is not None:
                    deferred.addErrback(self._listener_stop_failed)
            except Exception:
                self._log.debug("failed stopping listener for %s", self._peer, exc_info=True)
        self._listeners.clear()
        streams = list(self._streams.values())
        self._streams.clear()
        for stream in streams:
            stream.close_from_peer()
        state = "registered" if self._registered else "unregistered"
        self._log.info(
            "relay client %s disconnected (%s, recv=%d sent=%d bytes)",
            self._peer,
            state,
            self._bytes_received,
            self._bytes_sent,
        )

    def allocate_stream_id(self) -> int:
        while True:
            stream_id = self._next_stream_id
            self._next_stream_id = (self._next_stream_id + 1) & 0xFFFFFFFF
            if self._next_stream_id == 0:
                self._next_stream_id = 1
            if stream_id != 0 and stream_id not in self._streams:
                return stream_id

    def register_stream(self, stream_id: int, stream: RelayExternalConnection) -> bool:
        if self._closing or not self._registered:
            return False
        self._streams[stream_id] = stream
        return True

    def external_lost(self, stream_id: int, stream: RelayExternalConnection) -> None:
        if self._streams.get(stream_id) is stream:
            del self._streams[stream_id]
            self._send_close(stream_id)

    def send_new_stream(self, stream_id: int, forward_id: int) -> None:
        if not self._send(encode_new_stream(stream_id, forward_id)):
            stream = self._streams.get(stream_id)
            if stream is not None:
                stream.close_from_peer()

    def send_stream_data(self, stream_id: int, data: bytes) -> None:
        if not data:
            return
        for offset in range(0, len(data), MAX_CHUNK):
            chunk = data[offset : offset + MAX_CHUNK]
            if not self._send(encode_frame(MSG_DATA, chunk, stream_id=stream_id)):
                return

    def _send(self, data: bytes) -> bool:
        if self._closing or self.transport is None:
            return False
        try:
            self.transport.write(data)
        except RuntimeError:
            self._closing = True
            return False
        self._bytes_sent += len(data)
        return True

    def _send_close(self, stream_id: int) -> None:
        self._send(encode_frame(MSG_CLOSE, stream_id=stream_id))

    def _handle_frame(self, frame: Frame) -> None:
        if frame.msg_type == MSG_PING:
            self._send(encode_frame(MSG_PONG, frame.payload))
            return
        if not self._registered:
            if frame.msg_type != MSG_REGISTER:
                raise FrameError(f"expected REGISTER, got message type {frame.msg_type}")
            self._handle_register(frame)
            return
        if frame.msg_type == MSG_REGISTER:
            raise FrameError("duplicate REGISTER frame")
        if frame.msg_type == MSG_DATA:
            if frame.stream_id == 0:
                raise FrameError("DATA frame with stream id 0")
            stream = self._streams.get(frame.stream_id)
            if stream is None:
                self._log.debug(
                    "relay client %s: DATA for unknown stream %d",
                    self._peer,
                    frame.stream_id,
                )
                return
            stream.deliver(frame.payload)
            return
        if frame.msg_type == MSG_CLOSE:
            stream = self._streams.pop(frame.stream_id, None)
            if stream is not None:
                stream.close_from_peer()
            return
        if frame.msg_type == MSG_PONG:
            return
        raise FrameError(f"unexpected message type {frame.msg_type}")

    def _handle_register(self, frame: Frame) -> None:
        obj = decode_json(frame)
        token = self._config.token
        if token is not None:
            supplied = obj.get("token")
            if not isinstance(supplied, str) or not verify_password(supplied, token):
                self._log.warning("relay client %s: token authentication failed", self._peer)
                self._reject("auth_failed", "invalid or missing token")
                return
            self._log.info("relay client %s: token authentication succeeded", self._peer)
        if obj.get("version") != PROTOCOL_VERSION:
            self._reject("unsupported_version", f"protocol version {PROTOCOL_VERSION} required")
            return
        try:
            forwards = self._validate_forwards(obj.get("forwards"))
        except ValueError as exc:
            self._reject("bad_request", str(exc))
            return
        listening: dict[int, IListeningPort] = {}
        bound_info: list[dict[str, object]] = []
        try:
            for forward_id, bind_host, bind_port in forwards:
                factory = RemoteListenerFactory(
                    self,
                    forward_id,
                    f"{bind_host}:{bind_port}",
                    self._log,
                )
                port_obj = reactor.listenTCP(bind_port, factory, interface=bind_host)
                actual = port_obj.getHost()
                listening[forward_id] = port_obj
                bound_info.append(
                    {
                        "id": forward_id,
                        "bind_host": bind_host,
                        "bind_port": actual.port,
                    }
                )
        except Exception as exc:
            for port_obj in listening.values():
                try:
                    port_obj.stopListening()
                except Exception:
                    self._log.debug("failed stopping listener during rollback", exc_info=True)
            self._log.warning("relay client %s: failed to bind remote forward: %s", self._peer, exc)
            self._reject("bind_failed", f"failed to bind remote forward: {exc}")
            return
        self._listeners = listening
        self._registered = True
        if self._handshake_timeout_call is not None:
            call, self._handshake_timeout_call = self._handshake_timeout_call, None
            if call.active():
                call.cancel()
        summary = ", ".join(
            f"id={item['id']} {item['bind_host']}:{item['bind_port']}" for item in bound_info
        )
        self._log.info("relay client %s: registered remote forwards: %s", self._peer, summary)
        self._send(
            encode_json_frame(
                MSG_REGISTER_OK,
                {"version": PROTOCOL_VERSION, "forwards": bound_info},
            )
        )

    @staticmethod
    def _validate_forwards(value: object) -> list[tuple[int, str, int]]:
        if not isinstance(value, list) or not value:
            raise ValueError("forwards must be a non-empty list")
        if len(value) > MAX_FORWARDS:
            raise ValueError(f"at most {MAX_FORWARDS} forwards are allowed")
        result: list[tuple[int, str, int]] = []
        seen_ids: set[int] = set()
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("each forward must be an object")
            forward_id = item.get("id")
            bind_host = item.get("bind_host")
            bind_port = item.get("bind_port")
            if (
                not isinstance(forward_id, int)
                or isinstance(forward_id, bool)
                or forward_id < 0
                or forward_id in seen_ids
            ):
                raise ValueError("forward id must be a unique non-negative integer")
            if not isinstance(bind_host, str) or not bind_host.strip():
                raise ValueError("bind_host must be a non-empty string")
            if (
                not isinstance(bind_port, int)
                or isinstance(bind_port, bool)
                or not 0 <= bind_port <= 65535
            ):
                raise ValueError("bind_port must be an integer between 0 and 65535")
            seen_ids.add(forward_id)
            result.append((forward_id, bind_host.strip(), bind_port))
        return result

    def _protocol_error(self, message: str) -> None:
        self._log.warning("relay client %s: protocol error: %s", self._peer, message)
        self._closing = True
        if self.transport is not None:
            self.transport.loseConnection()

    def _reject(self, code: str, message: str) -> None:
        self._send(
            encode_json_frame(
                MSG_REGISTER_ERR,
                {"version": PROTOCOL_VERSION, "code": code, "message": message},
            )
        )
        self._closing = True
        if self.transport is not None:
            self.transport.loseConnection()

    def _on_handshake_timeout(self) -> None:
        self._handshake_timeout_call = None
        if not self._registered and not self._closing:
            self._log.warning("relay client %s: registration timeout", self._peer)
            self._closing = True
            if self.transport is not None:
                self.transport.loseConnection()

    def _listener_stop_failed(self, failure: Failure) -> None:
        self._log.debug("failed stopping relay listener: %s", failure.getErrorMessage())


class RelayServerFactory(protocol.ServerFactory):
    def __init__(
        self,
        config: RelayServerConfig,
        logger: logging.Logger | None = None,
    ) -> None:
        self._config = config
        self._log = logger or log

    def buildProtocol(self, addr: object) -> RelayServerConnection:
        return RelayServerConnection(self._config, addr, self._log)


def start_relay_server(
    config: RelayServerConfig,
    logger: logging.Logger | None = None,
) -> IListeningPort:
    log_ = logger or log
    tls_context = None
    if config.tls_cert is not None and config.tls_key is not None:
        tls_context = load_server_tls_context(
            config.tls_cert,
            config.tls_key,
            config.tls_client_ca,
        )
    if config.token is None and config.tls_client_ca is None:
        log_.warning(
            "relay server is running without token or client certificate authentication; "
            "anyone who can reach the control port can register forwards"
        )
    factory = RelayServerFactory(config, log_)
    if tls_context is not None:
        return reactor.listenSSL(
            config.port,
            factory,
            tls_context,
            interface=config.host,
        )
    return reactor.listenTCP(config.port, factory, interface=config.host)
