from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from twisted.internet import protocol, reactor
from twisted.internet.interfaces import IConnector
from twisted.python.failure import Failure

from .protocol import (
    MAX_CHUNK,
    MSG_CLOSE,
    MSG_DATA,
    MSG_NEW_STREAM,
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
    decode_new_stream,
    encode_frame,
    encode_json_frame,
)
from .tls import load_client_tls_context

log = logging.getLogger("twistunnel.relay.client")
MAX_PENDING_BUFFER = 1024 * 1024


@dataclass(frozen=True)
class RemoteForward:
    forward_id: int
    bind_host: str
    bind_port: int
    local_host: str
    local_port: int


@dataclass
class RelayClientConfig:
    server_host: str = "127.0.0.1"
    server_port: int = 7000
    token: str | None = None
    forwards: list[RemoteForward] = field(default_factory=list)
    connect_timeout: float = 10.0
    reconnect: bool = True
    reconnect_interval: float = 2.0
    tls_enabled: bool = False
    tls_ca: Path | None = None
    tls_server_name: str | None = None
    tls_client_cert: Path | None = None
    tls_client_key: Path | None = None


class LocalStream(protocol.Protocol):
    def __init__(
        self,
        ctrl: RelayClientConnection,
        stream_id: int,
        forward: RemoteForward,
        logger: logging.Logger,
    ) -> None:
        self._ctrl = ctrl
        self.stream_id = stream_id
        self.forward = forward
        self._log = logger
        self.label = f"relay stream {stream_id} ({forward.local_host}:{forward.local_port})"
        self.pending = bytearray()
        self.connected = False
        self.closed = False
        self._lost = False
        self.bytes_in = 0
        self.bytes_out = 0

    def connectionMade(self) -> None:
        self.connected = True
        if self.closed:
            self.transport.loseConnection()
            return
        if self.pending:
            data = bytes(self.pending)
            self.pending.clear()
            try:
                self.transport.write(data)
            except RuntimeError:
                self.transport.loseConnection()
                return
            self.bytes_in += len(data)
        self._log.debug("%s: local connection established", self.label)

    def dataReceived(self, data: bytes) -> None:
        self.bytes_out += len(data)
        self._ctrl.send_stream_data(self.stream_id, data)

    def connectionLost(self, reason: Failure | None = None) -> None:
        if self._lost:
            return
        self._lost = True
        self.closed = True
        self.connected = False
        self._log.info(
            "%s: closed (to_local=%d from_local=%d bytes)",
            self.label,
            self.bytes_in,
            self.bytes_out,
        )
        self._ctrl.stream_lost(self.stream_id, self)

    def deliver(self, data: bytes) -> None:
        if not data or self.closed:
            return
        if self.connected and self.transport is not None:
            try:
                self.transport.write(data)
            except RuntimeError:
                self.closed = True
                return
            self.bytes_in += len(data)
            return
        if len(self.pending) + len(data) > MAX_PENDING_BUFFER:
            self._log.warning(
                "%s: pending buffer exceeded %d bytes, closing stream",
                self.label,
                MAX_PENDING_BUFFER,
            )
            self.closed = True
            self._ctrl.stream_lost(self.stream_id, self)
            return
        self.pending.extend(data)

    def close_from_peer(self) -> None:
        if self.closed:
            return
        if self.connected and self.transport is not None:
            self.transport.loseConnection()
        else:
            self.closed = True
            self._log.info("%s: closed before local connection was established", self.label)

    def mark_connect_failed(self) -> None:
        if self._lost:
            return
        self._lost = True
        self.closed = True
        self.connected = False


class _LocalClientFactory(protocol.ClientFactory):
    def __init__(self, stream: LocalStream, ctrl: RelayClientConnection) -> None:
        self._stream = stream
        self._ctrl = ctrl

    def buildProtocol(self, addr: object) -> LocalStream:
        return self._stream

    def clientConnectionFailed(self, connector: object, reason: Failure) -> None:
        self._ctrl.local_connect_failed(self._stream, reason)


class RelayClientConnection(protocol.Protocol):
    def __init__(self, service: RelayClientService) -> None:
        self.service = service
        self._config = service.config
        self._log = service.logger
        self._parser = FrameParser()
        self._streams: dict[int, LocalStream] = {}
        self._registered = False
        self._connected = False
        self._closing = False
        self._bytes_received = 0
        self._bytes_sent = 0

    def connectionMade(self) -> None:
        self._connected = True
        self._log.info(
            "connected to relay server %s:%d",
            self._config.server_host,
            self._config.server_port,
        )
        payload = {
            "version": PROTOCOL_VERSION,
            "token": self._config.token,
            "forwards": [
                {
                    "id": forward.forward_id,
                    "bind_host": forward.bind_host,
                    "bind_port": forward.bind_port,
                }
                for forward in self._config.forwards
            ],
        }
        self._write(encode_json_frame(MSG_REGISTER, payload))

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
        self._connected = False
        self._closing = True
        self._registered = False
        streams = list(self._streams.values())
        self._streams.clear()
        for stream in streams:
            stream.close_from_peer()
        self._log.info(
            "relay control connection closed (recv=%d sent=%d bytes)",
            self._bytes_received,
            self._bytes_sent,
        )
        self.service.on_connection_lost(self, reason)

    def _handle_frame(self, frame: Frame) -> None:
        if frame.msg_type == MSG_REGISTER_OK:
            if self._registered:
                raise FrameError("duplicate REGISTER_OK")
            obj = decode_json(frame)
            if obj.get("version") != PROTOCOL_VERSION:
                raise FrameError("unexpected protocol version in REGISTER_OK")
            actual = self._parse_registered_forwards(obj.get("forwards"))
            self._registered = True
            self.service.on_registered(actual)
            return
        if frame.msg_type == MSG_REGISTER_ERR:
            if self._registered:
                raise FrameError("REGISTER_ERR after successful registration")
            obj = decode_json(frame)
            code = obj.get("code", "error")
            message = obj.get("message", "")
            self._registered = False
            self._closing = True
            self.service.on_register_failed(str(code), str(message))
            if self.transport is not None:
                self.transport.loseConnection()
            return
        if frame.msg_type == MSG_NEW_STREAM:
            if not self._registered:
                raise FrameError("NEW_STREAM before registration completed")
            forward_id = decode_new_stream(frame)
            stream_id = frame.stream_id
            if stream_id == 0 or stream_id in self._streams:
                raise FrameError(f"invalid or duplicate stream id {stream_id}")
            forward = self.service.get_forward(forward_id)
            if forward is None:
                self._log.warning("relay stream %d: unknown forward id %d", stream_id, forward_id)
                self._send_close(stream_id)
                return
            self._open_stream(stream_id, forward)
            return
        if frame.msg_type == MSG_DATA:
            stream = self._streams.get(frame.stream_id)
            if stream is None:
                self._log.debug("relay stream %d: DATA for unknown stream", frame.stream_id)
                return
            stream.deliver(frame.payload)
            return
        if frame.msg_type == MSG_CLOSE:
            stream = self._streams.pop(frame.stream_id, None)
            if stream is not None:
                stream.close_from_peer()
            return
        if frame.msg_type == MSG_PING:
            self._write(encode_frame(MSG_PONG, frame.payload))
            return
        if frame.msg_type == MSG_PONG:
            return
        raise FrameError(f"unexpected message type {frame.msg_type}")

    def _parse_registered_forwards(self, value: object) -> dict[int, tuple[str, int]]:
        if not isinstance(value, list):
            raise FrameError("forwards must be a list in REGISTER_OK")
        expected = self.service.forward_ids()
        actual: dict[int, tuple[str, int]] = {}
        for item in value:
            if not isinstance(item, dict):
                raise FrameError("invalid forward entry in REGISTER_OK")
            forward_id = item.get("id")
            bind_host = item.get("bind_host")
            bind_port = item.get("bind_port")
            if (
                not isinstance(forward_id, int)
                or isinstance(forward_id, bool)
                or forward_id not in expected
                or forward_id in actual
            ):
                raise FrameError("invalid forward id in REGISTER_OK")
            if (
                not isinstance(bind_host, str)
                or not isinstance(bind_port, int)
                or isinstance(bind_port, bool)
                or not 0 <= bind_port <= 65535
            ):
                raise FrameError("invalid forward binding in REGISTER_OK")
            actual[forward_id] = (bind_host, bind_port)
        if set(actual) != expected:
            raise FrameError("REGISTER_OK does not cover all requested forwards")
        return actual

    def _open_stream(self, stream_id: int, forward: RemoteForward) -> None:
        stream = LocalStream(self, stream_id, forward, self._log)
        self._streams[stream_id] = stream
        self._log.info(
            "relay stream %d: remote %s:%d -> local %s:%d",
            stream_id,
            forward.bind_host,
            forward.bind_port,
            forward.local_host,
            forward.local_port,
        )
        factory = _LocalClientFactory(stream, self)
        reactor.connectTCP(
            forward.local_host,
            forward.local_port,
            factory,
            timeout=self._config.connect_timeout,
        )

    def _write(self, data: bytes) -> bool:
        if not self._connected or self._closing or self.transport is None:
            return False
        try:
            self.transport.write(data)
        except RuntimeError:
            self._closing = True
            return False
        self._bytes_sent += len(data)
        return True

    def send_stream_data(self, stream_id: int, data: bytes) -> None:
        if not data:
            return
        for offset in range(0, len(data), MAX_CHUNK):
            chunk = data[offset : offset + MAX_CHUNK]
            if not self._write(encode_frame(MSG_DATA, chunk, stream_id=stream_id)):
                return

    def _send_close(self, stream_id: int) -> None:
        self._write(encode_frame(MSG_CLOSE, stream_id=stream_id))

    def stream_lost(self, stream_id: int, stream: LocalStream) -> None:
        if self._streams.get(stream_id) is stream:
            del self._streams[stream_id]
            self._send_close(stream_id)

    def local_connect_failed(self, stream: LocalStream, failure: Failure) -> None:
        stream_id = stream.stream_id
        self._log.warning("%s: local connect failed: %s", stream.label, failure.getErrorMessage())
        if self._streams.get(stream_id) is stream:
            del self._streams[stream_id]
            self._send_close(stream_id)
        stream.mark_connect_failed()

    def _protocol_error(self, message: str) -> None:
        self._log.error("protocol error from relay server: %s", message)
        self._closing = True
        if self.transport is not None:
            self.transport.loseConnection()


class _RelayControlFactory(protocol.ClientFactory):
    def __init__(self, service: RelayClientService) -> None:
        self._service = service

    def buildProtocol(self, addr: object) -> RelayClientConnection:
        connection = RelayClientConnection(self._service)
        self._service._connection = connection
        return connection

    def clientConnectionFailed(self, connector: object, reason: Failure) -> None:
        self._service.on_connect_failed(reason)


class RelayClientService:
    def __init__(
        self,
        config: RelayClientConfig,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self.logger = logger or log
        self._forwards = {forward.forward_id: forward for forward in config.forwards}
        self._connector: IConnector | None = None
        self._connection: RelayClientConnection | None = None
        self._stopped = False
        self._reconnect_call = None
        self._reconnect_delay = config.reconnect_interval
        self.exit_code = 0
        self._tls_context = None
        if config.tls_enabled:
            self._tls_context = load_client_tls_context(
                config.tls_server_name or config.server_host,
                config.tls_ca,
                config.tls_client_cert,
                config.tls_client_key,
            )

    def get_forward(self, forward_id: int) -> RemoteForward | None:
        return self._forwards.get(forward_id)

    def forward_ids(self) -> set[int]:
        return set(self._forwards)

    def start(self) -> None:
        self._connect()

    def stop(self) -> None:
        self._stopped = True
        if self._reconnect_call is not None:
            if self._reconnect_call.active():
                self._reconnect_call.cancel()
            self._reconnect_call = None
        connection = self._connection
        if connection is not None and connection.transport is not None:
            try:
                connection.transport.loseConnection()
            except Exception:
                self.logger.debug("failed closing relay control connection", exc_info=True)

    def _connect(self) -> None:
        self._reconnect_call = None
        if self._stopped:
            return
        self.logger.info(
            "connecting to relay server %s:%d%s",
            self.config.server_host,
            self.config.server_port,
            " over TLS" if self._tls_context is not None else "",
        )
        factory = _RelayControlFactory(self)
        if self._tls_context is not None:
            self._connector = reactor.connectSSL(
                self.config.server_host,
                self.config.server_port,
                factory,
                self._tls_context,
                timeout=self.config.connect_timeout,
            )
        else:
            self._connector = reactor.connectTCP(
                self.config.server_host,
                self.config.server_port,
                factory,
                timeout=self.config.connect_timeout,
            )

    def on_registered(self, actual: dict[int, tuple[str, int]]) -> None:
        self._reconnect_delay = self.config.reconnect_interval
        summary = ", ".join(f"{actual[fid][0]}:{actual[fid][1]}" for fid in sorted(actual))
        self.logger.info("remote forwards ready: %s", summary)

    def on_register_failed(self, code: str, message: str) -> None:
        self.logger.error("relay server rejected registration (%s): %s", code, message)
        self._stopped = True
        self.exit_code = 1
        self._stop_reactor()

    def on_connect_failed(self, reason: Failure) -> None:
        self.logger.warning(
            "failed to connect to relay server %s:%d: %s",
            self.config.server_host,
            self.config.server_port,
            reason.getErrorMessage(),
        )
        self._schedule_reconnect()

    def on_connection_lost(self, connection: RelayClientConnection, reason: Failure | None) -> None:
        if self._connection is connection:
            self._connection = None
        if self._stopped:
            return
        self.logger.warning(
            "connection to relay server %s:%d lost",
            self.config.server_host,
            self.config.server_port,
        )
        self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        if self._stopped:
            return
        if not self.config.reconnect:
            self.logger.error("reconnect is disabled; exiting")
            self.exit_code = 1
            self._stop_reactor()
            return
        delay = self._reconnect_delay
        self._reconnect_delay = min(self._reconnect_delay * 2, 30.0)
        self.logger.info("reconnecting in %.1f seconds", delay)
        self._reconnect_call = reactor.callLater(delay, self._connect)

    def _stop_reactor(self) -> None:
        if reactor.running:
            reactor.stop()
