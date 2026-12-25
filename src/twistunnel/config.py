from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import click

from .credentials import validate_stored_secret
from .log import LEVELS

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

_SUPPORTED_SECTIONS = ("log", "forward", "proxy", "relay-server", "relay-client")

_SECTION_SCHEMA: dict[str, dict[str, tuple[str, str]]] = {
    "forward": {
        "local_forwards": ("specs", "list[str]"),
        "connect_timeout": ("connect_timeout", "number"),
    },
    "proxy": {
        "host": ("host", "str"),
        "port": ("port", "int"),
        "protocol": ("protocol", "str"),
        "username": ("username", "str"),
        "password": ("password", "str"),
        "no_auth": ("no_auth", "bool"),
        "connect_timeout": ("connect_timeout", "number"),
    },
    "relay-server": {
        "host": ("host", "str"),
        "port": ("port", "int"),
        "token": ("token", "str"),
        "handshake_timeout": ("handshake_timeout", "number"),
        "tls_cert": ("tls_cert", "path"),
        "tls_key": ("tls_key", "path"),
        "tls_client_ca": ("tls_client_ca", "path"),
    },
    "relay-client": {
        "server_host": ("server_host", "str"),
        "server_port": ("server_port", "int"),
        "token": ("token", "str"),
        "remote_forwards": ("specs", "list[str]"),
        "connect_timeout": ("connect_timeout", "number"),
        "reconnect": ("reconnect", "bool"),
        "reconnect_interval": ("reconnect_interval", "number"),
        "tls": ("tls_enabled", "bool"),
        "tls_ca": ("tls_ca", "path"),
        "tls_server_name": ("tls_server_name", "str"),
        "tls_client_cert": ("tls_client_cert", "path"),
        "tls_client_key": ("tls_client_key", "path"),
    },
}


@dataclass(frozen=True)
class LoadedConfig:
    default_map: dict[str, dict[str, Any]] = field(default_factory=dict)
    log: dict[str, Any] = field(default_factory=dict)
    proxy_users: dict[str, str] | None = None


def _resolve_config_path(value: str, base_dir: Path) -> Path:
    try:
        path = Path(value).expanduser()
    except RuntimeError as exc:
        raise click.UsageError(f"无法展开配置路径 {value!r}: {exc}") from exc
    return path if path.is_absolute() else base_dir / path


def _check_type(section: str, key: str, value: object, kind: str) -> Any:
    def fail(expected: str) -> click.UsageError:
        return click.UsageError(f"配置项 [{section}].{key} 必须是{expected}")

    if kind == "str":
        if not isinstance(value, str):
            raise fail("字符串")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise fail("布尔值 (true/false)")
        return value
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise fail("整数")
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise fail("数字")
        return value
    if kind == "list[str]":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise fail("字符串数组")
        return tuple(value)
    if kind == "path":
        if not isinstance(value, str) or not value:
            raise fail("非空字符串（PEM 文件路径）")
        return value
    raise AssertionError(f"unknown config kind: {kind}")


def _load_log_section(base_dir: Path, values: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for raw_key, value in values.items():
        key = raw_key.replace("-", "_")
        if key == "level":
            if not isinstance(value, str):
                raise click.UsageError("配置项 [log].level 必须是字符串")
            normalized = value.upper()
            if normalized not in LEVELS:
                raise click.UsageError(f"配置项 [log].level 必须是 {'/'.join(LEVELS)} 之一")
            result["level"] = normalized
        elif key == "file":
            if not isinstance(value, str) or not value:
                raise click.UsageError("配置项 [log].file 必须是非空字符串")
            result["file"] = _resolve_config_path(value, base_dir)
        elif key == "no_color":
            if not isinstance(value, bool):
                raise click.UsageError("配置项 [log].no_color 必须是布尔值 (true/false)")
            result["no_color"] = value
        else:
            raise click.UsageError(f"配置段 [log] 包含不支持的配置项 {raw_key!r}")
    return result


def load_config(path: Path) -> LoadedConfig:
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise click.UsageError(f"配置文件 {path} 必须是 UTF-8 编码") from exc
    except OSError as exc:
        raise click.UsageError(f"无法读取配置文件 {path}: {exc.strerror or exc}") from exc
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise click.UsageError(f"配置文件 {path} 格式错误: {exc}") from exc

    default_map: dict[str, dict[str, Any]] = {}
    log_config: dict[str, Any] = {}
    proxy_users: dict[str, str] | None = None
    base_dir = path.parent
    for section, section_values in data.items():
        if section not in _SUPPORTED_SECTIONS:
            raise click.UsageError(
                f"配置文件包含不支持的配置段 [{section}]，支持: {', '.join(_SUPPORTED_SECTIONS)}"
            )
        if not isinstance(section_values, dict):
            raise click.UsageError(f"配置段 [{section}] 必须是表（table）")
        if section == "log":
            log_config = _load_log_section(base_dir, section_values)
            continue
        if section == "proxy":
            section_values, proxy_users = _split_proxy_section(section_values)
        schema = _SECTION_SCHEMA[section]
        mapped: dict[str, Any] = {}
        for raw_key, value in section_values.items():
            key = raw_key.replace("-", "_")
            if key not in schema:
                raise click.UsageError(f"配置段 [{section}] 包含不支持的配置项 {raw_key!r}")
            param_name, kind = schema[key]
            mapped_value = _check_type(section, key, value, kind)
            if kind == "path":
                mapped_value = _resolve_config_path(mapped_value, base_dir)
            if param_name in ("password", "token"):
                try:
                    validate_stored_secret(mapped_value)
                except ValueError as exc:
                    raise click.UsageError(f"配置项 [{section}].{key} 无效: {exc}") from exc
            mapped[param_name] = mapped_value
        default_map[section] = mapped
    return LoadedConfig(default_map=default_map, log=log_config, proxy_users=proxy_users)


def _split_proxy_section(
    values: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str] | None]:
    normalized: dict[str, Any] = {}
    for raw_key, value in values.items():
        key = raw_key.replace("-", "_")
        if key in normalized:
            raise click.UsageError(f"配置段 [proxy] 配置项重复: {raw_key!r}")
        normalized[key] = value
    raw_users = normalized.pop("users", None)
    if raw_users is None:
        return normalized, None
    if "username" in normalized or "password" in normalized:
        raise click.UsageError("配置段 [proxy] 不能同时配置 users 与 username/password")
    if not isinstance(raw_users, dict) or not raw_users:
        raise click.UsageError("配置项 [proxy].users 必须是非空表（用户名 = 密码或哈希）")
    users: dict[str, str] = {}
    for username, stored in raw_users.items():
        if not isinstance(username, str) or not username:
            raise click.UsageError("配置项 [proxy].users 的用户名必须是非空字符串")
        if not isinstance(stored, str):
            raise click.UsageError(f"配置项 [proxy].users.{username} 必须是字符串")
        try:
            validate_stored_secret(stored)
        except ValueError as exc:
            raise click.UsageError(f"配置项 [proxy].users.{username} 无效: {exc}") from exc
        users[username] = stored
    return normalized, users
