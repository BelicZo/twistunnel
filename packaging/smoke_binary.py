from __future__ import annotations

import base64
import contextlib
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from twistunnel.credentials import hash_secret

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "dist" / "bin"


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"SMOKE TEST FAILED: {message}")


def find_binary(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit)
        check(path.is_file(), f"binary not found: {path}")
        return path.resolve()
    if os.name == "nt":
        candidates = sorted(BIN_DIR.glob("twistunnel-*.exe"))
    else:
        candidates = sorted(
            path
            for path in BIN_DIR.glob("twistunnel-*")
            if not path.name.endswith(".sha256") and os.access(path, os.X_OK)
        )
    check(bool(candidates), f"no built binary found in {BIN_DIR}; run build_binary.py first")
    return candidates[-1].resolve()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def recv_exact(sock: socket.socket, size: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = sock.recv(size - len(buffer))
        if not chunk:
            raise SystemExit(
                f"SMOKE TEST FAILED: connection closed after {len(buffer)} of {size} bytes"
            )
        buffer.extend(chunk)
    return bytes(buffer)


def recv_until(sock: socket.socket, marker: bytes, limit: int = 65536) -> bytes:
    buffer = bytearray()
    while marker not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise SystemExit(f"SMOKE TEST FAILED: response exceeded {limit} bytes")
    return bytes(buffer)


def recv_all(sock: socket.socket, limit: int = 1024 * 1024) -> bytes:
    buffer = bytearray()
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise SystemExit(f"SMOKE TEST FAILED: response exceeded {limit} bytes")
    return bytes(buffer)


def wait_for_port(
    port: int,
    proc: subprocess.Popen[bytes],
    stderr_path: Path,
    timeout: float = 30.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            logs = stderr_path.read_text(encoding="utf-8", errors="replace")
            raise SystemExit(
                f"SMOKE TEST FAILED: process exited with code {proc.returncode}\n{logs}"
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    logs = stderr_path.read_text(encoding="utf-8", errors="replace")
    raise SystemExit(f"SMOKE TEST FAILED: port {port} not ready in {timeout}s\n{logs}")


def terminate(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@contextlib.contextmanager
def spawn_binary(
    binary: Path,
    *args: str,
    ready_ports: list[int],
    env: dict[str, str] | None = None,
) -> Iterator[subprocess.Popen[bytes]]:
    fd, name = tempfile.mkstemp(suffix=".log")
    os.close(fd)
    stderr_path = Path(name)
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    with stderr_path.open("wb") as stderr_file:
        proc = subprocess.Popen(
            [str(binary), *args],
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            env=full_env,
        )
    try:
        for port in ready_ports:
            wait_for_port(port, proc, stderr_path)
        yield proc
    finally:
        terminate(proc)
        try:
            stderr_path.unlink(missing_ok=True)
        except OSError:
            pass


def run_cli(
    binary: Path,
    *args: str,
    timeout: float = 30.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    return subprocess.run(
        [str(binary), *args],
        capture_output=True,
        timeout=timeout,
        check=False,
        env=full_env,
    )


class EchoServer:
    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]
        self._socket.listen(16)
        self._socket.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._socket.accept()
            except OSError:
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _handle(conn: socket.socket) -> None:
        with conn:
            while True:
                try:
                    data = conn.recv(65536)
                except OSError:
                    break
                if not data:
                    break
                conn.sendall(data)

    def close(self) -> None:
        self._stop.set()
        try:
            self._socket.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


class _SmokeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return None

    def do_GET(self) -> None:
        body = f"smoke-http-ok {self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HttpServer:
    def __init__(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def echo_roundtrip(port: int, payload: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall(payload)
        received = recv_exact(sock, len(payload))
    check(received == payload, "echo payload mismatch")


def read_http_response(
    sock: socket.socket,
) -> tuple[bytes, dict[bytes, bytes], bytes]:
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


def http_request_via_proxy(
    proxy_port: int,
    target_port: int,
    auth: tuple[str, str] | None,
) -> bytes:
    lines = [
        f"GET http://127.0.0.1:{target_port}/smoke HTTP/1.1",
        f"Host: 127.0.0.1:{target_port}",
    ]
    if auth is not None:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {token}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode()
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall(request)
        head, _, body = read_http_response(sock)
        return head + body


def http_connect_roundtrip(
    proxy_port: int,
    target_port: int,
    auth: tuple[str, str],
) -> None:
    token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    target = f"localhost:{target_port}"
    request = (
        f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Authorization: Basic {token}\r\n\r\n"
    ).encode()
    payload = b"binary-connect-ok-" * 20
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall(request)
        head = recv_until(sock, b"\r\n\r\n")
        check(head.startswith(b"HTTP/1.1 200"), f"CONNECT failed: {head[:80]!r}")
        sock.sendall(payload)
        check(recv_exact(sock, len(payload)) == payload, "CONNECT tunnel echo mismatch")


def socks_auth_roundtrip(
    proxy_port: int,
    target_port: int,
    username: str,
    password: str,
) -> None:
    user = username.encode()
    secret = password.encode()
    payload = b"binary-socks-ok-" * 20
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall(b"\x05\x02\x00\x02")
        check(recv_exact(sock, 2) == b"\x05\x02", "SOCKS5 method negotiation failed")
        sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(secret)]) + secret)
        check(recv_exact(sock, 2) == b"\x01\x00", "SOCKS5 username/password auth failed")
        sock.sendall(
            b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", target_port)
        )
        reply = recv_exact(sock, 10)
        check(reply[:2] == b"\x05\x00", f"SOCKS5 CONNECT failed: {reply!r}")
        sock.sendall(payload)
        check(recv_exact(sock, len(payload)) == payload, "SOCKS5 echo mismatch")


def smoke_version(binary: Path) -> None:
    result = run_cli(binary, "--version")
    check(result.returncode == 0, f"--version failed: {result.stderr!r}")
    check(b"twistunnel" in result.stdout.lower(), "unexpected --version output")


def smoke_dump_config(binary: Path) -> None:
    result = run_cli(binary, "dump-config")
    check(result.returncode == 0, f"dump-config failed: {result.stderr!r}")
    output = result.stdout.decode("utf-8", errors="replace")
    for needle in ("[proxy.users]", "[relay-client]", "hash-secret", "dump-config"):
        check(needle in output, f"dump-config output missing {needle!r}")
    print("  dump-config: ok")


def smoke_forward(binary: Path, echo: EchoServer) -> None:
    listen_port = free_port()
    with spawn_binary(
        binary,
        "forward",
        "-L",
        f"127.0.0.1:{listen_port}:127.0.0.1:{echo.port}",
        ready_ports=[listen_port],
    ):
        echo_roundtrip(listen_port, b"binary-forward-ok")
    print("  forward: ok")


def smoke_proxy(binary: Path, echo: EchoServer, http_server: HttpServer) -> None:
    proxy_port = free_port()
    credentials = ("smoke", "secret")
    with spawn_binary(
        binary,
        "proxy",
        "--port",
        str(proxy_port),
        "--username",
        credentials[0],
        ready_ports=[proxy_port],
        env={"TWISTUNNEL_PROXY_PASSWORD": credentials[1]},
    ):
        unauthorized = http_request_via_proxy(proxy_port, http_server.port, auth=None)
        check(
            unauthorized.startswith(b"HTTP/1.1 407"),
            f"expected 407 without credentials, got {unauthorized[:60]!r}",
        )

        authorized = http_request_via_proxy(proxy_port, http_server.port, auth=credentials)
        check(authorized.startswith(b"HTTP/1.1 200"), "HTTP proxy GET failed")
        check(b"smoke-http-ok /smoke" in authorized, "HTTP proxy response mismatch")

        token = base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()).decode()
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=10) as sock:
            sock.settimeout(10)
            for path in ("/first", "/second"):
                request = (
                    f"GET http://127.0.0.1:{http_server.port}{path} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{http_server.port}\r\n"
                    f"Proxy-Authorization: Basic {token}\r\n"
                    "Proxy-Connection: keep-alive\r\n"
                    "\r\n"
                ).encode()
                sock.sendall(request)
                head, headers, body = read_http_response(sock)
                check(head.startswith(b"HTTP/1.1 200"), "HTTP proxy keep-alive GET failed")
                check(
                    headers.get(b"connection") == b"keep-alive",
                    f"expected keep-alive response header, got {headers.get(b'connection')!r}",
                )
                check(
                    body == f"smoke-http-ok {path}".encode(),
                    f"HTTP proxy keep-alive body mismatch: {body!r}",
                )

        http_connect_roundtrip(proxy_port, echo.port, credentials)
        socks_auth_roundtrip(proxy_port, echo.port, *credentials)
    print("  proxy (SOCKS5 + HTTP + auth): ok")


def smoke_relay(binary: Path, echo: EchoServer) -> None:
    control_port = free_port()
    remote_port = free_port()
    env = {"TWISTUNNEL_TOKEN": "smoke-token"}
    with (
        spawn_binary(
            binary,
            "relay-server",
            "--host",
            "127.0.0.1",
            "--port",
            str(control_port),
            ready_ports=[control_port],
            env=env,
        ),
        spawn_binary(
            binary,
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo.port}",
            "--reconnect-interval",
            "0.5",
            ready_ports=[remote_port],
            env=env,
        ),
    ):
        echo_roundtrip(remote_port, b"binary-relay-ok")
    print("  relay (server + client, token from env): ok")


def smoke_config(binary: Path, http_server: HttpServer) -> None:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        proxy_port = free_port()
        config = tmp / "config.toml"
        hashed_password = hash_secret("cfgpass", iterations=1000)
        config.write_text(
            f"[proxy]\n"
            f'host = "127.0.0.1"\n'
            f"port = {proxy_port}\n"
            f'protocol = "http"\n'
            f"\n"
            f"[proxy.users]\n"
            f'cfguser = "{hashed_password}"\n'
            f"\n"
            f"[log]\n"
            f'level = "DEBUG"\n'
            f'file = "from-config.log"\n'
            f"no_color = true\n",
            encoding="utf-8",
        )
        with spawn_binary(
            binary,
            "--config",
            str(config),
            "proxy",
            ready_ports=[proxy_port],
        ):
            unauthorized = http_request_via_proxy(proxy_port, http_server.port, auth=None)
            check(
                unauthorized.startswith(b"HTTP/1.1 407"),
                f"expected 407 without credentials, got {unauthorized[:60]!r}",
            )
            wrong = http_request_via_proxy(
                proxy_port, http_server.port, auth=("cfguser", "wrongpass")
            )
            check(
                wrong.startswith(b"HTTP/1.1 407"),
                f"expected 407 with wrong password, got {wrong[:60]!r}",
            )
            authorized = http_request_via_proxy(
                proxy_port, http_server.port, auth=("cfguser", "cfgpass")
            )
            check(authorized.startswith(b"HTTP/1.1 200"), "config-based HTTP proxy GET failed")
        log_content = (tmp / "from-config.log").read_text(encoding="utf-8")
        check("DEBUG" in log_content, "config file logging level was not applied")
        check("proxy server listening" in log_content, "config file log output missing")
    print("  config file (hashed proxy users + log): ok")


def main() -> int:
    binary = find_binary(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"Smoke testing binary: {binary}")
    smoke_version(binary)
    print("  version: ok")
    smoke_dump_config(binary)

    echo = EchoServer()
    http_server = HttpServer()
    try:
        smoke_forward(binary, echo)
        smoke_proxy(binary, echo, http_server)
        smoke_config(binary, http_server)
        smoke_relay(binary, echo)
    finally:
        echo.close()
        http_server.close()

    print("Binary smoke test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
