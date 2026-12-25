from __future__ import annotations

import logging
import sys
from pathlib import Path

import click
from click.core import ParameterSource
from twisted.internet import reactor
from twisted.internet.error import CannotListenError

from . import __version__
from .config import load_config
from .config_template import CONFIG_TEMPLATE
from .credentials import (
    DEFAULT_ITERATIONS,
    MAX_ITERATIONS,
    MIN_ITERATIONS,
    CredentialStore,
    hash_secret,
    validate_stored_secret,
)
from .endpoints import SpecError, parse_forward_spec
from .forward import start_local_forward
from .log import LEVELS, setup_logging
from .proxy import start_proxy
from .relay.client import RelayClientConfig, RelayClientService, RemoteForward
from .relay.server import RelayServerConfig, start_relay_server
from .relay.tls import RelayTLSError


class _ExpandedPath(click.Path):
    def convert(
        self,
        value: object,
        param: click.Parameter | None,
        ctx: click.Context | None,
    ) -> object:
        if isinstance(value, str) and value.startswith("~"):
            value = str(Path(value).expanduser())
        return super().convert(value, param, ctx)


def _resolve_credentials(
    username: str | None,
    password: str | None,
) -> CredentialStore | None:
    if password is not None and username is None:
        raise click.UsageError("--password 需要同时指定 --username")
    if username is None:
        return None
    if not username:
        raise click.UsageError("--username 不能为空")
    if password is None:
        password = click.prompt("代理密码", hide_input=True, confirmation_prompt=False)
    if not password:
        raise click.UsageError("代理密码不能为空")
    try:
        return CredentialStore.single(username, password)
    except ValueError as exc:
        raise click.UsageError(f"代理凭据无效: {exc}") from exc


def _validate_token(token: str | None) -> str | None:
    if token is None:
        return None
    try:
        validate_stored_secret(token)
    except ValueError as exc:
        raise click.UsageError(f"--token 无效: {exc}") from exc
    return token


def _exit_on_listen_error(logger: logging.Logger, host: str, port: int, exc: Exception) -> None:
    logger.error("failed to listen on %s:%d: %s", host, port, exc)
    raise SystemExit(1) from exc


def _echo_config_template() -> None:
    try:
        click.echo(CONFIG_TEMPLATE, nl=False)
    except UnicodeEncodeError:
        # Legacy Windows code pages (e.g. cp1252) cannot encode the Chinese
        # comments. Emit UTF-8 bytes instead so redirecting or piping the
        # template never crashes, regardless of the active code page.
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is None:
            raise
        buffer.write(CONFIG_TEMPLATE.encode("utf-8"))
        buffer.flush()


@click.group(
    name="twistunnel",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(__version__, "-V", "--version", prog_name="twistunnel")
@click.option(
    "--log-level",
    type=click.Choice(LEVELS, case_sensitive=False),
    default="INFO",
    show_default=True,
    help="日志级别",
)
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="提高日志详细程度（每多一个 -v 降一级，最低 DEBUG）",
)
@click.option(
    "-q",
    "--quiet",
    count=True,
    help="降低日志详细程度（每多一个 -q 升一级，最高 CRITICAL）",
)
@click.option(
    "--log-file",
    type=_ExpandedPath(dir_okay=False, path_type=Path),
    help="同时将日志写入文件（UTF-8）",
)
@click.option("--no-color", is_flag=True, help="禁用控制台颜色")
@click.option(
    "--config",
    "config_path",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    envvar="TWISTUNNEL_CONFIG",
    help="TOML 配置文件路径（也可用环境变量 TWISTUNNEL_CONFIG）；命令行与环境变量优先",
)
@click.pass_context
def main(
    ctx: click.Context,
    log_level: str,
    verbose: int,
    quiet: int,
    log_file: Path | None,
    no_color: bool,
    config_path: Path | None,
) -> None:
    """基于 Twisted 的本地/远程端口转发与 SOCKS5/HTTP 代理工具箱。"""
    proxy_users: dict[str, str] | None = None
    if config_path is not None:
        loaded = load_config(config_path)
        ctx.default_map = loaded.default_map
        proxy_users = loaded.proxy_users
        log_settings = loaded.log
        if (
            ctx.get_parameter_source("log_level") is ParameterSource.DEFAULT
            and "level" in log_settings
        ):
            log_level = log_settings["level"]
        if (
            ctx.get_parameter_source("log_file") is ParameterSource.DEFAULT
            and "file" in log_settings
        ):
            log_file = log_settings["file"]
        if (
            ctx.get_parameter_source("no_color") is ParameterSource.DEFAULT
            and "no_color" in log_settings
        ):
            no_color = log_settings["no_color"]
    ctx.ensure_object(dict)
    ctx.obj["proxy_users"] = proxy_users
    setup_logging(
        level=log_level,
        verbose=verbose,
        quiet=quiet,
        log_file=log_file,
        color=False if no_color else None,
    )


@main.command("forward")
@click.option(
    "-L",
    "--local-forward",
    "specs",
    multiple=True,
    required=True,
    metavar="[BIND_HOST:]PORT:HOST:HOSTPORT",
    help="本地端口转发规则，可重复指定",
)
@click.option(
    "--connect-timeout",
    type=click.FloatRange(min=0.1),
    default=10.0,
    show_default=True,
    help="目标连接超时（秒）",
)
def forward_command(specs: tuple[str, ...], connect_timeout: float) -> None:
    """本地端口转发（类似 ssh -L）。"""
    logger = logging.getLogger("twistunnel.forward")
    parsed_specs = []
    for raw in specs:
        try:
            parsed_specs.append(parse_forward_spec(raw, default_bind_host="127.0.0.1"))
        except SpecError as exc:
            raise click.BadParameter(str(exc), param_hint="'-L'") from exc
    listeners = []
    try:
        for spec in parsed_specs:
            listener = start_local_forward(
                spec,
                connect_timeout=connect_timeout,
                logger=logger,
            )
            actual = listener.getHost()
            logger.info(
                "local forward listening on %s:%d -> %s:%d",
                actual.host,
                actual.port,
                spec.target_host,
                spec.target_port,
            )
            listeners.append(listener)
    except CannotListenError as exc:
        for listener in listeners:
            listener.stopListening()
        _exit_on_listen_error(
            logger,
            parsed_specs[len(listeners)].listen_host,
            parsed_specs[len(listeners)].listen_port,
            exc,
        )
    logger.info("ready")
    reactor.run()


@main.command("proxy")
@click.option("--host", default="127.0.0.1", show_default=True, help="监听地址")
@click.option(
    "--port",
    type=click.IntRange(0, 65535),
    default=1080,
    show_default=True,
    help="监听端口（0 表示由系统分配）",
)
@click.option(
    "--protocol",
    type=click.Choice(["both", "socks5", "http"]),
    default="both",
    show_default=True,
    help="代理协议：socks5 / http / both（同端口自动识别）",
)
@click.option(
    "-u",
    "--username",
    envvar="TWISTUNNEL_PROXY_USERNAME",
    help="代理用户名（提供后启用认证；也可用环境变量 TWISTUNNEL_PROXY_USERNAME）",
)
@click.option(
    "-p",
    "--password",
    envvar="TWISTUNNEL_PROXY_PASSWORD",
    help="代理密码（也可用环境变量 TWISTUNNEL_PROXY_PASSWORD 或配置文件；省略时交互输入）",
)
@click.option(
    "--no-auth",
    is_flag=True,
    help="显式关闭认证（忽略环境变量或配置文件中的凭据）",
)
@click.option(
    "--connect-timeout",
    type=click.FloatRange(min=0.1),
    default=10.0,
    show_default=True,
    help="目标连接超时（秒）",
)
@click.pass_context
def proxy_command(
    ctx: click.Context,
    host: str,
    port: int,
    protocol: str,
    username: str | None,
    password: str | None,
    no_auth: bool,
    connect_timeout: float,
) -> None:
    """启动 SOCKS5 + HTTP 代理服务器。"""
    logger = logging.getLogger("twistunnel.proxy")
    if no_auth:
        for parameter in ("username", "password"):
            if ctx.get_parameter_source(parameter) is ParameterSource.COMMANDLINE:
                raise click.UsageError("--no-auth 不能与 --username/--password 同时使用")
        credentials = None
    elif username is not None or password is not None:
        credentials = _resolve_credentials(username, password)
    else:
        configured_users = ctx.obj.get("proxy_users") if isinstance(ctx.obj, dict) else None
        if configured_users:
            try:
                credentials = CredentialStore(configured_users)
            except ValueError as exc:
                raise click.UsageError(f"代理用户配置无效: {exc}") from exc
        else:
            credentials = None
    protocols = frozenset({"socks5", "http"}) if protocol == "both" else frozenset({protocol})
    try:
        listener = start_proxy(
            host,
            port,
            credentials=credentials,
            protocols=protocols,
            connect_timeout=connect_timeout,
            logger=logger,
        )
    except CannotListenError as exc:
        _exit_on_listen_error(logger, host, port, exc)
    actual = listener.getHost()
    if credentials is None:
        logger.warning("authentication is DISABLED; anyone who can reach the proxy can use it")
    else:
        logger.info("authentication enabled for %d user(s)", len(credentials))
    logger.info(
        "proxy server listening on %s:%d (protocol=%s)",
        actual.host,
        actual.port,
        protocol,
    )
    logger.info("ready")
    reactor.run()


@main.command("relay-server")
@click.option("--host", default="0.0.0.0", show_default=True, help="控制端口监听地址")
@click.option(
    "--port",
    type=click.IntRange(0, 65535),
    default=7000,
    show_default=True,
    help="控制端口（0 表示由系统分配）",
)
@click.option(
    "--token",
    envvar="TWISTUNNEL_TOKEN",
    help="客户端认证令牌（也可用环境变量 TWISTUNNEL_TOKEN 或配置文件）",
)
@click.option(
    "--tls-cert",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="TLS 证书 PEM 文件（与 --tls-key 同时指定后控制端口启用 TLS）",
)
@click.option(
    "--tls-key",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="TLS 私钥 PEM 文件（与 --tls-cert 成对使用）",
)
@click.option(
    "--tls-client-ca",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="客户端 CA 证书 PEM（指定后要求客户端提供证书，启用双向 TLS 认证）",
)
@click.option(
    "--handshake-timeout",
    type=click.FloatRange(min=0),
    default=10.0,
    show_default=True,
    help="客户端注册超时（秒，0 表示不限制）",
)
def relay_server_command(
    host: str,
    port: int,
    token: str | None,
    tls_cert: Path | None,
    tls_key: Path | None,
    tls_client_ca: Path | None,
    handshake_timeout: float,
) -> None:
    """远程端口转发中继服务端（接收 ssh -R 风格的注册请求）。"""
    logger = logging.getLogger("twistunnel.relay.server")
    token = _validate_token(token)
    if (tls_cert is None) != (tls_key is None):
        raise click.UsageError("--tls-cert 与 --tls-key 必须同时指定")
    config = RelayServerConfig(
        host=host,
        port=port,
        token=token,
        handshake_timeout=handshake_timeout,
        tls_cert=tls_cert,
        tls_key=tls_key,
        tls_client_ca=tls_client_ca,
    )
    try:
        listener = start_relay_server(config, logger)
    except CannotListenError as exc:
        _exit_on_listen_error(logger, host, port, exc)
    except RelayTLSError as exc:
        raise click.UsageError(str(exc)) from exc
    actual = listener.getHost()
    tls_summary = "disabled"
    if tls_cert is not None:
        tls_summary = "enabled"
        if tls_client_ca is not None:
            tls_summary += ", client certificate verification required"
    auth_summary = "enabled" if token else "DISABLED"
    if token is not None and tls_client_ca is not None:
        auth_summary = "token + client certificate"
    elif token is None and tls_client_ca is not None:
        auth_summary = "client certificate only"
    logger.info(
        "relay server listening on %s:%d (token authentication %s, TLS %s)",
        actual.host,
        actual.port,
        auth_summary,
        tls_summary,
    )
    logger.info("ready")
    reactor.run()


@main.command("relay-client")
@click.option("--server-host", default="127.0.0.1", show_default=True, help="中继服务端地址")
@click.option(
    "--server-port",
    type=click.IntRange(0, 65535),
    default=7000,
    show_default=True,
    help="中继服务端控制端口",
)
@click.option(
    "--token",
    envvar="TWISTUNNEL_TOKEN",
    help="认证令牌（也可用环境变量 TWISTUNNEL_TOKEN 或配置文件）",
)
@click.option(
    "--tls",
    "tls_enabled",
    is_flag=True,
    help="使用 TLS 连接中继服务端（服务端需以 --tls-cert/--tls-key 启动）",
)
@click.option(
    "--tls-ca",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="验证服务端证书的 CA PEM 文件（自签证书可直接指定服务端证书；缺省使用系统信任库）",
)
@click.option(
    "--tls-server-name",
    help="TLS 主机名校验名称（默认使用 --server-host；连接 IP 时可指定证书中的域名）",
)
@click.option(
    "--tls-client-cert",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="客户端证书 PEM 文件（服务端启用双向 TLS 认证时提供）",
)
@click.option(
    "--tls-client-key",
    type=_ExpandedPath(exists=True, dir_okay=False, readable=True, path_type=Path),
    help="客户端私钥 PEM 文件（与 --tls-client-cert 成对使用）",
)
@click.option(
    "-R",
    "--remote-forward",
    "specs",
    multiple=True,
    required=True,
    metavar="[BIND_HOST:]REMOTE_PORT:LOCAL_HOST:LOCAL_PORT",
    help="远程端口转发规则，可重复指定",
)
@click.option(
    "--connect-timeout",
    type=click.FloatRange(min=0.1),
    default=10.0,
    show_default=True,
    help="连接中继与本地目标的超时（秒）",
)
@click.option(
    "--reconnect/--no-reconnect",
    default=True,
    show_default=True,
    help="控制连接断开后自动重连",
)
@click.option(
    "--reconnect-interval",
    type=click.FloatRange(min=0.1),
    default=2.0,
    show_default=True,
    help="重连初始间隔（秒，指数退避至 30 秒）",
)
def relay_client_command(
    server_host: str,
    server_port: int,
    token: str | None,
    tls_enabled: bool,
    tls_ca: Path | None,
    tls_server_name: str | None,
    tls_client_cert: Path | None,
    tls_client_key: Path | None,
    specs: tuple[str, ...],
    connect_timeout: float,
    reconnect: bool,
    reconnect_interval: float,
) -> None:
    """远程端口转发客户端（类似 ssh -R，通过中继暴露本地服务）。"""
    logger = logging.getLogger("twistunnel.relay.client")
    token = _validate_token(token)
    if not tls_enabled and (
        tls_ca is not None or tls_server_name is not None or tls_client_cert is not None
    ):
        raise click.UsageError("--tls-ca/--tls-server-name/--tls-client-cert 需要同时指定 --tls")
    if (tls_client_cert is None) != (tls_client_key is None):
        raise click.UsageError("--tls-client-cert 与 --tls-client-key 必须同时指定")
    if tls_server_name is not None and not tls_server_name.strip():
        raise click.UsageError("--tls-server-name 不能为空")
    forwards = []
    for index, raw in enumerate(specs):
        try:
            spec = parse_forward_spec(raw, default_bind_host="127.0.0.1")
        except SpecError as exc:
            raise click.BadParameter(str(exc), param_hint="'-R'") from exc
        forwards.append(
            RemoteForward(
                forward_id=index,
                bind_host=spec.listen_host,
                bind_port=spec.listen_port,
                local_host=spec.target_host,
                local_port=spec.target_port,
            )
        )
    config = RelayClientConfig(
        server_host=server_host,
        server_port=server_port,
        token=token,
        forwards=forwards,
        connect_timeout=connect_timeout,
        reconnect=reconnect,
        reconnect_interval=reconnect_interval,
        tls_enabled=tls_enabled,
        tls_ca=tls_ca,
        tls_server_name=tls_server_name,
        tls_client_cert=tls_client_cert,
        tls_client_key=tls_client_key,
    )
    try:
        service = RelayClientService(config, logger)
    except RelayTLSError as exc:
        raise click.UsageError(str(exc)) from exc
    reactor.addSystemEventTrigger("before", "shutdown", service.stop)
    service.start()
    reactor.run()
    raise SystemExit(service.exit_code)


@main.command("hash-secret")
@click.option(
    "--iterations",
    type=click.IntRange(min=MIN_ITERATIONS, max=MAX_ITERATIONS),
    default=DEFAULT_ITERATIONS,
    show_default=True,
    help="PBKDF2 迭代次数",
)
@click.option(
    "--stdin",
    "from_stdin",
    is_flag=True,
    help="从标准输入读取一行秘密值（便于脚本化生成）",
)
def hash_secret_command(iterations: int, from_stdin: bool) -> None:
    """为代理密码或中继服务端 token 生成加盐 PBKDF2 哈希。"""
    if from_stdin:
        secret = sys.stdin.readline().rstrip("\r\n")
        if not secret:
            raise click.UsageError("标准输入为空")
    else:
        secret = click.prompt(
            "请输入要哈希的密码/令牌",
            hide_input=True,
            confirmation_prompt=True,
        )
        if not secret:
            raise click.UsageError("密码/令牌不能为空")
    click.echo(hash_secret(secret, iterations=iterations))


@main.command("dump-config")
@click.option(
    "-o",
    "--output",
    type=_ExpandedPath(dir_okay=False, path_type=Path),
    help="写入指定文件（默认输出到标准输出）",
)
@click.option("--force", is_flag=True, help="输出文件已存在时覆盖")
def dump_config_command(output: Path | None, force: bool) -> None:
    """输出带注释的 TOML 配置模板。"""
    if output is None:
        _echo_config_template()
        return
    if output.exists() and not force:
        raise click.UsageError(f"文件已存在: {output}（使用 --force 覆盖）")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(CONFIG_TEMPLATE)
    except OSError as exc:
        raise click.UsageError(f"无法写入 {output}: {exc.strerror or exc}") from exc
    click.echo(f"配置模板已写入 {output}", err=True)
