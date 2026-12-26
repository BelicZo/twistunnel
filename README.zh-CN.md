# twistunnel

[简体中文](README.zh-CN.md) · [English](README.md) · [更新日志](CHANGELOG.md) · [安全策略](SECURITY.md)

[![CI](https://github.com/BelicZo/twistunnel/actions/workflows/ci.yml/badge.svg)](https://github.com/BelicZo/twistunnel/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

基于 Python Twisted 的网络隧道与代理工具箱：本地端口转发、SOCKS5 + HTTP 代理、远程端口转发中继（ssh -R 风格）。

## 功能特性

- **本地端口转发**（类似 `ssh -L`）：支持多条 `-L` 规则、IPv4/IPv6，默认仅监听 `127.0.0.1`
- **SOCKS5 + HTTP 代理**：同一个端口自动识别 SOCKS5 / HTTP（也可用 `--protocol` 限定），支持 HTTP CONNECT 长隧道、普通 HTTP 转发及客户端连接 keep-alive 复用
- **代理认证**：支持 SOCKS5 用户名密码认证（RFC 1929）与 HTTP Basic 代理认证（`Proxy-Authorization`），支持多用户及 PBKDF2 加盐哈希存储，可通过 `--no-auth` 显式关闭
- **远程端口转发**（类似 `ssh -R`）：自带中继服务端 `relay-server` 与客户端 `relay-client`，单条控制连接复用多条数据流，支持多 `-R`、令牌认证、自动重连，控制连接可选 TLS 加密与双向证书认证（mTLS）
- **日志清晰、多等级**：`DEBUG/INFO/WARNING/ERROR/CRITICAL`，支持 `-v`/`-q`、日志文件、颜色控制，包含代理/中继认证成功与失败审计日志
- **配置与环境变量**：密码/令牌等敏感参数可通过环境变量或 TOML 配置文件加载，支持加盐哈希存储，避免明文出现在命令行或配置文件中
- **Python 3.10+**，使用 `uv` 管理虚拟环境，`ruff` 格式化与检查，支持打包为 wheel / sdist
- **独立二进制程序**：基于 PyInstaller 打包为 Linux（x86_64 / arm64）、Windows、macOS 单文件可执行程序，附带 GitHub Actions 多平台构建与冒烟测试工作流

如果有问题或建议，欢迎通过 [Issues](https://github.com/BelicZo/twistunnel/issues) 反馈；安全漏洞请按 [安全策略](SECURITY.md) 私下报告。

## 环境要求

- Python >= 3.10
- [uv](https://docs.astral.sh/uv/)

运行时依赖：`twisted[tls]>=24.3.0`、`click>=8.1.7`，Python 3.10 额外依赖 `tomli>=2.0`（3.11+ 使用标准库 `tomllib` 解析 TOML 配置）。核心网络能力直接建立在 Twisted 事件驱动模型上（Linux 默认 epoll、macOS / Windows 默认 select），转发与代理均为异步流式转发。`uv sync` 还会安装开发依赖（`pytest`、`ruff`、`pyinstaller`）。

## 快速开始

```bash
# 创建虚拟环境并安装依赖（包含 dev 依赖）
uv sync

# 查看帮助
uv run twistunnel --help
uv run twistunnel proxy --help

# 也可以直接使用虚拟环境中的可执行文件
.venv/Scripts/twistunnel.exe --help   # Windows
.venv/bin/twistunnel --help           # Linux / macOS
```

以下示例统一使用 `uv run twistunnel`。

## 1. 本地端口转发

语法：`-L [BIND_HOST:]LISTEN_PORT:TARGET_HOST:TARGET_PORT`，`BIND_HOST` 默认 `127.0.0.1`。

```bash
# 本地 8080 -> 远程 example.com:80
uv run twistunnel forward -L 8080:example.com:80

# 多条规则，可显式指定监听地址
uv run twistunnel forward \
  -L 127.0.0.1:8080:example.com:80 \
  -L 0.0.0.0:2222:127.0.0.1:22

# IPv6 地址用方括号
uv run twistunnel forward -L "[::1]:8080:[::1]:9000"
```

客户端断开或目标连接失败时，转发连接会被关闭并记录日志。`--connect-timeout` 控制连接目标的超时时间（默认 10 秒）。

## 2. SOCKS5 + HTTP 代理

```bash
# 同端口同时支持 SOCKS5 与 HTTP，不需要认证（会输出安全警告）
uv run twistunnel proxy --port 1080 --no-auth

# 只启用 SOCKS5，并启用用户名密码认证
uv run twistunnel proxy --port 1080 --protocol socks5 -u alice -p s3cret

# 只启用 HTTP 代理，开启认证
uv run twistunnel proxy --port 8080 --protocol http --username alice --password s3cret

# 仅指定用户名：交互式输入密码（不回显）
uv run twistunnel proxy --port 1080 --username alice

# 从环境变量读取密码（避免密码出现在命令行/进程列表）
export TWISTUNNEL_PROXY_PASSWORD=s3cret          # PowerShell: $env:TWISTUNNEL_PROXY_PASSWORD = "s3cret"
uv run twistunnel proxy --port 1080 --username alice

# 从 TOML 配置文件加载全部参数（见“配置文件与环境变量”章节）
uv run twistunnel --config ./twistunnel.toml proxy
```

支持的协议与行为：

- **SOCKS5**：RFC 1928 CONNECT（IPv4 / 域名 / IPv6），认证使用 RFC 1929 用户名密码子协商；启用认证时只接受用户名密码方式，关闭认证时使用无认证方式。BIND / UDP ASSOCIATE 等命令返回 `command not supported`。
- **HTTP 代理**：`CONNECT host:port` 建立长连接隧道；普通 HTTP 请求（`GET http://host/path` 等）按 origin-form 转发到目标服务器。启用认证时要求 `Proxy-Authorization: Basic ...`，失败返回 `407` 并带 `Proxy-Authenticate` 并关闭连接。
- **HTTP 连接复用**：对 HTTP/1.1、无请求体（无 `Content-Length > 0` 且无 `Transfer-Encoding`）且未要求 `Connection: close`/`Upgrade` 的请求，代理会在同一客户端 TCP 连接上支持 keep-alive：上游仍按“一请求一上游连接、`Connection: close`”处理，代理会改写响应头中的 `Connection` 为 `keep-alive`；收到 `Content-Length` 对应的完整响应体（或无 body 响应）后即可复用该客户端连接处理下一个请求。若响应无法定界（无 `Content-Length`、非 chunked、非无 body 状态），响应头会改写为 `Connection: close` 并在响应结束后关闭客户端连接；带请求体的请求（POST、PUT、chunked 请求体等）、HTTP/1.0 请求、客户端要求关闭、上游响应截断或畸形时也会关闭连接。不支持 HTTP pipelining（同一连接未收到响应前发下一个请求）。
- 认证由 `--username` + `--password` 启用（可来自命令行、环境变量或配置文件）；`--no-auth` 显式关闭认证并忽略环境变量/配置文件中的凭据，若同时在命令行传 `--username`/`--password` 则报错。
- 默认不提供凭据时不启用认证，并在启动日志中输出 `WARNING` 提醒；请勿在无认证的情况下暴露到公网。

客户端示例：

```bash
# HTTP 代理（认证）
curl -x http://alice:s3cret@127.0.0.1:8080 http://example.com/
curl -x http://alice:s3cret@127.0.0.1:8080 https://example.com/     # 通过 CONNECT

# SOCKS5（认证；socks5h 表示由代理解析域名）
curl -x socks5h://alice:s3cret@127.0.0.1:1080 https://example.com/
```

其他选项：`--host`（默认 `127.0.0.1`）、`--port`（默认 1080，`0` 表示随机端口）、`--protocol both|socks5|http`、`--connect-timeout`。

## 3. 远程端口转发（ssh -R 中继）

由中继服务端与客户端配合完成：客户端主动连接中继服务端并注册远端监听端口；外部用户访问中继的远端端口时，流量经控制连接复用隧道回到客户端，再由客户端转发到本地目标。

### 启动中继服务端

```bash
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 --token my-secret-token
```

- 控制端口默认 `0.0.0.0:7000`，`--token` 也可通过环境变量 `TWISTUNNEL_TOKEN` 提供。
- 不设置 token 时会记录安全警告并允许任何客户端注册。
- `--handshake-timeout` 限制客户端注册超时（默认 10 秒，`0` 表示不限制）。
- `--tls-cert` + `--tls-key` 为控制端口启用 TLS（两者必须成对指定）；再配合 `--tls-client-ca` 时要求客户端提供由该 CA 签发的证书，即双向 TLS 认证（mTLS，可与 token 叠加使用）。

```bash
# 启用 TLS（仅加密 + 服务器证书）
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 --token my-secret-token \
  --tls-cert server-cert.pem --tls-key server-key.pem

# 启用双向 TLS 认证（客户端必须持有由 ca.pem 签发的证书，可与 token 叠加）
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 \
  --tls-cert server-cert.pem --tls-key server-key.pem --tls-client-ca ca.pem
```

CA / 服务器 / 客户端证书的生成与排错（含已验证的 openssl 命令与常见报错）见 [docs/relay-tls.md](docs/relay-tls.md)。

### 启动转发客户端

语法：`-R [BIND_HOST:]REMOTE_PORT:LOCAL_HOST:LOCAL_PORT`，`BIND_HOST` 是中继服务端上监听的地址，默认 `127.0.0.1`（与 `ssh -R` 一致）；需要对外暴露时显式写 `0.0.0.0`。

```bash
# 将中继上的 9000 端口转发到本机 22 端口
uv run twistunnel relay-client \
  --server-host relay.example.com --server-port 7000 \
  --token my-secret-token \
  -R 0.0.0.0:9000:127.0.0.1:22

# 多条规则
uv run twistunnel relay-client \
  --server-host 127.0.0.1 --server-port 7000 \
  -R 127.0.0.1:9000:127.0.0.1:8000 \
  -R 127.0.0.1:9001:127.0.0.1:8001
```

- 客户端默认自动重连（`--reconnect`，指数退避至 30 秒，初始间隔 `--reconnect-interval` 默认 2 秒），可用 `--no-reconnect` 关闭。
- 中继认证失败、注册参数非法或远端端口绑定失败属于致命错误，客户端以退出码 `1` 退出。
- 远端端口写 `0` 时由中继分配随机端口，实际绑定结果会记录在客户端与中继日志中。
- 中继协议为自定义二进制帧（控制帧 + 多路复用数据流），默认不做传输加密；服务端启用 TLS 后客户端需用 `--tls` 连接。
- `--token` 可来自命令行、环境变量 `TWISTUNNEL_TOKEN` 或配置文件。

### 启用 TLS 连接（服务端已启用 TLS 时）

```bash
uv run twistunnel relay-client \
  --server-host relay.example.com --server-port 7000 \
  --tls \
  --tls-ca ca.pem \
  --tls-server-name relay.example.com \
  --tls-client-cert client-cert.pem --tls-client-key client-key.pem \
  -R 0.0.0.0:9000:127.0.0.1:22
```

- `--tls` 启用 TLS 连接，客户端会校验服务端证书的主机名（`--tls-server-name`，默认取 `--server-host`；连接 IP 时可指定证书中的域名）。
- `--tls-ca` 指定受信任 CA 的 PEM 文件（自签证书可直接指定服务器证书本身）；缺省时使用系统信任库。自签服务器证书建议在证书 SAN 中包含客户端连接所用的域名或 IP。
- `--tls-client-cert` + `--tls-client-key`（成对指定）提供客户端证书，用于服务端的双向 TLS 认证。
- TLS 握手失败（证书不受信、主机名不匹配、缺少客户端证书等）与普通连接失败一样走重连逻辑，`--no-reconnect` 时以退出码 `1` 退出。

## 配置文件与环境变量

可以先用命令导出带注释的完整配置模板，再按需修改使用：

```bash
# 输出到标准输出
uv run twistunnel dump-config

# 写入文件（自动创建父目录；文件已存在时需加 --force 覆盖）
uv run twistunnel dump-config -o ./twistunnel.toml
uv run twistunnel dump-config -o ./twistunnel.toml --force
```

仓库中也提供了一份相同内容的示例：[`examples/twistunnel.toml.example`](examples/twistunnel.toml.example)。模板包含全部支持配置段和配置项的注释说明；其中的 `change-me` / `change-me-token` 均为占位值，使用前请替换。

敏感参数（代理密码、中继 token）无需写在命令行里，支持以下来源，优先级从高到低：

1. 命令行显式参数
2. 环境变量
3. TOML 配置文件（`--config FILE` 或环境变量 `TWISTUNNEL_CONFIG`）
4. 内置默认值

### 环境变量

| 环境变量 | 作用 | 对应参数 |
|---|---|---|
| `TWISTUNNEL_TOKEN` | 中继认证令牌 | `relay-server` / `relay-client` 的 `--token` |
| `TWISTUNNEL_PROXY_USERNAME` | 代理用户名 | `proxy` 的 `--username` |
| `TWISTUNNEL_PROXY_PASSWORD` | 代理密码 | `proxy` 的 `--password`（省略用户名时仍会交互提示密码） |
| `TWISTUNNEL_CONFIG` | TOML 配置文件路径 | 全局 `--config` |

```bash
# relay 服务端/客户端通过环境变量提供 token（两边使用相同 token）
export TWISTUNNEL_TOKEN=my-secret-token
uv run twistunnel relay-server --host 0.0.0.0 --port 7000
uv run twistunnel relay-client --server-host relay.example.com --server-port 7000 \
  -R 0.0.0.0:9000:127.0.0.1:22
```

### TOML 配置文件

使用 `--config` 或 `TWISTUNNEL_CONFIG` 加载，配置只作为子命令参数的默认值，命令行与环境变量始终优先。示例：

```toml
[log]
level = "INFO"
file = "twistunnel.log"    # 支持 ~ 展开；相对路径相对于配置文件所在目录
no_color = true

[forward]
local_forwards = ["127.0.0.1:8080:example.com:80"]

[proxy]
host = "127.0.0.1"
port = 1080
protocol = "both"
connect_timeout = 10.0
# 单用户方式：username + password（二选一，不可与下面的 [proxy.users] 同时配置）
# username = "alice"
# password = "s3cret"

# 多用户方式：用户名 = 密码或哈希（推荐使用 hash-secret 生成的哈希）
[proxy.users]
alice = "pbkdf2_sha256$100000$<salt>$<hash>"
bob = "pbkdf2_sha256$100000$<salt>$<hash>"

[relay-server]
host = "0.0.0.0"
port = 7000
# 服务端可存哈希（客户端仍需配置原始 token）
# token = "pbkdf2_sha256$100000$<salt>$<hash>"
token = "my-secret-token"
handshake_timeout = 10.0
# 控制端口启用 TLS（支持 ~ 展开，如 ~/certs/server-cert.pem；相对路径相对于配置文件所在目录）
tls_cert = "server-cert.pem"
tls_key = "server-key.pem"
# 可选：要求客户端证书（双向 TLS 认证）
# tls_client_ca = "ca.pem"

[relay-client]
server_host = "relay.example.com"
server_port = 7000
token = "my-secret-token"
remote_forwards = ["0.0.0.0:9000:127.0.0.1:22"]
connect_timeout = 10.0
reconnect = true
reconnect_interval = 2.0
# 启用 TLS 连接（支持 ~ 展开；相对路径相对于配置文件所在目录）
tls = true
tls_ca = "ca.pem"
tls_server_name = "relay.example.com"
# 服务端要求客户端证书时提供
# tls_client_cert = "client-cert.pem"
# tls_client_key = "client-key.pem"
```

```bash
# 使用配置文件启动（配置中的 [proxy] 段作为 proxy 子命令默认参数）
uv run twistunnel --config ./twistunnel.toml proxy

# 命令行覆盖配置中的端口并显式关闭认证（忽略配置凭据）
uv run twistunnel --config ./twistunnel.toml proxy --port 2080 --no-auth

# 也可以通过环境变量指定配置文件
export TWISTUNNEL_CONFIG=/etc/twistunnel/twistunnel.toml
uv run twistunnel proxy
```

配置说明：

- 支持的配置段：`log`、`forward`、`proxy`、`relay-server`、`relay-client`；`[log]` 支持 `level`、`file`、`no_color`
- 配置中的路径项（`[log].file`、`tls_cert`、`tls_key`、`tls_client_ca`、`tls_ca`、`tls_client_cert`、`tls_client_key`）支持 `~` 展开（如 `~/certs/server-cert.pem`），相对路径相对于配置文件所在目录解析
- 配置键名使用下划线或连字符均可（如 `server_host` 与 `server-host`）；`local_forwards` / `remote_forwards` 为字符串数组；布尔值使用 TOML 的 `true`/`false`
- 代理多用户通过 `[proxy.users]` 配置（`用户名 = 密码或哈希`），不能与 `[proxy]` 中的 `username`/`password` 同时配置；命令行 `--username`/`--password` 或环境变量凭据会覆盖配置中的多用户表
- `--no-auth` 会忽略环境变量与配置文件中的代理凭据；只有在命令行同时显式给出 `--username`/`--password` 时才会报冲突错误
- 配置校验失败时仅提示配置段/配置项名称与类型要求，不回显配置值
- 安全建议：配置文件不要提交到版本库，POSIX 系统建议 `chmod 600`；共享机器上环境变量也可能被同用户或管理员读取，生产环境请结合最小权限与访问控制

### 多用户与加盐哈希

代理支持同时配置多个用户名/密码，密码和中继服务端 token 既可以写明文（兼容旧用法），也可以写加盐哈希。

生成哈希：

```bash
# 交互输入（不回显，需输入两次确认）
uv run twistunnel hash-secret

# 脚本方式：从标准输入读取一行（避免命令行暴露明文）
printf '%s\n' 'my-secret-token' | uv run twistunnel hash-secret --stdin

# 自定义迭代次数（范围 1000 ~ 10000000，默认 100000）
uv run twistunnel hash-secret --iterations 600000
```

哈希格式为 `pbkdf2_sha256$<迭代次数>$<base64 盐>$<base64 哈希>`：使用 PBKDF2-HMAC-SHA256，每个密码/令牌生成独立随机 16 字节盐，默认 100000 次迭代，校验使用常量时间比较。盐和参数随哈希一起存储，不需要额外的字段；相同密码每次生成的哈希不同。该格式是不可逆哈希，不能还原原始密码。

默认迭代次数为 100000，是为了在在线代理认证场景下降低 CPU 开销（PBKDF2 是慢哈希，60 万次迭代通常会导致每次未命中缓存的校验占用数百毫秒 CPU）。已生成的哈希按自身记录的迭代次数校验，不受默认值变化影响；如需让已有用户使用更低成本，请用新默认重新生成并替换哈希。安全性权衡：OWASP 对离线密码存储推荐约 600000 次；如果配置泄露风险较高或用户密码较弱，可用 `--iterations 600000`（或更高）生成哈希，并配合访问来源限制、强密码与 TLS/VPN。

```toml
# 代理多用户（推荐全部使用哈希；明文也可以）
[proxy.users]
alice = "pbkdf2_sha256$100000$..."
bob = "pbkdf2_sha256$100000$..."

# 中继服务端：可存 token 的哈希；客户端仍使用原始 token 认证
[relay-server]
token = "pbkdf2_sha256$100000$..."
```

说明与建议：

- **密码/令牌应使用加盐哈希，而不是可逆加密**：服务端只需要校验，不需要还原原文；如果用可逆加密，解密密钥仍需保存在同一环境，无法真正防止泄露
- 代理认证对每个新连接校验一次（HTTP Basic 每次请求都会携带凭据），PBKDF2 哈希校验会带来 CPU 开销；实现中对最近成功校验过的凭据有进程内 300 秒/128 条的短期缓存，命中缓存时只做快速 HMAC 摘要检查，不重复执行 PBKDF2；生产环境可按安全要求调整迭代次数
- 中继服务端 token 哈希只在客户端建立控制连接并注册时校验一次；**客户端仍必须配置原始 token**，不要把哈希配置给 `relay-client`
- 代理用户名密码的哈希可以来自配置文件；`--username`/`--password`/环境变量仍兼容明文，也接受哈希格式字符串（但环境变量本身仍需保护）

## 日志

所有日志输出到 **stderr**。日志格式：

```
2026-12-24 22:32:45 INFO     twistunnel.proxy: proxy server listening on 127.0.0.1:1080 ...
```

全局选项需放在子命令之前：

```bash
uv run twistunnel --log-level DEBUG proxy --port 1080 --no-auth
uv run twistunnel -v proxy --port 1080 --no-auth          # 提升到 DEBUG
uv run twistunnel -q proxy --port 1080 --no-auth          # 降低详细程度
uv run twistunnel --log-file twistunnel.log proxy --port 1080 --no-auth  # 同时写入 UTF-8 文件
uv run twistunnel --no-color proxy --port 1080 --no-auth
# 日志默认值也可写在配置文件的 [log] 段（level / file / no_color），命令行选项优先
uv run twistunnel --config ./twistunnel.toml proxy
```

级别：`DEBUG`（默认 `INFO`）、`INFO`、`WARNING`、`ERROR`、`CRITICAL`。`-v`/`-q` 可重复叠加（最低 `DEBUG`，最高 `CRITICAL`）。Twisted 自身日志（警告/错误）会桥接到标准库日志。

代理（proxy）日志说明：默认 `INFO` 记录启动信息、每条代理请求（如 `HTTP GET host:port`、`SOCKS5 CONNECT host:port`）；客户端连接关闭的流量统计日志（`closed (mode=..., recv=... sent=...)`）在 `DEBUG` 级别，使用 `-v` 或 `--log-level DEBUG` 可查看。若认为每条请求日志过多，可使用 `-q` 将级别提升到 `WARNING`。

认证日志说明：

- **成功**（`INFO`）：
  - 代理：`SOCKS5 authentication succeeded for user 'alice'`；`HTTP proxy authentication succeeded for user 'alice'`。SOCKS5 每个客户端连接认证一次；HTTP 代理对同一客户端连接上的相同用户只在首次成功时记录一次，避免 keep-alive 多请求刷屏；同一连接切换用户名会重新记录
  - 中继服务端：`relay client <addr>: token authentication succeeded`（配置了 token 时，客户端注册通过校验后记录）；`relay client <addr>: TLS client certificate authentication succeeded (CN=...)`（启用双向 TLS 认证时记录，subject 经安全过滤）
- **失败**（`WARNING`）：记录客户端地址、协议和失败原因/尝试的用户名（如认证失败、缺少或畸形 `Proxy-Authorization`、客户端不提供可接受的 SOCKS5 认证方式、中继 token 认证失败）
- 日志**不会记录密码、密码哈希或 token**；用户名在写入日志前会去除不可打印字符并截断（最长 64 字符），防止日志注入

## Python 包打包（wheel / sdist）

```bash
# 构建 wheel 与源码包到 dist/
uv build

# 安装构建产物（示例，按实际文件名）
uv pip install dist/twistunnel-0.1.0-py3-none-any.whl

# 验证
twistunnel --version
```

构建配置位于 `pyproject.toml`：构建后端为 `hatchling`，入口点为 `twistunnel = "twistunnel.cli:main"`，wheel 仅包含 `src/twistunnel` 包，sdist 额外包含测试、打包脚本与 CI 工作流。

## 二进制可执行文件打包（Windows / Linux / macOS）

基于 PyInstaller `--onefile` 打包为单文件可执行程序（内嵌 Python 解释器与依赖，不要求目标机器安装 Python）。PyInstaller 不支持交叉编译，因此 Linux、Windows、macOS 二进制需要分别在对应系统上构建。

### 本地构建（当前平台）

```bash
uv sync                                        # 安装依赖（含 pyinstaller）
uv run python packaging/build_binary.py        # 构建当前平台二进制到 dist/bin/
uv run python packaging/smoke_binary.py        # 对构建产物运行端到端冒烟测试
```

产物命名：`twistunnel-<version>-<platform>-<arch>[.exe]`，并同时生成 `.sha256` 校验文件。示例：

- `dist/bin/twistunnel-0.1.0-windows-x86_64.exe`
- `dist/bin/twistunnel-0.1.0-linux-x86_64`
- `dist/bin/twistunnel-0.1.0-linux-arm64`
- `dist/bin/twistunnel-0.1.0-macos-arm64`

构建脚本 `packaging/build_binary.py` 负责：

- 使用 `packaging/entrypoint.py` 作为二进制入口（`twistunnel.cli:main`）
- 按平台加入 Twisted 动态导入的 reactor hidden imports（Linux：`epollreactor` / `pollreactor` / `selectreactor`；Windows / macOS：`selectreactor`），并复制 Twisted 包元数据
- 输出 `--onefile --console` 二进制并写入 `SHA256`

`packaging/smoke_binary.py` 会实际执行产物并验证：`--version`、本地转发、带认证的 SOCKS5 + HTTP 代理（含普通 HTTP keep-alive 复用与 CONNECT 域名目标）、TOML 配置文件加载（哈希多用户与日志）、环境变量提供密码/令牌、relay-server + relay-client 远程转发。可指定路径：`uv run python packaging/smoke_binary.py dist/bin/<binary>`。

### CI 自动构建多平台二进制

仓库自带 GitHub Actions 工作流 `.github/workflows/build-binaries.yml`：

- 触发方式：`workflow_dispatch` 手动触发，或推送 `v*` 标签（如 `git tag v0.1.0 && git push origin v0.1.0`）
- 构建矩阵：
  - Linux x86_64：`ubuntu-22.04` 主机 + `quay.io/pypa/manylinux2014_x86_64:2026.12.26-1` 容器
  - Linux arm64：`ubuntu-24.04-arm` 原生 ARM64 主机 + `quay.io/pypa/manylinux2014_aarch64:2026.12.26-1` 容器
  - Windows x86_64：`windows-latest`
  - macOS arm64：`macos-latest`
- 每个平台先在主机上执行：安装 Python 3.10 → `uv sync --locked` → `pytest` → `ruff` 静态检查与格式检查
- Linux 随后在固定版本的 manylinux2014 容器内（CentOS 7，glibc 2.17 基线）使用 uv 管理的可移植 CPython 3.10（自带共享 `libpython`，镜像内置的静态 CPython 无法用于 PyInstaller）并按 `uv.lock` 安装依赖，依次运行 `build_binary.py` 与 `smoke_binary.py`，确保产物和冒烟测试都运行在最低 glibc 基线上；Windows / macOS 则直接在主机上构建并冒烟测试
- 各平台上传 artifact：`twistunnel-linux-x86_64`、`twistunnel-linux-arm64`、`twistunnel-windows-x86_64`、`twistunnel-macos-arm64`
- 推送 `v*` 标签时，额外的 release job 汇总全部二进制与 `.sha256` 并创建 GitHub Release

```bash
# 手动触发（需要 GitHub CLI）
gh workflow run build-binaries.yml

# 或打标签发布
git tag v0.1.0
git push origin v0.1.0
```

### 运行与校验说明

- **Linux**：`chmod +x dist/bin/twistunnel-*-linux-*` 后直接运行。提供 `x86_64` 与 `arm64`（`aarch64`）两种架构；工作流在 manylinux2014 容器内用 Python 3.10 构建，产物最低要求 **glibc 2.17**（适用于 CentOS/RHEL 7+、Debian 8+、Ubuntu 14.04+ 等 64 位 glibc 发行版），不再依赖 Ubuntu 22.04 的 glibc 2.35。Alpine 等 musl 发行版不在支持范围内。
- **Windows**：直接运行 `.exe`。单文件程序首次启动会解压到临时目录，启动耗时略长属于正常现象；二进制未做代码签名，SmartScreen 可能提示，选择“仍要运行”即可。
- **macOS**：二进制未做 Apple 开发者签名与公证，Gatekeeper 可能拦截，可执行 `xattr -dr com.apple.quarantine dist/bin/twistunnel-*-macos-*` 或右键选择“打开”；架构由构建 runner 决定（Apple Silicon 为 `arm64`，Intel 为 `x86_64`），如需两种架构可在工作流中增加对应 runner。
- **校验和**：Linux/macOS 使用 `sha256sum -c twistunnel-*.sha256`；Windows 使用 `Get-FileHash .\twistunnel-*.exe -Algorithm SHA256` 与 `.sha256` 文件内容比对。

## 开发与测试

```bash
uv sync                                  # 创建 .venv 并安装运行与开发依赖
uv run ruff format src tests packaging   # 代码格式化
uv run ruff check src tests packaging    # 静态检查
uv run pytest                            # 单元测试 + 集成测试
uv run python packaging/build_binary.py  # 构建当前平台单文件二进制
uv run python packaging/smoke_binary.py  # 对二进制做端到端冒烟测试
```

推送到 `main` 或提交 Pull Request 时，`.github/workflows/ci.yml` 会运行 `ruff` 检查与完整测试套件：Linux 覆盖 Python 3.10–3.13，Windows 覆盖 Python 3.10 与 3.13，macOS 覆盖 Intel（`macos-15-intel`）上的 Python 3.10 与 3.13。

测试覆盖：

- `tests/test_units.py`：端点解析、SOCKS5/HTTP 编解码、认证解析、中继帧解析
- `tests/test_forward.py`：本地端口转发（单规则、多规则、目标不可达）
- `tests/test_proxy_http.py`：HTTP GET/POST 转发、客户端 keep-alive 复用、Connection: close/close-delimited/截断响应处理、CONNECT 隧道、认证（407/200）、错误处理
- `tests/test_proxy_socks.py`：SOCKS5 无认证/认证、域名目标、失败应答、同端口自动识别
- `tests/test_relay.py`：远程转发单/多规则、令牌校验、无重连退出、服务端重启后自动重连
- `tests/test_relay_tls.py`：中继 TLS（令牌叠加 TLS、双向证书认证、无证书/不受信证书/主机名不匹配拒绝、明文客户端连 TLS 服务端失败、CLI 参数校验、TOML 配置）
- `tests/test_logging.py`：日志级别、`-v`/`-q`、日志文件、代理服务日志
- `tests/test_config.py`：TOML 配置文件、环境变量、命令行/环境变量/配置文件优先级、配置校验错误处理、`dump-config` 模板输出与示例文件一致性
- `tests/test_credentials.py`：PBKDF2 加盐哈希生成与校验、多用户凭据存储、HTTP/SOCKS5 多用户认证、中继服务端 token 哈希、`hash-secret` 命令
- `packaging/smoke_binary.py`：对 PyInstaller 构建产物执行版本 / 转发 / 代理 / 配置与环境变量 / 中继端到端冒烟测试

## 项目结构

```
src/twistunnel/
  cli.py              Click 命令行入口（forward / proxy / relay-server / relay-client / hash-secret / dump-config）
  config.py           TOML 配置文件加载、类型校验与 default_map 转换
  config_template.py  带注释的 TOML 配置模板（dump-config 输出内容）
  credentials.py      多用户凭据存储、PBKDF2 加盐哈希与校验缓存
  log.py              日志初始化、级别解析、Twisted 日志桥接
  endpoints.py        -L / -R 规则解析、host:port 解析、凭据校验
  stream.py           双向流桥接协议、目标连接、缓冲与连接关闭处理
  forward.py          本地端口转发
  proxy.py            SOCKS5 / HTTP 统一代理连接状态机
  socks.py            SOCKS5 报文解析与构造
  http_proxy.py       HTTP 代理请求/响应解析、认证、连接头改写与响应构造
  relay/
    protocol.py       中继二进制帧协议与流式解析器
    server.py         中继服务端
    client.py         中继客户端（注册、多路复用、重连）
    tls.py            中继 TLS 证书/私钥加载与服务端/客户端 TLS 上下文构建
examples/
  twistunnel.toml.example  带注释的配置文件示例（与 dump-config 输出一致）
packaging/
  entrypoint.py       PyInstaller 二进制入口
  build_binary.py     当前平台单文件二进制构建脚本（含 hidden imports、校验和）
  smoke_binary.py     二进制端到端冒烟测试
tests/                pytest 单元测试与端到端集成测试
.github/workflows/
  build-binaries.yml  Linux / Windows / macOS 三平台二进制构建与发布工作流
```

## 已知限制

- SOCKS5 仅支持 TCP CONNECT，不支持 UDP ASSOCIATE 与 BIND。
- HTTP 普通代理对上游仍是一请求一连接（`Connection: close`，无上游连接池）；客户端侧仅在 HTTP/1.1 无请求体且响应可定界时支持 keep-alive 复用，带请求体的请求与无法定界的响应在结束后关闭连接；不支持 HTTP pipelining。HTTPS 请使用 CONNECT。
- 中继协议默认不做加密，认证令牌以明文在自定义协议中传输；数据流与控制帧复用同一条 TCP 连接，启用 TLS（服务端 `--tls-cert/--tls-key`，客户端 `--tls`）后该连接全程加密，令牌与转发数据均不再明文传输；未启用 TLS 时仅建议在可信网络或有外层加密时使用。
- 每个流/连接在目标连接建立前的待发送缓冲上限为 1 MiB，超过会主动关闭连接以保护内存。
- PyInstaller 二进制未做操作系统级代码签名（Windows Authenticode / Apple notarization），分发时请按需自行签名。
