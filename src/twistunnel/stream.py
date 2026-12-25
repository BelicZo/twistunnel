from __future__ import annotations

import logging
from collections.abc import Callable

from twisted.internet import protocol, reactor
from twisted.internet.interfaces import IConnector
from twisted.python.failure import Failure

MAX_PENDING_BUFFER = 1024 * 1024


class StreamProtocol(protocol.Protocol):
    def __init__(
        self,
        logger: logging.Logger,
        label: str,
        *,
        on_connected: Callable[[], None] | None = None,
        on_lost: Callable[[StreamProtocol], None] | None = None,
        close_peer_on_lost: bool = True,
    ) -> None:
        self.log = logger
        self.label = label
        self.peer: StreamProtocol | None = None
        self.connected = False
        self.closed = False
        self.on_connected = on_connected
        self.on_lost = on_lost
        self.close_peer_on_lost = close_peer_on_lost
        self.bytes_received = 0
        self.bytes_sent = 0
        self._pending = bytearray()
        self._abort_on_connect = False

    def connectionMade(self) -> None:
        self.connected = True
        if self.closed or self._abort_on_connect:
            self.transport.loseConnection()
            return
        self.log.debug("%s: stream connected", self.label)
        if self.on_connected is not None:
            self.on_connected()
        self._flush_pending()

    def dataReceived(self, data: bytes) -> None:
        self.bytes_received += len(data)
        if self.peer is not None:
            self.peer.deliver(data)

    def deliver(self, data: bytes) -> None:
        if not data or self.closed:
            return
        if self.connected and self.transport is not None:
            self.transport.write(data)
            self.bytes_sent += len(data)
            return
        if len(self._pending) + len(data) > MAX_PENDING_BUFFER:
            self.log.warning(
                "%s: pending buffer exceeded %d bytes, closing stream",
                self.label,
                MAX_PENDING_BUFFER,
            )
            self.close_from_peer()
            return
        self._pending.extend(data)

    def _flush_pending(self) -> None:
        if not self._pending or self.closed or self.transport is None:
            return
        data = bytes(self._pending)
        self._pending.clear()
        self.transport.write(data)
        self.bytes_sent += len(data)

    def connectionLost(self, reason: Failure | None = None) -> None:
        if self.closed:
            return
        self.closed = True
        self.connected = False
        peer, self.peer = self.peer, None
        if peer is not None:
            peer.peer = None
            if self.close_peer_on_lost and not peer.closed:
                peer.close_from_peer()
        self.log.debug(
            "%s: stream lost (recv=%d sent=%d bytes)",
            self.label,
            self.bytes_received,
            self.bytes_sent,
        )
        if self.on_lost is not None:
            self.on_lost(self)

    def close_from_peer(self) -> None:
        if self.closed:
            return
        if self.connected and self.transport is not None:
            self.transport.loseConnection()
        else:
            self.closed = True
            self._abort_on_connect = True


class StreamClientFactory(protocol.ClientFactory):
    def __init__(
        self,
        stream: StreamProtocol,
        on_failure: Callable[[Failure], None],
    ) -> None:
        self._stream = stream
        self._on_failure = on_failure

    def buildProtocol(self, addr: object) -> StreamProtocol:
        return self._stream

    def clientConnectionFailed(self, connector: object, reason: Failure) -> None:
        self._on_failure(reason)


def open_target(
    client: StreamProtocol,
    host: str,
    port: int,
    *,
    logger: logging.Logger,
    timeout: float = 10.0,
    on_connected: Callable[[], None] | None = None,
    on_failed: Callable[[Failure], None] | None = None,
    on_lost: Callable[[StreamProtocol], None] | None = None,
    close_peer_on_lost: bool = True,
) -> tuple[StreamProtocol, IConnector]:
    target = StreamProtocol(
        logger,
        f"{client.label} -> {host}:{port}",
        on_connected=on_connected,
        on_lost=on_lost,
        close_peer_on_lost=close_peer_on_lost,
    )
    target.peer = client
    client.peer = target

    def handle_failure(reason: Failure) -> None:
        target.closed = True
        target.peer = None
        if client.peer is target:
            client.peer = None
        if on_failed is not None:
            on_failed(reason)
        else:
            client.close_from_peer()

    factory = StreamClientFactory(target, handle_failure)
    connector = reactor.connectTCP(host, port, factory, timeout=timeout)
    return target, connector
