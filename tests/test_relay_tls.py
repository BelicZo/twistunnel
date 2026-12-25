from __future__ import annotations

import datetime
import ipaddress
import shutil
import socket
from dataclasses import dataclass
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from helpers import free_port, recv_exact

_NOT_BEFORE = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
_NOT_AFTER = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=365)


def _generate_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _common_name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _self_signed_ca(key: rsa.RSAPrivateKey, cn: str = "Test Relay CA") -> x509.Certificate:
    name = _common_name(cn)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )


def _make_cert(
    key: rsa.RSAPrivateKey,
    issuer_cert: x509.Certificate,
    issuer_key: rsa.RSAPrivateKey,
    *,
    cn: str,
    dns_names: list[str] | None = None,
    ip_addresses: list[str] | None = None,
) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(_common_name(cn))
        .issuer_name(issuer_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    san: list[x509.GeneralName] = []
    san.extend(x509.DNSName(name) for name in dns_names or [])
    san.extend(x509.IPAddress(ipaddress.ip_address(addr)) for addr in ip_addresses or [])
    if san:
        builder = builder.add_extension(x509.SubjectAlternativeName(san), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


def _write_cert(path: Path, cert: x509.Certificate) -> Path:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


def _write_key(path: Path, key: rsa.RSAPrivateKey) -> Path:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return path


@dataclass(frozen=True)
class TLSMaterial:
    ca_cert: Path
    server_cert: Path
    server_key: Path
    client_cert: Path
    client_key: Path
    rogue_client_cert: Path
    rogue_client_key: Path


@pytest.fixture(scope="module")
def tls_material(tmp_path_factory: pytest.TempPathFactory) -> TLSMaterial:
    directory = tmp_path_factory.mktemp("relay-tls")

    ca_key = _generate_key()
    ca_cert = _self_signed_ca(ca_key)
    server_key = _generate_key()
    server_cert = _make_cert(
        server_key,
        ca_cert,
        ca_key,
        cn="localhost",
        dns_names=["localhost"],
        ip_addresses=["127.0.0.1"],
    )
    client_key = _generate_key()
    client_cert = _make_cert(client_key, ca_cert, ca_key, cn="relay-client")
    rogue_ca_key = _generate_key()
    rogue_ca = _self_signed_ca(rogue_ca_key, cn="Rogue CA")
    rogue_client_key = _generate_key()
    rogue_client_cert = _make_cert(rogue_client_key, rogue_ca, rogue_ca_key, cn="rogue-client")
    return TLSMaterial(
        ca_cert=_write_cert(directory / "ca.pem", ca_cert),
        server_cert=_write_cert(directory / "server-cert.pem", server_cert),
        server_key=_write_key(directory / "server-key.pem", server_key),
        client_cert=_write_cert(directory / "client-cert.pem", client_cert),
        client_key=_write_key(directory / "client-key.pem", client_key),
        rogue_client_cert=_write_cert(directory / "rogue-cert.pem", rogue_client_cert),
        rogue_client_key=_write_key(directory / "rogue-key.pem", rogue_client_key),
    )


def _echo_through(port: int, payload: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(payload)
        assert recv_exact(sock, len(payload)) == payload


def test_relay_tls_with_token(spawn_service, echo_server, tls_material) -> None:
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
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        ready_ports=[("127.0.0.1", control_port)],
    ) as server:
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--token",
            "secret-token",
            "--tls",
            "--tls-ca",
            str(tls_material.ca_cert),
            "--tls-server-name",
            "localhost",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
            ready_ports=[("127.0.0.1", remote_port)],
        ):
            _echo_through(remote_port, b"relay-tls-token-" * 100)
    assert "registered remote forwards" in server.logs()


def test_relay_mtls_client_certificate(spawn_service, echo_server, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        "--tls-client-ca",
        str(tls_material.ca_cert),
        ready_ports=[("127.0.0.1", control_port)],
    ) as server:
        with spawn_service(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--tls",
            "--tls-ca",
            str(tls_material.ca_cert),
            "--tls-server-name",
            "localhost",
            "--tls-client-cert",
            str(tls_material.client_cert),
            "--tls-client-key",
            str(tls_material.client_key),
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}",
            ready_ports=[("127.0.0.1", remote_port)],
        ):
            _echo_through(remote_port, b"relay-mtls-" * 100)
    assert "TLS client certificate authentication succeeded" in server.logs()


def _assert_relay_connect_failed(result) -> None:
    assert result.returncode == 1
    assert (
        "failed to connect to relay server" in result.stderr
        or "connection to relay server" in result.stderr
    )


def test_relay_mtls_rejects_client_without_certificate(cli, spawn_service, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        "--tls-client-ca",
        str(tls_material.ca_cert),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--tls",
            "--tls-ca",
            str(tls_material.ca_cert),
            "--tls-server-name",
            "localhost",
            "--no-reconnect",
            "--connect-timeout",
            "3",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
    _assert_relay_connect_failed(result)


def test_relay_mtls_rejects_untrusted_client_certificate(cli, spawn_service, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        "--tls-client-ca",
        str(tls_material.ca_cert),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--tls",
            "--tls-ca",
            str(tls_material.ca_cert),
            "--tls-server-name",
            "localhost",
            "--tls-client-cert",
            str(tls_material.rogue_client_cert),
            "--tls-client-key",
            str(tls_material.rogue_client_key),
            "--no-reconnect",
            "--connect-timeout",
            "3",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
    _assert_relay_connect_failed(result)


def test_relay_tls_rejects_untrusted_server(cli, spawn_service, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--tls",
            "--no-reconnect",
            "--connect-timeout",
            "3",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
    _assert_relay_connect_failed(result)


def test_relay_tls_rejects_wrong_server_name(cli, spawn_service, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--tls",
            "--tls-ca",
            str(tls_material.ca_cert),
            "--tls-server-name",
            "other.example.com",
            "--no-reconnect",
            "--connect-timeout",
            "3",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
    _assert_relay_connect_failed(result)


def test_relay_plain_client_fails_against_tls_server(cli, spawn_service, tls_material) -> None:
    control_port = free_port()
    remote_port = free_port()
    with spawn_service(
        "relay-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(control_port),
        "--tls-cert",
        str(tls_material.server_cert),
        "--tls-key",
        str(tls_material.server_key),
        ready_ports=[("127.0.0.1", control_port)],
    ):
        result = cli(
            "relay-client",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(control_port),
            "--no-reconnect",
            "--connect-timeout",
            "3",
            "-R",
            f"127.0.0.1:{remote_port}:127.0.0.1:1",
            timeout=20,
        )
    assert result.returncode == 1
    assert "connection to relay server" in result.stderr


def test_relay_tls_cli_option_guard(cli, tls_material) -> None:
    remote_port = free_port()
    result = cli(
        "relay-client",
        "--tls-ca",
        str(tls_material.ca_cert),
        "-R",
        f"127.0.0.1:{remote_port}:127.0.0.1:1",
        timeout=10,
    )
    assert result.returncode == 2
    assert "需要同时指定 --tls" in result.stderr

    result = cli(
        "relay-client",
        "--tls",
        "--tls-client-cert",
        str(tls_material.client_cert),
        "-R",
        f"127.0.0.1:{remote_port}:127.0.0.1:1",
        timeout=10,
    )
    assert result.returncode == 2
    assert "--tls-client-cert 与 --tls-client-key 必须同时指定" in result.stderr


def test_relay_server_tls_option_pairing(cli, tls_material) -> None:
    result = cli(
        "relay-server",
        "--tls-cert",
        str(tls_material.server_cert),
        timeout=10,
    )
    assert result.returncode == 2
    assert "--tls-cert 与 --tls-key 必须同时指定" in result.stderr


def test_relay_server_invalid_pem_error(cli, tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.pem"
    bogus.write_text("not a pem file\n", encoding="utf-8")
    result = cli(
        "relay-server",
        "--tls-cert",
        str(bogus),
        "--tls-key",
        str(bogus),
        timeout=10,
    )
    assert result.returncode == 2
    assert "不是有效的 PEM 证书" in result.stderr


def test_relay_tls_from_config_file(
    spawn_service, echo_server, tls_material, tmp_path: Path
) -> None:
    control_port = free_port()
    remote_port = free_port()
    config = tmp_path / "relay-tls.toml"
    config.write_text(
        f"""
[relay-server]
host = "127.0.0.1"
port = {control_port}
token = "config-tls-token"
tls_cert = "{tls_material.server_cert.as_posix()}"
tls_key = "{tls_material.server_key.as_posix()}"

[relay-client]
server-host = "127.0.0.1"
server-port = {control_port}
token = "config-tls-token"
tls = true
tls_ca = "{tls_material.ca_cert.as_posix()}"
tls-server-name = "localhost"
remote_forwards = ["127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}"]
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
            _echo_through(remote_port, b"relay-tls-config-" * 10)


def test_relay_tls_config_expands_tilde_paths(
    spawn_service, echo_server, tls_material, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    certs = home / "certs"
    certs.mkdir(parents=True)
    shutil.copyfile(tls_material.server_cert, certs / "server-cert.pem")
    shutil.copyfile(tls_material.server_key, certs / "server-key.pem")
    shutil.copyfile(tls_material.ca_cert, certs / "ca.pem")
    control_port = free_port()
    remote_port = free_port()
    config = tmp_path / "relay-tls-tilde.toml"
    config.write_text(
        f"""
[relay-server]
host = "127.0.0.1"
port = {control_port}
token = "config-tls-token"
tls_cert = "~/certs/server-cert.pem"
tls_key = "~/certs/server-key.pem"

[relay-client]
server_host = "127.0.0.1"
server_port = {control_port}
token = "config-tls-token"
tls = true
tls_ca = "~/certs/ca.pem"
tls_server_name = "localhost"
remote_forwards = ["127.0.0.1:{remote_port}:127.0.0.1:{echo_server.port}"]
reconnect_interval = 0.5
""",
        encoding="utf-8",
    )
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    with spawn_service(
        "--config",
        str(config),
        "relay-server",
        ready_ports=[("127.0.0.1", control_port)],
        env=env,
    ):
        with spawn_service(
            "--config",
            str(config),
            "relay-client",
            ready_ports=[("127.0.0.1", remote_port)],
            env=env,
        ):
            _echo_through(remote_port, b"relay-tls-tilde-" * 10)
