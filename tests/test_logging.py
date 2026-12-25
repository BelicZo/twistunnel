from __future__ import annotations

import socket
import time
from pathlib import Path

from helpers import free_port


def test_log_file_and_debug_level(spawn_service, tmp_path: Path) -> None:
    proxy_port = free_port()
    log_path = tmp_path / "twistunnel.log"
    with spawn_service(
        "--log-level",
        "DEBUG",
        "--no-color",
        "--log-file",
        str(log_path),
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5):
            pass
        time.sleep(0.3)
        content = log_path.read_text(encoding="utf-8")
        assert "DEBUG" in content
        assert "twistunnel.proxy" in content
        assert "proxy server listening" in content
        assert "accepted" in content


def test_info_level_hides_debug(spawn_service, tmp_path: Path) -> None:
    proxy_port = free_port()
    log_path = tmp_path / "info.log"
    with spawn_service(
        "--no-color",
        "--log-file",
        str(log_path),
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5):
            pass
        time.sleep(0.3)
        content = log_path.read_text(encoding="utf-8")
        assert "proxy server listening" in content
        assert "INFO" in content
        assert "DEBUG" not in content
        assert "accepted" not in content


def test_verbose_and_quiet_flags(spawn_service) -> None:
    verbose_port = free_port()
    with spawn_service(
        "-v",
        "--no-color",
        "proxy",
        "--port",
        str(verbose_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", verbose_port)],
    ) as service:
        with socket.create_connection(("127.0.0.1", verbose_port), timeout=5):
            pass
        time.sleep(0.3)
        logs = service.logs()
        assert "DEBUG" in logs
        assert "twistunnel.proxy" in logs
        assert "accepted" in logs

    quiet_port = free_port()
    with spawn_service(
        "-qqq",
        "--no-color",
        "proxy",
        "--port",
        str(quiet_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", quiet_port)],
    ) as service:
        with socket.create_connection(("127.0.0.1", quiet_port), timeout=5):
            pass
        time.sleep(0.3)
        logs = service.logs()
        assert "proxy server listening" not in logs
        assert "authentication is DISABLED" not in logs


def test_proxy_service_logs(spawn_service, echo_server) -> None:
    proxy_port = free_port()
    with spawn_service(
        "--log-level",
        "DEBUG",
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
    ) as service:
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            sock.sendall(b"\x05\x01\x00")
            assert sock.recv(2) == b"\x05\x00"
        time.sleep(0.3)
        logs = service.logs()
        assert "proxy server listening" in logs
        assert "authentication is DISABLED" in logs
        assert "SOCKS5 is not enabled" not in logs
        assert "DEBUG" in logs
