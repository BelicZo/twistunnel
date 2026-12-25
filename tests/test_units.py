from __future__ import annotations

import base64
import logging
import socket
import struct

import pytest
from twisted.internet.error import (
    ConnectionRefusedError,
    DNSLookupError,
    NoRouteError,
    TCPTimedOutError,
)
from twisted.python.failure import Failure

from twistunnel.credentials import CredentialStore
from twistunnel.endpoints import SpecError, parse_forward_spec, parse_host_port
from twistunnel.http_proxy import (
    HttpProxyError,
    HttpTarget,
    basic_credentials,
    build_connect_established,
    build_origin_request,
    build_response,
    parse_request_head,
    parse_response_head,
    request_has_body,
    request_wants_persistent_connection,
    resolve_target,
)
from twistunnel.log import resolve_level, safe_log_text
from twistunnel.relay.protocol import (
    MSG_DATA,
    MSG_NEW_STREAM,
    Frame,
    FrameError,
    FrameParser,
    decode_json,
    decode_new_stream,
    encode_frame,
    encode_json_frame,
    encode_new_stream,
)
from twistunnel.socks import (
    CMD_CONNECT,
    METHOD_NO_AUTH,
    REP_ADDRESS_TYPE_NOT_SUPPORTED,
    REP_CONNECTION_REFUSED,
    REP_HOST_UNREACHABLE,
    REP_NETWORK_UNREACHABLE,
    REP_TTL_EXPIRED,
    SocksProtocolError,
    build_auth_reply,
    build_method_reply,
    build_reply,
    failure_code,
    parse_auth_request,
    parse_connect_request,
    parse_greeting,
)


def test_parse_forward_spec_defaults() -> None:
    spec = parse_forward_spec("8080:example.com:80")
    assert (spec.listen_host, spec.listen_port) == ("127.0.0.1", 8080)
    assert (spec.target_host, spec.target_port) == ("example.com", 80)


def test_parse_forward_spec_explicit_bind() -> None:
    spec = parse_forward_spec("0.0.0.0:9000:127.0.0.1:22")
    assert spec.listen_host == "0.0.0.0"
    assert spec.listen_port == 9000
    assert spec.target_host == "127.0.0.1"
    assert spec.target_port == 22


def test_parse_forward_spec_ipv6() -> None:
    spec = parse_forward_spec("[::1]:8080:[::1]:9000")
    assert spec.listen_host == "::1"
    assert spec.listen_port == 8080
    assert spec.target_host == "::1"
    assert spec.target_port == 9000


@pytest.mark.parametrize(
    "spec",
    ["", "8080:host", "bad:host:80", "70000:host:80", "8080:host:0", ":host:80", "8080::80"],
)
def test_parse_forward_spec_invalid(spec: str) -> None:
    with pytest.raises(SpecError):
        parse_forward_spec(spec)


def test_parse_host_port() -> None:
    assert parse_host_port("example.com:443") == ("example.com", 443)
    assert parse_host_port("[::1]:443") == ("::1", 443)
    assert parse_host_port("example.com", default_port=80) == ("example.com", 80)
    with pytest.raises(SpecError):
        parse_host_port("example.com")
    with pytest.raises(SpecError):
        parse_host_port("example.com:abc")


def test_credentials_verify() -> None:
    creds = CredentialStore.single("alice", "s3cret")
    assert creds.verify(b"alice", b"s3cret")
    assert not creds.verify(b"alice", b"wrong")
    assert not creds.verify(b"bob", b"s3cret")


def test_socks_greeting_parsing() -> None:
    assert parse_greeting(b"\x05") is None
    assert parse_greeting(b"\x05\x02") is None
    greeting = parse_greeting(b"\x05\x02\x00\x02extra")
    assert greeting is not None
    assert greeting.methods == (0, 2)
    assert greeting.consumed == 4
    with pytest.raises(SocksProtocolError):
        parse_greeting(b"\x04\x01\x00")


def test_socks_auth_parsing() -> None:
    assert parse_auth_request(b"\x01\x04al") is None
    request = parse_auth_request(b"\x01\x05alice\x06secret")
    assert request is not None
    assert request.username == b"alice"
    assert request.password == b"secret"
    assert request.consumed == 3 + 5 + 6
    with pytest.raises(SocksProtocolError):
        parse_auth_request(b"\x02\x01a\x01b")


def test_socks_connect_ipv4_parsing() -> None:
    raw = b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", 8080) + b"early"
    request = parse_connect_request(raw)
    assert request is not None
    assert request.cmd == CMD_CONNECT
    assert request.host == "127.0.0.1"
    assert request.port == 8080
    assert request.consumed == 10
    assert parse_connect_request(raw[:9]) is None


def test_socks_connect_domain_parsing() -> None:
    raw = b"\x05\x01\x00\x03\x09localhost\x00\x50"
    request = parse_connect_request(raw)
    assert request is not None
    assert request.host == "localhost"
    assert request.port == 80
    assert request.consumed == len(raw)


def test_socks_connect_ipv6_parsing() -> None:
    raw = b"\x05\x01\x00\x04" + socket.inet_pton(socket.AF_INET6, "::1") + struct.pack("!H", 22)
    request = parse_connect_request(raw)
    assert request is not None
    assert request.host == "::1"
    assert request.port == 22
    assert request.consumed == 22


def test_socks_connect_unsupported_atyp() -> None:
    with pytest.raises(SocksProtocolError) as info:
        parse_connect_request(b"\x05\x01\x00\x09abcd")
    assert info.value.reply_code == REP_ADDRESS_TYPE_NOT_SUPPORTED


def test_socks_reply_builders() -> None:
    assert build_method_reply(METHOD_NO_AUTH) == b"\x05\x00"
    assert build_auth_reply(True) == b"\x01\x00"
    assert build_auth_reply(False) == b"\x01\x01"
    reply = build_reply(0x05)
    assert reply[:2] == b"\x05\x05"
    assert len(reply) == 10


def test_socks_failure_code() -> None:
    assert failure_code(Failure(ConnectionRefusedError("no"))) == REP_CONNECTION_REFUSED
    assert failure_code(Failure(DNSLookupError("dns"))) == REP_HOST_UNREACHABLE
    assert failure_code(Failure(NoRouteError("route"))) == REP_NETWORK_UNREACHABLE
    assert failure_code(Failure(TCPTimedOutError("timeout"))) == REP_TTL_EXPIRED
    assert failure_code(Failure(ValueError("other"))) == 0x01


def test_http_parse_and_resolve_absolute() -> None:
    head = (
        b"GET http://example.com/a?b=1 HTTP/1.1\r\n"
        b"Host: example.com\r\n"
        b"Proxy-Authorization: Basic dXNlcjpwYXNz\r\n"
    )
    request = parse_request_head(head)
    assert request.method == "GET"
    assert request.version == "HTTP/1.1"
    assert basic_credentials(request) == (b"user", b"pass")
    assert resolve_target(request) == HttpTarget(False, "example.com", 80, "/a?b=1")


def test_http_resolve_connect() -> None:
    request = parse_request_head(b"CONNECT example.com:8443 HTTP/1.1\r\n\r\n")
    assert resolve_target(request) == HttpTarget(True, "example.com", 8443, "")
    request = parse_request_head(b"CONNECT example.com HTTP/1.1\r\n\r\n")
    assert resolve_target(request) == HttpTarget(True, "example.com", 443, "")


def test_http_resolve_origin_form() -> None:
    request = parse_request_head(b"POST /submit HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n")
    assert resolve_target(request) == HttpTarget(False, "127.0.0.1", 8080, "/submit")
    with pytest.raises(HttpProxyError):
        resolve_target(parse_request_head(b"GET / HTTP/1.1\r\n\r\n"))


def test_http_rejects_https_absolute_uri() -> None:
    request = parse_request_head(b"GET https://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
    with pytest.raises(HttpProxyError) as info:
        resolve_target(request)
    assert info.value.status == 400


def test_http_malformed_requests() -> None:
    with pytest.raises(HttpProxyError):
        parse_request_head(b"BADLINE\r\n\r\n")
    with pytest.raises(HttpProxyError):
        parse_request_head(b"GET / HTTP/1.1\r\nBrokenHeader\r\n\r\n")
    with pytest.raises(HttpProxyError):
        parse_request_head(b"GET / HTTP/1.1\r\n folded: yes\r\n\r\n")


def test_http_basic_credentials_variants() -> None:
    encoded = base64.b64encode(b"alice:s3cret").decode()
    request = parse_request_head(
        f"GET / HTTP/1.1\r\nHost: x\r\nProxy-Authorization: basic {encoded}\r\n\r\n".encode()
    )
    assert basic_credentials(request) == (b"alice", b"s3cret")
    request = parse_request_head(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    assert basic_credentials(request) is None
    request = parse_request_head(
        b"GET / HTTP/1.1\r\nHost: x\r\nProxy-Authorization: Bearer abc\r\n\r\n"
    )
    assert basic_credentials(request) is None
    request = parse_request_head(
        b"GET / HTTP/1.1\r\nHost: x\r\nProxy-Authorization: Basic !!!\r\n\r\n"
    )
    assert basic_credentials(request) is None


def test_http_build_origin_request() -> None:
    head = (
        b"POST http://example.com/submit HTTP/1.1\r\n"
        b"Host: example.com\r\n"
        b"Proxy-Authorization: Basic abc\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"Connection: keep-alive\r\n"
        b"X-Test: 1\r\n"
    )
    request = parse_request_head(head)
    target = resolve_target(request)
    built = build_origin_request(request, target.path)
    assert built.startswith(b"POST /submit HTTP/1.1\r\n")
    assert b"Proxy-Authorization" not in built
    assert b"Proxy-Connection" not in built
    assert b"X-Test: 1\r\n" in built
    assert built.endswith(b"Connection: close\r\n\r\n")


def test_http_responses() -> None:
    auth = HttpProxyError(407, "proxy authentication required").to_response()
    assert auth.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")
    assert b'Proxy-Authenticate: Basic realm="twistunnel"' in auth
    assert b"Connection: close" in auth
    assert build_response(502).startswith(b"HTTP/1.1 502 Bad Gateway\r\n")
    assert build_connect_established() == b"HTTP/1.1 200 Connection Established\r\n\r\n"


def test_http_request_persistence_helpers() -> None:
    version_11 = parse_request_head(
        b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
    )
    assert request_wants_persistent_connection(version_11)
    assert not request_has_body(version_11)

    version_10 = parse_request_head(
        b"GET http://example.com/ HTTP/1.0\r\nHost: example.com\r\n\r\n"
    )
    assert not request_wants_persistent_connection(version_10)

    connection_close = parse_request_head(
        b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"
    )
    assert not request_wants_persistent_connection(connection_close)

    proxy_connection_close = parse_request_head(
        b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n"
        b"Proxy-Connection: keep-alive, close\r\n\r\n"
    )
    assert not request_wants_persistent_connection(proxy_connection_close)

    upgrade = parse_request_head(
        b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n"
        b"Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n"
    )
    assert not request_wants_persistent_connection(upgrade)

    with_body = parse_request_head(
        b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: 5\r\n\r\n"
    )
    assert request_has_body(with_body)
    zero_body = parse_request_head(
        b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: 0\r\n\r\n"
    )
    assert not request_has_body(zero_body)
    chunked_body = parse_request_head(
        b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n"
    )
    assert request_has_body(chunked_body)


def test_http_parse_response_head_keepalive() -> None:
    plan = parse_response_head(
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\nSet-Cookie: a=1",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert plan.keep_alive
    assert plan.body_length == 5
    assert not plan.informational
    assert b"Connection: keep-alive\r\n" in plan.head
    assert b"Connection: close" not in plan.head
    assert b"Set-Cookie: a=1\r\n" in plan.head

    chunked = parse_response_head(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip, chunked\r\nConnection: close",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert chunked.keep_alive
    assert chunked.body_length is None
    assert b"Transfer-Encoding: gzip, chunked" in chunked.head

    close_delimited = parse_response_head(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/plain",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert not close_delimited.keep_alive
    assert close_delimited.head.endswith(b"Connection: close\r\n\r\n")

    head_response = parse_response_head(
        b"HTTP/1.1 200 OK\r\nContent-Length: 1234",
        allow_keep_alive=True,
        request_method="HEAD",
    )
    assert head_response.keep_alive
    assert head_response.body_length == 0

    no_content = parse_response_head(
        b"HTTP/1.1 204 No Content",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert no_content.keep_alive
    assert no_content.body_length == 0

    forced_close = parse_response_head(
        b"HTTP/1.1 200 OK\r\nContent-Length: 5",
        allow_keep_alive=False,
        request_method="GET",
    )
    assert not forced_close.keep_alive
    assert forced_close.head.endswith(b"Connection: close\r\n\r\n")

    informational = parse_response_head(
        b"HTTP/1.1 100 Continue",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert informational.informational
    assert informational.keep_alive

    upgrade = parse_response_head(
        b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket",
        allow_keep_alive=True,
        request_method="GET",
    )
    assert not upgrade.keep_alive

    with pytest.raises(HttpProxyError):
        parse_response_head(b"NOT-HTTP", allow_keep_alive=True, request_method="GET")
    with pytest.raises(HttpProxyError):
        parse_response_head(
            b"HTTP/1.1 200 OK\r\nBrokenHeader", allow_keep_alive=True, request_method="GET"
        )


def test_relay_frame_parser_handles_fragmentation() -> None:
    first = encode_frame(MSG_DATA, b"hello", stream_id=7)
    second = encode_json_frame(1, {"version": 1})
    parser = FrameParser()
    assert parser.feed(first[:4]) == []
    frames = parser.feed(first[4:] + second + encode_new_stream(9, 3))
    assert frames == [
        Frame(MSG_DATA, 7, b"hello"),
        Frame(1, 0, b'{"version":1}'),
        Frame(MSG_NEW_STREAM, 9, struct.pack("!I", 3)),
    ]
    assert decode_json(frames[1]) == {"version": 1}
    assert decode_new_stream(frames[2]) == 3


def test_relay_frame_parser_rejects_oversized_frame() -> None:
    parser = FrameParser(max_frame_size=16)
    with pytest.raises(FrameError):
        parser.feed(encode_frame(MSG_DATA, b"x" * 32))
    with pytest.raises(FrameError):
        decode_json(Frame(1, 0, b"not json"))


def test_resolve_level() -> None:
    assert resolve_level("INFO") == logging.INFO
    assert resolve_level("INFO", verbose=1) == logging.DEBUG
    assert resolve_level("INFO", verbose=10) == logging.DEBUG
    assert resolve_level("WARNING", quiet=1) == logging.ERROR
    assert resolve_level("CRITICAL", quiet=5) == logging.CRITICAL
    assert resolve_level("debug") == logging.DEBUG
    with pytest.raises(ValueError):
        resolve_level("NOPE")


def test_safe_log_text() -> None:
    assert safe_log_text("alice") == "alice"
    assert safe_log_text(b"bob") == "bob"
    assert safe_log_text(b"a\nb\x00c") == "a?b?c"
    assert safe_log_text(b"\xff") == "\ufffd"
    truncated = safe_log_text("x" * 100)
    assert len(truncated) == 67
    assert truncated.endswith("...")
