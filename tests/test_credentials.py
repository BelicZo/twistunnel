from __future__ import annotations

import base64
import socket
import struct
from pathlib import Path

import pytest

from helpers import free_port, recv_all, recv_exact
from twistunnel.credentials import (
    DEFAULT_ITERATIONS,
    CredentialStore,
    hash_secret,
    is_hashed_secret,
    validate_stored_secret,
    verify_password,
)


def _http_via_proxy(
    proxy_port: int,
    target_port: int,
    *,
    username: str | None = None,
    password: str | None = None,
) -> bytes:
    lines = [
        f"GET http://127.0.0.1:{target_port}/users HTTP/1.1",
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


def _socks5_auth_connect(
    proxy_port: int,
    username: str,
    password: str,
    target_port: int,
) -> bytes:
    user = username.encode()
    secret = password.encode()
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(b"\x05\x02\x00\x02")
        assert recv_exact(sock, 2) == b"\x05\x02"
        sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(secret)]) + secret)
        auth_reply = recv_exact(sock, 2)
        if auth_reply != b"\x01\x00":
            return auth_reply
        sock.sendall(
            b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", target_port)
        )
        reply = recv_exact(sock, 10)
        if reply[:2] != b"\x05\x00":
            return reply
        sock.sendall(b"users-ok")
        assert recv_exact(sock, 8) == b"users-ok"
        return auth_reply


def test_hash_secret_and_verify() -> None:
    hashed = hash_secret("s3cret", iterations=1000)
    assert is_hashed_secret(hashed)
    assert hashed.startswith("pbkdf2_sha256$1000$")
    assert verify_password("s3cret", hashed)
    assert not verify_password("wrong", hashed)
    assert verify_password("plain", "plain")
    assert not verify_password("wrong", "plain")
    validate_stored_secret(hashed)
    validate_stored_secret("plain")
    assert hash_secret("s3cret", iterations=1000) != hashed

    default_hash = hash_secret("value")
    assert default_hash.startswith(f"pbkdf2_sha256${DEFAULT_ITERATIONS}$")
    assert verify_password("value", default_hash)

    assert not verify_password("s3cret", "pbkdf2_sha256$bad")
    with pytest.raises(ValueError):
        validate_stored_secret("pbkdf2_sha256$bad")
    with pytest.raises(ValueError):
        validate_stored_secret("")
    with pytest.raises(ValueError):
        hash_secret("")
    with pytest.raises(ValueError):
        hash_secret("value", iterations=1)


def test_credential_store_multiple_users() -> None:
    store = CredentialStore(
        {
            "alice": hash_secret("alice-pass", iterations=1000),
            "bob": "bob-plain",
        }
    )
    assert len(store) == 2
    assert store
    assert store.verify(b"alice", b"alice-pass")
    assert store.verify(b"alice", b"alice-pass")
    assert store.verify(b"bob", b"bob-plain")
    assert not store.verify(b"bob", b"wrong")
    assert not store.verify(b"nobody", b"alice-pass")
    assert not store.verify(b"\xff", b"whatever")
    assert not store.verify(b"alice", b"\xff")

    with pytest.raises(ValueError):
        CredentialStore({})
    with pytest.raises(ValueError):
        CredentialStore({"": "secret"})
    with pytest.raises(ValueError):
        CredentialStore({"alice": "pbkdf2_sha256$bad"})


def test_hash_secret_cli(cli) -> None:
    result = cli("hash-secret", "--stdin", "--iterations", "1000", input_text="cli-secret\n")
    assert result.returncode == 0, result.stderr
    hashed = result.stdout.strip()
    assert hashed.startswith("pbkdf2_sha256$1000$")
    assert verify_password("cli-secret", hashed)

    result = cli("hash-secret", "--stdin", input_text="\n")
    assert result.returncode == 2


def test_proxy_multi_users_from_config(
    spawn_service, http_target, echo_server, tmp_path: Path
) -> None:
    proxy_port = free_port()
    alice_hash = hash_secret("alice-pass", iterations=1000)
    bob_hash = hash_secret("bob-pass", iterations=1000)
    config = tmp_path / "users.toml"
    config.write_text(
        f"[proxy]\n"
        f'host = "127.0.0.1"\n'
        f"port = {proxy_port}\n"
        f'protocol = "both"\n'
        f"\n"
        f"[proxy.users]\n"
        f'alice = "{alice_hash}"\n'
        f'bob = "{bob_hash}"\n',
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "proxy",
        ready_ports=[("127.0.0.1", proxy_port)],
    ) as service:
        assert _http_via_proxy(proxy_port, http_target.port).startswith(b"HTTP/1.1 407")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="alice", password="alice-pass"
        ).startswith(b"HTTP/1.1 200 OK")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="bob", password="bob-pass"
        ).startswith(b"HTTP/1.1 200 OK")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="alice", password="bob-pass"
        ).startswith(b"HTTP/1.1 407")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="carol", password="whatever"
        ).startswith(b"HTTP/1.1 407")

        assert (
            _socks5_auth_connect(proxy_port, "alice", "alice-pass", echo_server.port) == b"\x01\x00"
        )
        assert _socks5_auth_connect(proxy_port, "bob", "bob-pass", echo_server.port) == b"\x01\x00"
        assert (
            _socks5_auth_connect(proxy_port, "bob", "alice-pass", echo_server.port) == b"\x01\x01"
        )

        logs = service.logs()
        assert "HTTP proxy authentication succeeded for user 'alice'" in logs
        assert "SOCKS5 authentication succeeded for user 'alice'" in logs
        assert "HTTP proxy authentication succeeded for user 'bob'" in logs
        assert "authentication failed for user 'carol'" in logs
        assert "SOCKS5 authentication failed for user 'bob'" in logs
        assert "authentication failed: missing or malformed Proxy-Authorization header" in logs
        assert "alice-pass" not in logs
        assert "bob-pass" not in logs
        assert "pbkdf2_sha256" not in logs


def test_proxy_single_user_option_overrides_config_users(
    spawn_service, http_target, tmp_path: Path
) -> None:
    proxy_port = free_port()
    config = tmp_path / "users.toml"
    config.write_text(
        f"[proxy]\n"
        f"port = {proxy_port}\n"
        f'protocol = "http"\n'
        f"\n"
        f"[proxy.users]\n"
        f'alice = "{hash_secret("alice-pass", iterations=1000)}"\n',
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "proxy",
        "--username",
        "single",
        ready_ports=[("127.0.0.1", proxy_port)],
        env={"TWISTUNNEL_PROXY_PASSWORD": "single-pass"},
    ):
        assert _http_via_proxy(
            proxy_port, http_target.port, username="single", password="single-pass"
        ).startswith(b"HTTP/1.1 200 OK")
        assert _http_via_proxy(
            proxy_port, http_target.port, username="alice", password="alice-pass"
        ).startswith(b"HTTP/1.1 407")


def test_relay_hashed_token_in_config(spawn_service, echo_server, tmp_path: Path) -> None:
    control_port = free_port()
    remote_port = free_port()
    config = tmp_path / "relay.toml"
    config.write_text(
        f"[relay-server]\n"
        f'host = "127.0.0.1"\n'
        f"port = {control_port}\n"
        f'token = "{hash_secret("relay-plain-token", iterations=1000)}"\n',
        encoding="utf-8",
    )
    with spawn_service(
        "--config",
        str(config),
        "relay-server",
        ready_ports=[("127.0.0.1", control_port)],
    ) as server_service:
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--token",
            "relay-plain-token",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
            ready_ports=[("127.0.0.1", remote_port)],
        ):
            payload = b"hashed-token-relay"
            with socket.create_connection(("127.0.0.1", remote_port), timeout=5) as sock:
                sock.settimeout(5)
                sock.sendall(payload)
                assert recv_exact(sock, len(payload)) == payload
        logs = server_service.logs()
        assert "token authentication succeeded" in logs
        assert "relay-plain-token" not in logs
        assert "pbkdf2_sha256" not in logs


def test_config_rejects_invalid_users_and_hashes(cli, tmp_path: Path) -> None:
    cases = [
        (
            '[proxy]\nusername = "a"\npassword = "b"\n[proxy.users]\nbob = "c"\n',
            "不能同时配置 users 与 username/password",
        ),
        ("[proxy.users]\nalice = 123\n", "必须是字符串"),
        ('[proxy.users]\nalice = "pbkdf2_sha256$bad"\n', "哈希格式无效"),
        ("[proxy.users]\n", "必须是非空表"),
    ]
    for index, (text, expected) in enumerate(cases):
        path = tmp_path / f"bad-users-{index}.toml"
        path.write_text(text, encoding="utf-8")
        result = cli("--config", str(path), "proxy")
        assert result.returncode == 2, result.stderr
        assert expected in result.stderr
