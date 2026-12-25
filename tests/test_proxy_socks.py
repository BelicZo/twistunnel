from __future__ import annotations

import socket
import struct

from helpers import free_port, recv_exact, recv_until


def _open_socks(proxy_port: int) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=5)
    sock.settimeout(5)
    return sock


def _greet_no_auth(sock: socket.socket) -> None:
    sock.sendall(b"\x05\x01\x00")
    assert recv_exact(sock, 2) == b"\x05\x00"


def _greet_userpass(sock: socket.socket, username: str, password: str) -> bytes:
    sock.sendall(b"\x05\x02\x00\x02")
    assert recv_exact(sock, 2) == b"\x05\x02"
    user = username.encode()
    secret = password.encode()
    sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(secret)]) + secret)
    return recv_exact(sock, 2)


def _connect_ipv4(sock: socket.socket, host: str, port: int) -> bytes:
    sock.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(host) + struct.pack("!H", port))
    return recv_exact(sock, 10)


def _connect_domain(sock: socket.socket, host: str, port: int) -> bytes:
    encoded = host.encode("ascii")
    sock.sendall(b"\x05\x01\x00\x03" + bytes([len(encoded)]) + encoded + struct.pack("!H", port))
    return recv_exact(sock, 10)


def test_socks5_no_auth_connect(spawn_service, echo_server) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with _open_socks(proxy_port) as sock:
            _greet_no_auth(sock)
            payload = b"socks-echo-" * 500
            request = (
                b"\x05\x01\x00\x01"
                + socket.inet_aton("127.0.0.1")
                + struct.pack("!H", echo_server.port)
            )
            sock.sendall(request + payload)
            assert recv_exact(sock, 10)[:2] == b"\x05\x00"
            assert recv_exact(sock, len(payload)) == payload


def test_socks5_authentication_flow(spawn_service, echo_server) -> None:
    proxy_port = free_port()
    unused_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--protocol",
        "socks5",
        "-u",
        "alice",
        "-p",
        "s3cret",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with _open_socks(proxy_port) as sock:
            sock.sendall(b"\x05\x01\x00")
            assert recv_exact(sock, 2) == b"\x05\xff"
            assert sock.recv(1) == b""

        with _open_socks(proxy_port) as sock:
            assert _greet_userpass(sock, "alice", "wrong") == b"\x01\x01"
            assert sock.recv(1) == b""

        with _open_socks(proxy_port) as sock:
            assert _greet_userpass(sock, "alice", "s3cret") == b"\x01\x00"
            reply = _connect_domain(sock, "localhost", echo_server.port)
            assert reply[:2] == b"\x05\x00"
            payload = b"domain-socks-" * 100
            sock.sendall(payload)
            assert recv_exact(sock, len(payload)) == payload

        with _open_socks(proxy_port) as sock:
            assert _greet_userpass(sock, "alice", "s3cret") == b"\x01\x00"
            sock.sendall(
                b"\x05\x02\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", 80)
            )
            reply = recv_exact(sock, 10)
            assert reply[1] == 0x07

        with _open_socks(proxy_port) as sock:
            assert _greet_userpass(sock, "alice", "s3cret") == b"\x01\x00"
            reply = _connect_ipv4(sock, "127.0.0.1", unused_port)
            assert reply[1] == 0x05


def test_single_port_auto_detects_socks_and_http(spawn_service, echo_server, http_target) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with _open_socks(proxy_port) as sock:
            _greet_no_auth(sock)
            reply = _connect_ipv4(sock, "127.0.0.1", echo_server.port)
            assert reply[:2] == b"\x05\x00"
            sock.sendall(b"via-socks")
            assert recv_exact(sock, 9) == b"via-socks"

        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.settimeout(5)
            target = f"127.0.0.1:{echo_server.port}"
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            assert recv_until(sock, b"\r\n\r\n") == (b"HTTP/1.1 200 Connection Established\r\n\r\n")
            sock.sendall(b"via-http")
            assert recv_exact(sock, 8) == b"via-http"

        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.settimeout(5)
            target = f"127.0.0.1:{http_target.port}"
            sock.sendall(f"GET http://{target}/both HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            response = recv_until(sock, b"hello /both")
            assert response.startswith(b"HTTP/1.1 200 OK")
