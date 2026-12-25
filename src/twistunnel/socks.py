from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

from twisted.internet.error import (
    ConnectionRefusedError,
    DNSLookupError,
    NoRouteError,
    TCPTimedOutError,
)
from twisted.python.failure import Failure

SOCKS_VERSION = 5
AUTH_VERSION = 1
METHOD_NO_AUTH = 0x00
METHOD_USERPASS = 0x02
METHOD_NO_ACCEPTABLE = 0xFF

CMD_CONNECT = 0x01
ATYP_IPV4 = 0x01
ATYP_DOMAIN = 0x03
ATYP_IPV6 = 0x04

REP_SUCCEEDED = 0x00
REP_GENERAL_FAILURE = 0x01
REP_NOT_ALLOWED = 0x02
REP_NETWORK_UNREACHABLE = 0x03
REP_HOST_UNREACHABLE = 0x04
REP_CONNECTION_REFUSED = 0x05
REP_TTL_EXPIRED = 0x06
REP_COMMAND_NOT_SUPPORTED = 0x07
REP_ADDRESS_TYPE_NOT_SUPPORTED = 0x08

MAX_GREETING_SIZE = 2 + 255
MAX_AUTH_SIZE = 3 + 255 + 255


class SocksProtocolError(Exception):
    def __init__(self, message: str, reply_code: int = REP_GENERAL_FAILURE) -> None:
        super().__init__(message)
        self.reply_code = reply_code


@dataclass(frozen=True)
class Greeting:
    methods: tuple[int, ...]
    consumed: int


@dataclass(frozen=True)
class AuthRequest:
    username: bytes
    password: bytes
    consumed: int


@dataclass(frozen=True)
class ConnectRequest:
    cmd: int
    host: str
    port: int
    consumed: int


def parse_greeting(data: bytes) -> Greeting | None:
    if len(data) < 2:
        return None
    if data[0] != SOCKS_VERSION:
        raise SocksProtocolError(f"unsupported SOCKS version {data[0]}")
    count = data[1]
    if count == 0:
        raise SocksProtocolError("no authentication methods offered")
    if len(data) < 2 + count:
        return None
    return Greeting(methods=tuple(data[2 : 2 + count]), consumed=2 + count)


def parse_auth_request(data: bytes) -> AuthRequest | None:
    if len(data) < 2:
        return None
    if data[0] != AUTH_VERSION:
        raise SocksProtocolError(f"unsupported auth sub-negotiation version {data[0]}")
    user_len = data[1]
    if len(data) < 2 + user_len + 1:
        return None
    pass_len = data[2 + user_len]
    total = 3 + user_len + pass_len
    if len(data) < total:
        return None
    username = bytes(data[2 : 2 + user_len])
    password = bytes(data[3 + user_len : total])
    return AuthRequest(username=username, password=password, consumed=total)


def parse_connect_request(data: bytes) -> ConnectRequest | None:
    if len(data) < 4:
        return None
    if data[0] != SOCKS_VERSION:
        raise SocksProtocolError(f"unsupported SOCKS version {data[0]}")
    cmd = data[1]
    atyp = data[3]
    if atyp == ATYP_IPV4:
        if len(data) < 10:
            return None
        host = str(ipaddress.IPv4Address(bytes(data[4:8])))
        port = struct.unpack_from("!H", data, 8)[0]
        consumed = 10
    elif atyp == ATYP_IPV6:
        if len(data) < 22:
            return None
        host = str(ipaddress.IPv6Address(bytes(data[4:20])))
        port = struct.unpack_from("!H", data, 20)[0]
        consumed = 22
    elif atyp == ATYP_DOMAIN:
        if len(data) < 5:
            return None
        host_len = data[4]
        if host_len == 0:
            raise SocksProtocolError("empty domain name in request")
        if len(data) < 5 + host_len + 2:
            return None
        try:
            host = bytes(data[5 : 5 + host_len]).decode("ascii")
        except UnicodeDecodeError as exc:
            raise SocksProtocolError("domain name is not ASCII") from exc
        port = struct.unpack_from("!H", data, 5 + host_len)[0]
        consumed = 5 + host_len + 2
    else:
        raise SocksProtocolError(
            f"unsupported address type {atyp}",
            reply_code=REP_ADDRESS_TYPE_NOT_SUPPORTED,
        )
    if port == 0:
        raise SocksProtocolError("target port must not be zero")
    return ConnectRequest(cmd=cmd, host=host, port=port, consumed=consumed)


def build_method_reply(method: int) -> bytes:
    return bytes((SOCKS_VERSION, method))


def build_auth_reply(ok: bool) -> bytes:
    return bytes((AUTH_VERSION, 0x00 if ok else 0x01))


def build_reply(code: int) -> bytes:
    return bytes((SOCKS_VERSION, code, 0x00, ATYP_IPV4, 0, 0, 0, 0, 0, 0))


def failure_code(failure: Failure) -> int:
    if failure.check(ConnectionRefusedError):
        return REP_CONNECTION_REFUSED
    if failure.check(DNSLookupError):
        return REP_HOST_UNREACHABLE
    if failure.check(NoRouteError):
        return REP_NETWORK_UNREACHABLE
    if failure.check(TCPTimedOutError):
        return REP_TTL_EXPIRED
    return REP_GENERAL_FAILURE
