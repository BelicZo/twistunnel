from __future__ import annotations

import logging

from twisted.internet import protocol, reactor
from twisted.internet.interfaces import IListeningPort
from twisted.python.failure import Failure

from .endpoints import ForwardSpec
from .stream import StreamProtocol, open_target


class ForwardConnection(StreamProtocol):
    def __init__(
        self,
        *,
        peer_label: str,
        target_host: str,
        target_port: int,
        connect_timeout: float,
        logger: logging.Logger,
    ) -> None:
        super().__init__(
            logger,
            f"forward {peer_label} -> {target_host}:{target_port}",
        )
        self._target_host = target_host
        self._target_port = target_port
        self._connect_timeout = connect_timeout

    def connectionMade(self) -> None:
        super().connectionMade()
        self.log.debug("%s: accepted", self.label)

        def on_failed(failure: Failure) -> None:
            self.log.warning("%s: target connect failed: %s", self.label, failure.getErrorMessage())
            self.close_from_peer()

        open_target(
            self,
            self._target_host,
            self._target_port,
            logger=self.log,
            timeout=self._connect_timeout,
            on_failed=on_failed,
        )

    def connectionLost(self, reason: Failure | None = None) -> None:
        if not self.closed:
            self.log.info(
                "%s: closed (recv=%d sent=%d bytes)",
                self.label,
                self.bytes_received,
                self.bytes_sent,
            )
        super().connectionLost(reason)


class ForwardFactory(protocol.ServerFactory):
    def __init__(
        self,
        spec: ForwardSpec,
        *,
        connect_timeout: float,
        logger: logging.Logger,
    ) -> None:
        self._spec = spec
        self._connect_timeout = connect_timeout
        self._log = logger

    def buildProtocol(self, addr: object) -> ForwardConnection:
        host = getattr(addr, "host", "unknown")
        port = getattr(addr, "port", 0)
        return ForwardConnection(
            peer_label=f"{host}:{port}",
            target_host=self._spec.target_host,
            target_port=self._spec.target_port,
            connect_timeout=self._connect_timeout,
            logger=self._log,
        )


def start_local_forward(
    spec: ForwardSpec,
    *,
    connect_timeout: float = 10.0,
    logger: logging.Logger | None = None,
) -> IListeningPort:
    log = logger or logging.getLogger("twistunnel.forward")
    factory = ForwardFactory(spec, connect_timeout=connect_timeout, logger=log)
    return reactor.listenTCP(spec.listen_port, factory, interface=spec.listen_host)
