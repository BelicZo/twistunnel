from __future__ import annotations

import socket

from helpers import free_port, recv_exact, wait_for_port


def _echo_through(port: int, payload: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(payload)
        assert recv_exact(sock, len(payload)) == payload


def test_relay_remote_forward(spawn_service, echo_server) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--token",
        "secret-token",
        ready_ports=[("127.0.0.1", control_port)],
    ):
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--token",
            "secret-token",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
            "--reconnect-interval",
            "0.5",
            ready_ports=[("127.0.0.1", remote_port)],
        ):
            _echo_through(remote_port, b"remote-forward-hello-" * 500)


def test_relay_multiple_remote_forwards(spawn_service, echo_server) -> None:
    control_port = free_port()
    first_remote = free_port()
    second_remote = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "-R",
            f"127.0.0.1:{first_remote}:127.0.0.1:{echo_server.port}",
            "-R",
            f"127.0.0.1:{second_remote}:localhost:{echo_server.port}",
            ready_ports=[
                ("127.0.0.1", first_remote),
                ("127.0.0.1", second_remote),
            ],
        ):
            _echo_through(first_remote, b"first-stream-" * 100)
            _echo_through(second_remote, b"second-stream-" * 100)


def test_relay_client_rejects_bad_token(cli, spawn_service) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--token",
        "good-token",
        ready_ports=[("127.0.0.1", control_port)],
    ) as server_service:
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--token",
            "bad-token",
            "--no-reconnect",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
        server_logs = server_service.logs()
    assert result.returncode == 1
    assert "auth_failed" in result.stderr
    assert "rejected registration" in result.stderr
    assert "token authentication failed" in server_logs
    assert "bad-token" not in server_logs


def test_relay_client_exits_when_no_reconnect(cli) -> None:
    control_port = free_port()
    remote_port = free_port()
    result = cli(
        "relay-client",
        "--server-host",
        "127.0.0.1",
        "--server-port",
        str(control_port),
        "--no-reconnect",
        "--connect-timeout",
        "2",
        "-R",
        f"127.0.0.1:{remote_port}:127.0.0.1:1",
        timeout=20,
    )
    assert result.returncode == 1
    assert "failed to connect to relay server" in result.stderr


def test_relay_client_reconnects(spawn_service, echo_server) -> None:
    control_port = free_port()
    remote_port = free_port()
    server_args = (
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--token",
        "reconnect-token",
    )
    client_args = (
        "relay-client",
        "--server-host",
        "127.0.0.1",
        "--server-port",
        str(control_port),
        "--token",
        "reconnect-token",
        "--reconnect-interval",
        "0.3",
        "--connect-timeout",
        "2",
        "-R",
        f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
    )
    with spawn_service(*server_args, ready_ports=[("127.0.0.1", control_port)]) as server:
        with spawn_service(*client_args, ready_ports=[("127.0.0.1", remote_port)]) as client:
            _echo_through(remote_port, b"before-restart")
            server.proc.terminate()
            server.proc.wait(timeout=5)
            with spawn_service(*server_args, ready_ports=[("127.0.0.1", control_port)]):
                wait_for_port("127.0.0.1", remote_port, proc=client.proc, timeout=20)
                _echo_through(remote_port, b"after-restart")
