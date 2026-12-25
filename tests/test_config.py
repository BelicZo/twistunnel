from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helpers import free_port, recv_all, recv_exact
from twistunnel.config import load_config
from twistunnel.config_template import CONFIG_TEMPLATE


def _http_via_proxy(
    proxy_port: int,
    target_port: int,
    *,
    path: str = "/config",
    username: str | None = None,
    password: str | None = None,
) -> bytes:
    lines = [
        f"GET http://127.0.0.1:{target_port}{path} HTTP/1.1",
        f"Host: 127.0.0.1:{target_port}",
        "Connection: close",
    ]
    if username is not None:
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {token}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode()
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall(request)
        return recv_all(sock)


def test_proxy_from_config_file_and_no_auth_override(
    spawn_service, http_target, tmp_path: Path
) -> None:
    proxy_port = free_port()
    config = tmp_path / "twistunnel.toml"
    config.write_text(
        f"[proxy]\n"
        f'host = "127.0.0.1"\n'
        f"port = {proxy_port}\n"
        f'protocol = "http"\n'
        f'username = "cfguser"\n'
        f'password = "cfgpass"\n'
        f"connect_timeout = 5\n"
        f"\n"
        f"[log]\n"
        f'level = "WARNING"\n'
        f"no_color = true\n",
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "proxy",
        ready_ports=[("127.0.0.1", proxy_port)],
    ):
        response = _http_via_proxy(proxy_port, http_target.port)
        assert response.startswith(b"HTTP/1.1 407")
        response = _http_via_proxy(
            proxy_port,
            http_target.port,
            username="cfguser",
            password="cfgpass",
        )
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b"hello /config" in response

    override_port = free_port()
    with spawn_service(
        "--config",
        str(config),
        "proxy",
        "--port",
        str(override_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", override_port)],
    ):
        response = _http_via_proxy(override_port, http_target.port)
        assert response.startswith(b"HTTP/1.1 200 OK")


def test_proxy_password_from_environment(spawn_service, http_target) -> None:
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--protocol",
        "http",
        "--username",
        "envuser",
        ready_ports=[("127.0.0.1", proxy_port)],
        env={"TWISTUNNEL_PROXY_PASSWORD": "envpass"},
    ):
        response = _http_via_proxy(proxy_port, http_target.port)
        assert response.startswith(b"HTTP/1.1 407")
        response = _http_via_proxy(
            proxy_port,
            http_target.port,
            username="envuser",
            password="envpass",
        )
        assert response.startswith(b"HTTP/1.1 200 OK")


def test_environment_overrides_config_credentials(
    spawn_service, http_target, tmp_path: Path
) -> None:
    proxy_port = free_port()
    config = tmp_path / "proxy.toml"
    config.write_text(
        f"[proxy]\n"
        f"port = {proxy_port}\n"
        f'protocol = "http"\n'
        f'username = "envuser"\n'
        f'password = "config-wrong"\n',
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "proxy",
        ready_ports=[("127.0.0.1", proxy_port)],
        env={"TWISTUNNEL_PROXY_PASSWORD": "envpass"},
    ):
        assert _http_via_proxy(
            proxy_port, http_target.port, username="envuser", password="config-wrong"
        ).startswith(b"HTTP/1.1 407")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="envuser", password="envpass"
        ).startswith(b"HTTP/1.1 200 OK")


def test_forward_rules_from_config_file(spawn_service, echo_server, tmp_path: Path) -> None:
    listen_port = free_port()
    config = tmp_path / "forward.toml"
    config.write_text(
        f"[forward]\n"
        f'local_forwards = ["127.0.0.1:{listen_port}:127.0.0.1:{echo_server.port}"]\n'
        f"connect_timeout = 5\n",
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "forward",
        ready_ports=[("127.0.0.1", listen_port)],
    ):
        payload = b"forward-from-config"
        with socket.create_connection(("127.0.0.1", listen_port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(payload)
            assert recv_exact(sock, len(payload)) == payload


def test_relay_from_config_file(spawn_service, echo_server, tmp_path: Path) -> None:
    control_port = free_port()
    remote_port = free_port()
    config = tmp_path / "relay.toml"
    config.write_text(
        f"""
[relay-server]
host = "127.0.0.1"
port = {control_port}
token = "config-token"

[relay-client]
server-host = "127.0.0.1"
server-port = {control_port}
token = "config-token"
remote_forwards = ["127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}"]
reconnect = true
reconnect-interval = 0.5
""",
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "relay-server",
        ready_ports=[("127.0.0.1", control_port)],
    ):
        with spawn_service(
            "--config",
            str(config),
            "relay-client",
            ready_ports=[("127.0.0.1", remote_port)],
        ):
            payload = b"relay-from-config-" * 10
            with socket.create_connection(("127.0.0.1", remote_port), timeout=5) as sock:
                sock.settimeout(5)
                sock.sendall(payload)
                assert recv_exact(sock, len(payload)) == payload


def test_relay_token_from_environment(spawn_service, echo_server) -> None:
    control_port = free_port()
    remote_port = free_port()
    env = {"TWISTUNNEL_TOKEN": "env-token"}
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        ready_ports=[("127.0.0.1", control_port)],
        env=env,
    ):
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
            ready_ports=[("127.0.0.1", remote_port)],
            env=env,
        ):
            payload = b"relay-token-env"
            with socket.create_connection(("127.0.0.1", remote_port), timeout=5) as sock:
                sock.settimeout(5)
                sock.sendall(payload)
                assert recv_exact(sock, len(payload)) == payload


def test_log_config_and_cli_override(spawn_service, tmp_path: Path) -> None:
    config = tmp_path / "log.toml"
    config.write_text(
        '[log]\nlevel = "DEBUG"\nfile = "from-config.log"\nno_color = true\n',
        encoding="utf-8",
    )
    proxy_port = free_port()
    with spawn_service(
        "proxy",
        "--port",
        str(proxy_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", proxy_port)],
        env={"TWISTUNNEL_CONFIG": str(config)},
    ):
        time.sleep(0.2)
    content = (tmp_path / "from-config.log").read_text(encoding="utf-8")
    assert "DEBUG" in content
    assert "proxy server listening" in content

    cli_log = tmp_path / "from-cli.log"
    override_port = free_port()
    with spawn_service(
        "--config",
        str(config),
        "--log-level",
        "INFO",
        "--log-file",
        str(cli_log),
        "proxy",
        "--port",
        str(override_port),
        "--no-auth",
        ready_ports=[("127.0.0.1", override_port)],
    ):
        time.sleep(0.2)
    cli_content = cli_log.read_text(encoding="utf-8")
    assert "proxy server listening" in cli_content
    assert "DEBUG" not in cli_content


def test_config_paths_expand_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    config_dir = tmp_path / "etc"
    config_dir.mkdir()
    config = config_dir / "twistunnel.toml"
    config.write_text(
        """
[log]
file = "~/logs/twistunnel.log"

[relay-server]
tls_cert = "~/certs/server-cert.pem"
tls_key = "~/certs/server-key.pem"
tls_client_ca = "ca.pem"

[relay-client]
tls = true
tls_ca = "~/certs/ca.pem"
tls_client_cert = "client-cert.pem"
tls_client_key = "~/certs/client-key.pem"
""",
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded.log["file"] == home / "logs" / "twistunnel.log"
    assert loaded.default_map["relay-server"]["tls_cert"] == home / "certs" / "server-cert.pem"
    assert loaded.default_map["relay-server"]["tls_key"] == home / "certs" / "server-key.pem"
    assert loaded.default_map["relay-server"]["tls_client_ca"] == config_dir / "ca.pem"
    assert loaded.default_map["relay-client"]["tls_ca"] == home / "certs" / "ca.pem"
    assert loaded.default_map["relay-client"]["tls_client_cert"] == config_dir / "client-cert.pem"
    assert loaded.default_map["relay-client"]["tls_client_key"] == (
        home / "certs" / "client-key.pem"
    )


def test_cli_path_expands_tilde(cli, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    result = cli(
        "--log-file",
        "~/logs/cli.log",
        "dump-config",
        env={"HOME": str(home), "USERPROFILE": str(home)},
    )
    assert result.returncode == 0, result.stderr
    assert (home / "logs" / "cli.log").exists()


def test_dump_config_template(cli, tmp_path: Path) -> None:
    result = cli("dump-config")
    assert result.returncode == 0, result.stderr
    template = result.stdout
    assert template == CONFIG_TEMPLATE
    for needle in (
        "# twistunnel 配置文件示例 / 模板",
        "[log]",
        "[forward]",
        "[proxy]",
        "[relay-server]",
        "[relay-client]",
        "TWISTUNNEL_PROXY_PASSWORD",
        "hash-secret",
        "tls_cert",
        "tls_client_ca",
        "tls_server_name",
        "tls_client_cert",
    ):
        assert needle in template

    template_path = tmp_path / "template.toml"
    template_path.write_text(template, encoding="utf-8")
    loaded = load_config(template_path)
    assert loaded.default_map["forward"]["specs"] == ("127.0.0.1:8080:example.com:80",)
    assert loaded.default_map["forward"]["connect_timeout"] == 10.0
    assert loaded.default_map["proxy"]["port"] == 1080
    assert loaded.default_map["proxy"]["username"] == "alice"
    assert loaded.default_map["relay-server"]["token"] == "change-me-token"
    assert loaded.default_map["relay-client"]["specs"] == ("127.0.0.1:9000:127.0.0.1:22",)
    assert loaded.default_map["relay-client"]["reconnect"] is True
    assert loaded.log["level"] == "INFO"
    assert loaded.proxy_users is None

    example = Path(__file__).resolve().parents[1] / "examples" / "twistunnel.toml.example"
    assert example.read_text(encoding="utf-8") == template

    out_path = tmp_path / "out" / "twistunnel.toml"
    result = cli("dump-config", "--output", str(out_path))
    assert result.returncode == 0, result.stderr
    assert out_path.read_text(encoding="utf-8") == template
    result = cli("dump-config", "-o", str(out_path))
    assert result.returncode == 2
    assert "已存在" in result.stderr
    result = cli("dump-config", "-o", str(out_path), "--force")
    assert result.returncode == 0, result.stderr
    assert out_path.read_text(encoding="utf-8") == template


def test_dump_config_survives_non_utf8_stdout_encoding() -> None:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "cp1252"
    result = subprocess.run(
        [sys.executable, "-m", "twistunnel", "dump-config"],
        capture_output=True,
        timeout=30,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout.decode("utf-8") == CONFIG_TEMPLATE


def test_invalid_config_file_errors(cli, tmp_path: Path) -> None:
    cases = [
        ("[unknown]\nx = 1\n", "不支持的配置段"),
        ("[proxy]\nnope = 1\n", "不支持的配置项"),
        ("[proxy]\npassword = 123\n", "必须是字符串"),
        ('[proxy\npassword = "x"\n', "格式错误"),
        ('[proxy]\nprotocol = "bogus"\n', "Invalid value"),
    ]
    for index, (text, expected) in enumerate(cases):
        path = tmp_path / f"bad-{index}.toml"
        path.write_text(text, encoding="utf-8")
        result = cli("--config", str(path), "proxy")
        assert result.returncode == 2, result.stderr
        assert expected in result.stderr
        assert "123" not in result.stderr
