from __future__ import annotations

import base64
import socket

from helpers import RawResponseServer, free_port, recv_all, recv_exact, recv_until


def _basic_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Proxy-Authorization: Basic {token}\r\n"


def _send_http(proxy_port: int, request: bytes, timeout: float = 10.0) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request)
        return recv_all(sock)


def _read_http_response(
    sock: socket.socket, timeout: float = 10.0
) -> tuple[bytes, dict[bytes, bytes], bytes]:
    sock.settimeout(timeout)
    data = recv_until(sock, b"\r\n\r\n")
    head_end = data.index(b"\r\n\r\n") + 4
    head = data[:head_end]
    rest = bytearray(data[head_end:])
    headers: dict[bytes, bytes] = {}
    for line in head.split(b"\r\n")[1:]:
        name, separator, value = line.partition(b":")
        if separator:
            headers.setdefault(name.strip().lower(), value.strip().lower())
    if b"content-length" in headers:
        length = int(headers[b"content-length"])
        while len(rest) < length:
            chunk = sock.recv(4096)
            if not chunk:
                break
            rest.extend(chunk)
        body = bytes(rest[:length])
    else:
        body = bytes(rest)
    return head, headers, body


def _exchange_http(
    proxy_port: int, request: bytes, timeout: float = 10.0
) -> tuple[bytes, dict[bytes, bytes], bytes]:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=timeout) as sock:
        sock.sendall(request)
        return _read_http_response(sock, timeout)


def test_http_proxy_get_and_post(spawn_service, http_target) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        target = f"127.0.0.1:{http_target.port}"
        request = (
            f"GET http://{target}/hello?x=1 HTTP/1.1\r\n"
            f"Host: {target}\r\n"
            "User-Agent: twistunnel-test\r\n"
            "\r\n"
        ).encode()
        head, headers, body = _exchange_http(proxy_port, request)
        assert head.startswith(b"HTTP/1.1 200 OK")
        assert body == b"hello /hello?x=1"
        assert headers.get(b"connection") == b"keep-alive"

        payload = b"payload-data-123"
        request = (
            f"POST http://{target}/submit HTTP/1.1\r\n"
            f"Host: {target}\r\n"
            "Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "\r\n"
        ).encode() + payload
        head, _, body = _exchange_http(proxy_port, request)
        assert head.startswith(b"HTTP/1.1 200 OK")
        assert body == b"posted:" + payload


def test_http_proxy_keepalive_reuses_client_connection(spawn_service, http_target) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        target = f"127.0.0.1:{http_target.port}"
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            for index in range(3):
                request = (
                    f"GET http://{target}/item/{index} HTTP/1.1\r\n"
                    f"Host: {target}\r\n"
                    "Proxy-Connection: keep-alive\r\n"
                    "Connection: keep-alive\r\n"
                    "\r\n"
                ).encode()
                sock.sendall(request)
                head, headers, body = _read_http_response(sock)
                assert head.startswith(b"HTTP/1.1 200 OK")
                assert headers.get(b"connection") == b"keep-alive"
                assert body == f"hello /item/{index}".encode()


def test_http_proxy_client_connection_close(spawn_service, http_target) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        target = f"127.0.0.1:{http_target.port}"
        request = (
            f"GET http://{target}/once HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n"
        ).encode()
        response = _send_http(proxy_port, request)
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b"hello /once" in response


def test_http_proxy_close_delimited_response_closes_connection(spawn_service) -> None:
    proxy_port = free_port()
    raw_response = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nclose-delimited-body"
    with (
        RawResponseServer(raw_response) as upstream,
        spawn_service(
            "proxy",
            "--port",
            str(proxy_port),
            "--no-auth",
            ready_ports=[("127.0.0.1", proxy_port)],
        ),
    ):
        target = f"127.0.0.1:{upstream.port}"
        request = f"GET http://{target}/ HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()
        response = _send_http(proxy_port, request)
        head, _, _ = response.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 200 OK")
        assert b"Connection: close" in head
        assert response.endswith(b"close-delimited-body")


def test_http_proxy_truncated_response_closes_connection(spawn_service) -> None:
    proxy_port = free_port()
    raw_response = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort"
    with (
        RawResponseServer(raw_response) as upstream,
        spawn_service(
            "proxy",
            "--port",
            str(proxy_port),
            "--no-auth",
            ready_ports=[("127.0.0.1", proxy_port)],
        ),
    ):
        target = f"127.0.0.1:{upstream.port}"
        request = f"GET http://{target}/ HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()
        response = _send_http(proxy_port, request)
        head, _, _ = response.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 200 OK")
        assert response.endswith(b"short")


def test_http_proxy_connect_tunnel(spawn_service, echo_server) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.settimeout(5)
            target = f"localhost:{echo_server.port}"
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            head = recv_until(sock, b"\r\n\r\n")
            assert head == b"HTTP/1.1 200 Connection Established\r\n\r\n"
            payload = b"tunnel-payload-" * 300
            sock.sendall(payload)
            assert recv_exact(sock, len(payload)) == payload


def test_http_proxy_connect_early_data(spawn_service, echo_server) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        payload = b"early-tunnel-data-" * 200
        header = b"HTTP/1.1 200 Connection Established\r\n\r\n"
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.settimeout(5)
            target = f"127.0.0.1:{echo_server.port}"
            request = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()
            sock.sendall(request + payload)
            collected = recv_until(sock, b"\r\n\r\n")
            split_at = collected.index(b"\r\n\r\n") + 4
            assert collected[:split_at] == header
            body = bytearray(collected[split_at:])
            while len(body) < len(payload):
                body.extend(sock.recv(4096))
            assert bytes(body[: len(payload)]) == payload


def test_http_proxy_authentication(spawn_service, http_target, echo_server) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--protocol",
        "http",
        "-u",
        "alice",
        "-p",
        "s3cret",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        target = f"127.0.0.1:{http_target.port}"
        base_request = f"GET http://{target}/secret HTTP/1.1\r\nHost: {target}\r\n{{auth}}\r\n"
        response = _send_http(proxy_port, base_request.format(auth="").encode())
        assert response.startswith(b"HTTP/1.1 407 Proxy Authentication Required")
        assert b'Proxy-Authenticate: Basic realm="twistunnel"' in response

        wrong = _basic_header("alice", "wrong")
        response = _send_http(proxy_port, base_request.format(auth=wrong).encode())
        assert response.startswith(b"HTTP/1.1 407")

        right = _basic_header("alice", "s3cret")
        head, headers, body = _exchange_http(proxy_port, base_request.format(auth=right).encode())
        assert head.startswith(b"HTTP/1.1 200 OK")
        assert headers.get(b"connection") == b"keep-alive"
        assert body == b"hello /secret"

        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.settimeout(5)
            connect_target = f"127.0.0.1:{echo_server.port}"
            sock.sendall(
                (
                    f"CONNECT {connect_target} HTTP/1.1\r\n"
                    f"Host: {connect_target}\r\n" + _basic_header("alice", "s3cret") + "\r\n"
                ).encode()
            )
            assert recv_until(sock, b"\r\n\r\n") == (b"HTTP/1.1 200 Connection Established\r\n\r\n")
            sock.sendall(b"auth-tunnel")
            assert recv_exact(sock, 11) == b"auth-tunnel"


def test_http_proxy_errors(spawn_service) -> None:
    proxy_port = free_port()
    unreachable_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--protocol",
        "http",
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        response = _send_http(proxy_port, b"NOT-A-VALID-REQUEST\r\n\r\n")
        assert response.startswith(b"HTTP/1.1 400 Bad Request")

        response = _send_http(
            proxy_port,
            f"GET http://127.0.0.1:{unreachable_port}/ HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{unreachable_port}\r\n\r\n".encode(),
        )
        assert response.startswith(b"HTTP/1.1 502 Bad Gateway")

        response = _send_http(
            proxy_port,
            b"GET /relative HTTP/1.1\r\n\r\n",
        )
        assert response.startswith(b"HTTP/1.1 400 Bad Request")
