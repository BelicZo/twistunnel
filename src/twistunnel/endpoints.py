from __future__ import annotations

from dataclasses import dataclass


class SpecError(ValueError):
    pass


@dataclass(frozen=True)
class ForwardSpec:
    listen_host: str
    listen_port: int
    target_host: str
    target_port: int


def _split_tokens(spec: str) -> list[str]:
    parts: list[str] = []
    buffer: list[str] = []
    in_bracket = False
    for char in spec:
        if char == "[":
            if in_bracket:
                raise SpecError(f"invalid nested bracket in {spec!r}")
            in_bracket = True
            buffer.append(char)
        elif char == "]":
            if not in_bracket:
                raise SpecError(f"unmatched ']' in {spec!r}")
            in_bracket = False
            buffer.append(char)
        elif char == ":" and not in_bracket:
            parts.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
    if in_bracket:
        raise SpecError(f"unclosed '[' in {spec!r}")
    parts.append("".join(buffer))
    return parts


def _strip_brackets(host: str) -> str:
    if host.startswith("[") and host.endswith("]"):
        return host[1:-1]
    return host


def _parse_port(text: str, label: str, *, allow_zero: bool) -> int:
    text = text.strip()
    if not text:
        raise SpecError(f"missing {label}")
    try:
        port = int(text, 10)
    except ValueError as exc:
        raise SpecError(f"invalid {label}: {text!r}") from exc
    minimum = 0 if allow_zero else 1
    if not minimum <= port <= 65535:
        raise SpecError(f"{label} out of range (0-65535): {port}")
    return port


def parse_forward_spec(spec: str, *, default_bind_host: str = "127.0.0.1") -> ForwardSpec:
    text = spec.strip()
    if not text:
        raise SpecError("forward spec must not be empty")
    parts = _split_tokens(text)
    if len(parts) == 3:
        bind_host = default_bind_host
        bind_port_text, target_host_text, target_port_text = parts
    elif len(parts) == 4:
        bind_host, bind_port_text, target_host_text, target_port_text = parts
        bind_host = _strip_brackets(bind_host.strip()) or default_bind_host
    else:
        raise SpecError(
            f"invalid forward spec {spec!r}: expected [bind_address:]port:host:hostport"
        )
    target_host = _strip_brackets(target_host_text.strip())
    if not target_host:
        raise SpecError(f"missing target host in forward spec {spec!r}")
    bind_port = _parse_port(bind_port_text, "bind port", allow_zero=True)
    target_port = _parse_port(target_port_text, "target port", allow_zero=False)
    return ForwardSpec(
        listen_host=bind_host,
        listen_port=bind_port,
        target_host=target_host,
        target_port=target_port,
    )


def parse_host_port(text: str, *, default_port: int | None = None) -> tuple[str, int]:
    value = text.strip()
    if not value:
        raise SpecError("empty host:port")
    parts = _split_tokens(value)
    if len(parts) == 1:
        host_text = parts[0]
        if default_port is None:
            raise SpecError(f"missing port in {text!r}")
        port = default_port
    elif len(parts) == 2:
        host_text, port_text = parts
        port = _parse_port(port_text, "port", allow_zero=False)
    else:
        raise SpecError(f"invalid host:port {text!r}")
    host = _strip_brackets(host_text.strip())
    if not host:
        raise SpecError(f"missing host in {text!r}")
    return host, port
