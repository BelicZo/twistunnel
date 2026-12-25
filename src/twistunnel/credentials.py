from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from collections import OrderedDict
from collections.abc import Mapping

PBKDF2_SCHEME = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 100_000
MIN_ITERATIONS = 1_000
MAX_ITERATIONS = 10_000_000
SALT_BYTES = 16
HASH_BYTES = 32

CACHE_TTL_SECONDS = 300.0
CACHE_MAX_ENTRIES = 128

_HASH_PREFIX = f"{PBKDF2_SCHEME}$"


def is_hashed_secret(value: str) -> bool:
    return value.startswith(_HASH_PREFIX)


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _parse_hash(stored: str) -> tuple[int, bytes, bytes] | None:
    parts = stored.split("$")
    if len(parts) != 4 or parts[0] != PBKDF2_SCHEME:
        return None
    try:
        iterations = int(parts[1], 10)
        salt = base64.b64decode(parts[2].encode("ascii"), validate=True)
        expected = base64.b64decode(parts[3].encode("ascii"), validate=True)
    except (ValueError, binascii.Error):
        return None
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        return None
    if len(salt) < 8 or len(expected) != HASH_BYTES:
        return None
    return iterations, salt, expected


def validate_stored_secret(stored: str) -> None:
    if not isinstance(stored, str) or not stored:
        raise ValueError("密码/令牌不能为空")
    if is_hashed_secret(stored) and _parse_hash(stored) is None:
        raise ValueError(
            f"哈希格式无效，应为 {PBKDF2_SCHEME}$迭代次数$盐$哈希（可用 hash-secret 命令生成）"
        )


def hash_secret(secret: str, *, iterations: int = DEFAULT_ITERATIONS) -> str:
    if not isinstance(secret, str) or not secret:
        raise ValueError("密码/令牌不能为空")
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        raise ValueError(f"迭代次数必须在 {MIN_ITERATIONS} 到 {MAX_ITERATIONS} 之间")
    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        salt,
        iterations,
        dklen=HASH_BYTES,
    )
    return f"{PBKDF2_SCHEME}${iterations}${_encode(salt)}${_encode(derived)}"


def verify_password(secret: str, stored: str) -> bool:
    if is_hashed_secret(stored):
        parsed = _parse_hash(stored)
        if parsed is None:
            return False
        iterations, salt, expected = parsed
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            secret.encode("utf-8"),
            salt,
            iterations,
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    return hmac.compare_digest(stored.encode("utf-8"), secret.encode("utf-8"))


class CredentialStore:
    def __init__(self, users: Mapping[str, str]) -> None:
        if not users:
            raise ValueError("至少需要配置一个用户")
        normalized: dict[str, str] = {}
        for username, stored in users.items():
            if not isinstance(username, str) or not username:
                raise ValueError("用户名必须是非空字符串")
            validate_stored_secret(stored)
            normalized[username] = stored
        self._users = normalized
        self._cache_key = secrets.token_bytes(32)
        self._verified: OrderedDict[bytes, float] = OrderedDict()

    @classmethod
    def single(cls, username: str, password: str) -> CredentialStore:
        return cls({username: password})

    def __len__(self) -> int:
        return len(self._users)

    def __bool__(self) -> bool:
        return True

    def verify(self, username: bytes, password: bytes) -> bool:
        try:
            username_text = username.decode("utf-8")
            password_text = password.decode("utf-8")
        except UnicodeDecodeError:
            return False
        cache_token = hmac.new(
            self._cache_key,
            len(username).to_bytes(4, "big") + username + password,
            hashlib.sha256,
        ).digest()
        now = time.monotonic()
        cached_at = self._verified.get(cache_token)
        if cached_at is not None:
            if now - cached_at <= CACHE_TTL_SECONDS:
                self._verified.move_to_end(cache_token)
                return True
            del self._verified[cache_token]
        stored = self._users.get(username_text)
        if stored is None:
            return False
        if not verify_password(password_text, stored):
            return False
        self._verified[cache_token] = now
        while len(self._verified) > CACHE_MAX_ENTRIES:
            self._verified.popitem(last=False)
        return True
