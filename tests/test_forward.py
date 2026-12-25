from __future__ import annotations

import socket

from helpers import free_port, recv_exact


def test_local_forward_echo(spawn_service, echo_server) -> None:
    listen_port = free_port()
    with spawn_service(
        "forward",
        "-L",
        f"127.0.0.1:{listen_port}:127.0.0.1:{echo_server.port}",
        ready_ports=[("127.0.0.1", listen_port)],
    ):
        payload = b"local-forward-hello-" * 500
        with socket.create_connection(("127.0.0.1", listen_port), timeout=5) as sock:
            sock.sendall(payload)
            assert recv_exact(sock, len(payload)) == payload


def test_local_forward_multiple_rules(spawn_service, echo_server) -> None:
    first_port = free_port()
    second_port = free_port()
    with spawn_service(
        "forward",
        "-L",
        f"127.0.0.1:{first_port}:127.0.0.1:{echo_server.port}",
        "-L",
        f"{second_port}:localhost:{echo_server.port}",
        ready_ports=[
            ("127.0.0.1", first_port),
            ("127.0.0.1", second_port),
        ],
    ):
        for port in (first_port, second_port):
            payload = f"hello-{port}".encode()
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(payload)
                assert recv_exact(sock, len(payload)) == payload


def test_local_forward_target_unreachable_closes_client(spawn_service) -> None:
    listen_port = free_port()
    unreachable_port = free_port()
    with spawn_service(
        "forward",
        "-L",
        f"127.0.0.1:{listen_port}:127.0.0.1:{unreachable_port}",
        ready_ports=[("127.0.0.1", listen_port)],
    ):
        with socket.create_connection(("127.0.0.1", listen_port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(b"hello")
            assert sock.recv(1024) == b""
