from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any, Final

PROTOCOL_VERSION: Final = 1
MAX_DATA_FRAME: Final = 1024 * 1024
MAX_CHUNK: Final = 32 * 1024
MAX_FORWARDS: Final = 64

MSG_REGISTER: Final = 1
MSG_REGISTER_OK: Final = 2
MSG_REGISTER_ERR: Final = 3
MSG_NEW_STREAM: Final = 4
MSG_DATA: Final = 5
MSG_CLOSE: Final = 6
MSG_PING: Final = 7
MSG_PONG: Final = 8

_HEADER = struct.Struct("!BII")


class FrameError(ValueError):
    pass


@dataclass(frozen=True)
class Frame:
    msg_type: int
    stream_id: int = 0
    payload: bytes = b""


def encode_frame(msg_type: int, payload: bytes = b"", *, stream_id: int = 0) -> bytes:
    return _HEADER.pack(msg_type, stream_id, len(payload)) + payload


def encode_json_frame(msg_type: int, obj: dict[str, Any]) -> bytes:
    payload = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return encode_frame(msg_type, payload)


def decode_json(frame: Frame) -> dict[str, Any]:
    try:
        obj = json.loads(frame.payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameError(f"invalid JSON control frame: {exc}") from exc
    if not isinstance(obj, dict):
        raise FrameError("JSON control frame must be an object")
    return obj


def encode_new_stream(stream_id: int, forward_id: int) -> bytes:
    return encode_frame(
        MSG_NEW_STREAM,
        struct.pack("!I", forward_id),
        stream_id=stream_id,
    )


def decode_new_stream(frame: Frame) -> int:
    if len(frame.payload) != 4:
        raise FrameError("NEW_STREAM payload must be 4 bytes")
    return struct.unpack("!I", frame.payload)[0]


class FrameParser:
    def __init__(self, max_frame_size: int = MAX_DATA_FRAME) -> None:
        self._max_frame_size = max_frame_size
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer.extend(data)
        frames: list[Frame] = []
        while len(self._buffer) >= _HEADER.size:
            msg_type, stream_id, length = _HEADER.unpack_from(self._buffer)
            if length > self._max_frame_size:
                raise FrameError(f"frame length {length} exceeds maximum {self._max_frame_size}")
            total = _HEADER.size + length
            if len(self._buffer) < total:
                break
            payload = bytes(self._buffer[_HEADER.size : total])
            del self._buffer[:total]
            frames.append(Frame(msg_type=msg_type, stream_id=stream_id, payload=payload))
        return frames
