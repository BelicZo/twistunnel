from __future__ import annotations

from pathlib import Path

from OpenSSL import crypto
from twisted.internet import ssl


class RelayTLSError(Exception):
    """Raised when relay TLS material cannot be loaded or configured."""


def _read_pem(path: Path, what: str) -> bytes:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RelayTLSError(f"无法读取{what}文件 {path}: {exc.strerror or exc}") from exc
    if not data:
        raise RelayTLSError(f"{what}文件 {path} 为空")
    return data


def _load_certificate(path: Path, what: str) -> ssl.Certificate:
    try:
        return ssl.Certificate.loadPEM(_read_pem(path, what))
    except RelayTLSError:
        raise
    except Exception as exc:
        raise RelayTLSError(f"{what}文件 {path} 不是有效的 PEM 证书: {exc}") from exc


def _load_key_pair(path: Path, what: str) -> ssl.KeyPair:
    try:
        return ssl.KeyPair.load(_read_pem(path, what), crypto.FILETYPE_PEM)
    except RelayTLSError:
        raise
    except Exception as exc:
        raise RelayTLSError(f"{what}文件 {path} 不是有效的 PEM 私钥: {exc}") from exc


def load_server_tls_context(
    cert_path: Path,
    key_path: Path,
    client_ca_path: Path | None,
) -> ssl.CertificateOptions:
    """Build server-side TLS options for the relay control port.

    When client_ca_path is given the server requires a client certificate
    signed by that CA (mutual TLS authentication).
    """
    certificate = _load_certificate(cert_path, "TLS 证书")
    key_pair = _load_key_pair(key_path, "TLS 私钥")
    ca_certs: list | None = None
    if client_ca_path is not None:
        ca_certs = [_load_certificate(client_ca_path, "客户端 CA 证书").original]
    return ssl.CertificateOptions(
        privateKey=key_pair.original,
        certificate=certificate.original,
        verify=ca_certs is not None,
        requireCertificate=True,
        caCerts=ca_certs,
    )


def load_client_tls_context(
    server_name: str,
    ca_path: Path | None,
    client_cert_path: Path | None,
    client_key_path: Path | None,
) -> object:
    """Build the client-side TLS connection creator for the relay server."""
    trust_root = _load_certificate(ca_path, "受信任 CA 证书") if ca_path is not None else None
    client_certificate = None
    if client_cert_path is not None and client_key_path is not None:
        certificate = _load_certificate(client_cert_path, "客户端证书")
        key_pair = _load_key_pair(client_key_path, "客户端私钥")
        client_certificate = ssl.PrivateCertificate.fromCertificateAndKeyPair(certificate, key_pair)
    return ssl.optionsForClientTLS(
        hostname=server_name,
        trustRoot=trust_root,
        clientCertificate=client_certificate,
    )
