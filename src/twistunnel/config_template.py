"""带注释的 twistunnel TOML 配置模板。"""

# ruff: noqa: E501
CONFIG_TEMPLATE = """# twistunnel 配置文件示例 / 模板
#
# 使用方式:
#   twistunnel --config ./twistunnel.toml <forward|proxy|relay-server|relay-client>
#   twistunnel dump-config -o ./twistunnel.toml   # 重新生成此模板
#   或设置环境变量 TWISTUNNEL_CONFIG 指向本文件
#
# 优先级: 命令行参数 > 环境变量 > 配置文件 > 默认值
# 各配置段仅在其对应子命令启动时生效:
#   [log]          日志（全局）
#   [forward]      本地端口转发:   twistunnel ... forward
#   [proxy]        SOCKS5/HTTP 代理: twistunnel ... proxy
#   [relay-server] 中继服务端:     twistunnel ... relay-server
#   [relay-client] 中继客户端:     twistunnel ... relay-client
#
# 注意: 模板中的 change-me / change-me-token 仅为占位示例，请务必替换！
# 配置文件包含秘密时，请设置文件权限（POSIX: chmod 600），不要提交到版本库。

# ---------------------------------------------------------------------------
# 日志配置
# ---------------------------------------------------------------------------
[log]
# 日志级别: DEBUG / INFO / WARNING / ERROR / CRITICAL
level = "INFO"

# 同时写入日志文件（UTF-8）；支持 ~ 展开（如 ~/logs/twistunnel.log），相对路径相对于本配置文件所在目录
# 不配置则只输出到 stderr
# file = "twistunnel.log"

# 禁用控制台颜色
# no_color = true

# ---------------------------------------------------------------------------
# 本地端口转发 (twistunnel --config ... forward)
# ---------------------------------------------------------------------------
[forward]
# 规则格式: [BIND_HOST:]LISTEN_PORT:TARGET_HOST:TARGET_PORT
# BIND_HOST 默认为 127.0.0.1；可配置多条规则
local_forwards = [
    "127.0.0.1:8080:example.com:80",
]
# 连接目标超时（秒）
connect_timeout = 10.0

# ---------------------------------------------------------------------------
# SOCKS5 + HTTP 代理 (twistunnel --config ... proxy)
# ---------------------------------------------------------------------------
[proxy]
# 监听地址与端口（0 表示由系统分配随机端口）
host = "127.0.0.1"
port = 1080
# 协议: both（同端口自动识别 SOCKS5/HTTP）/ socks5 / http
protocol = "both"
# 连接目标超时（秒）
connect_timeout = 10.0

# 单用户认证（与下方 [proxy.users] 二选一；同时配置会报错）
# 也可用环境变量 TWISTUNNEL_PROXY_USERNAME / TWISTUNNEL_PROXY_PASSWORD 提供
username = "alice"
password = "change-me"
# 显式关闭认证（忽略环境变量和配置文件中的凭据）；命令行传 --no-auth 也可关闭
# no_auth = true

# 多用户认证示例（启用前请删除或注释上面的 username / password 两行）
# 密码推荐使用 PBKDF2 加盐哈希，生成命令: twistunnel hash-secret
# 下面示例哈希对应密码 change-me，请重新生成后替换:
# [proxy.users]
# alice = "pbkdf2_sha256$100000$S28162px8ArHr74/FcH5SQ==$m2bKDP9HVGUjXCb3oQ/croDTWoNIBNNxheZ1LfBRWWo="
# bob = "pbkdf2_sha256$100000$<salt>$<hash>"

# ---------------------------------------------------------------------------
# 远程端口转发中继服务端 (twistunnel --config ... relay-server)
# ---------------------------------------------------------------------------
[relay-server]
# 控制端口监听地址与端口（0 表示由系统分配随机端口）
host = "0.0.0.0"
port = 7000
# 客户端认证 token；也可用环境变量 TWISTUNNEL_TOKEN 提供
# 服务端可配置明文 token 或 PBKDF2 哈希（hash-secret 生成）；
# 配置哈希时，客户端仍必须使用原始 token；删除该行表示不启用 token 认证（不推荐）
token = "change-me-token"
# 客户端注册超时（秒，0 表示不限制）
handshake_timeout = 10.0
# TLS 控制连接（与命令行 --tls-cert / --tls-key 等效；必须成对配置）
# 路径为 PEM 文件，支持 ~ 展开（如 ~/certs/server-cert.pem），相对路径相对于本配置文件所在目录
# tls_cert = "server-cert.pem"
# tls_key = "server-key.pem"
# 可选: 要求并校验客户端证书（mTLS，可与 token 叠加；对应 --tls-client-ca）
# tls_client_ca = "ca.pem"

# ---------------------------------------------------------------------------
# 远程端口转发客户端 (twistunnel --config ... relay-client)
# ---------------------------------------------------------------------------
[relay-client]
# 中继服务端地址与控制端口
server_host = "127.0.0.1"
server_port = 7000
# 认证 token（必须是原始 token，不能使用服务端配置的哈希）
# 也可用环境变量 TWISTUNNEL_TOKEN 提供
token = "change-me-token"
# 远程转发规则格式: [BIND_HOST:]REMOTE_PORT:LOCAL_HOST:LOCAL_PORT
# BIND_HOST 是中继服务端上的监听地址，默认 127.0.0.1；可配置多条规则
remote_forwards = [
    "127.0.0.1:9000:127.0.0.1:22",
]
# 连接中继与本地目标的超时（秒）
connect_timeout = 10.0
# 控制连接断开后是否自动重连
reconnect = true
# 重连初始间隔（秒，指数退避至 30 秒）
reconnect_interval = 2.0
# TLS 客户端（服务端启用 TLS 时必须开启；对应 --tls）
# tls = true
# 受信任 CA 的 PEM 文件（自签证书可直接指定服务器证书本身）；支持 ~ 展开，相对路径相对于本配置文件所在目录；不配置则用系统信任库
# tls_ca = "ca.pem"
# 校验服务端证书的主机名并用作 SNI；默认取 server_host，连接 IP 而证书为域名时需指定
# tls_server_name = "relay.example.com"
# 双向 TLS 客户端证书与私钥（PEM 文件，成对配置）
# tls_client_cert = "client-cert.pem"
# tls_client_key = "client-key.pem"
"""

__all__ = ["CONFIG_TEMPLATE"]
