# 中继 TLS / mTLS 使用指南

本文档整理 relay 中继控制连接的 TLS 能力说明：功能实现、证书生成、认证模式组合、配置项详解、常见错误与安全权衡。依赖 `twisted[tls]`，实现在 `src/twistunnel/relay/tls.py`、`relay/server.py`、`relay/client.py`。

## 1. 功能概述

- `relay-server` 用 `--tls-cert` / `--tls-key` 为控制端口启用 TLS（`listenSSL`）。
- 再加 `--tls-client-ca` 即开启 **mTLS（双向 TLS 证书认证）**：客户端必须提供由该 CA 签发的证书，验证在 TLS 握手层完成，可与 token 叠加。
- `relay-client` 用 `--tls` 连接（`connectSSL` + `optionsForClientTLS`），支持自定义信任根、主机名校验与客户端证书。
- **完全向后兼容**：不配置任何 TLS 选项时保持原有纯 token / 明文模式，行为不变。

认证分层：

```
连接建立 → ① TLS 握手（--tls-client-ca 时验证客户端证书）
        → ② REGISTER 帧 token 校验（配置了 token 时）
```

叠加时两关都要过。

## 2. 认证模式组合矩阵（服务端视角）

| token | TLS/mTLS | 效果 |
|---|---|---|
| ✅ | ❌ | 原有模式：token 认证，明文传输 |
| ❌ | 仅 TLS | 只加密不认证，日志警告 anyone 可注册 |
| ✅ | TLS | 加密 + token 认证（token 不再明文传输） |
| ❌ | mTLS | 证书即认证（`--tls-client-ca` 验证客户端证书） |
| ✅ | mTLS | 双重认证：证书 + token 都要通过 |

token 与 TLS **不冲突**，独立分层、可任意组合。mTLS 无 token 时服务端不再打 "running without token authentication" 警告（证书本身就是认证手段）。

## 3. 证书生成（openssl）

> 以下命令已在 OpenSSL 1.1.1 环境实测通过（含 mTLS 冒烟）。核心原则：**CA 自签用自包含 `-config`**，扩展只声明一次，不依赖系统 `openssl.cnf`，任何环境下产物一致。
>
> 示例中的组织名、域名和 IP 均为占位值（`example.com` 与 `203.0.113.0/24` 为文档专用），请替换为实际环境信息。

### 3.1 完整生成流程

```bash
# ---------------------------------------------------------------------------
# 0) CA 自签配置（自包含，扩展只出现一次；每个环境通用，不叠加系统默认）
# ---------------------------------------------------------------------------
cat > openssl-relay.cnf <<'EOF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no
[dn]
C = CN
ST = JiangSu
L = SuZhou
O = Example Org
OU = Example Unit
CN = ca.example.com
[v3_ca]
basicConstraints = critical, CA:TRUE
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always, issuer
EOF

# 1) CA 私钥 + 自签 CA 证书（注意：不带 -addext，见 3.2 坑 3）
openssl genrsa -out ca-key.pem 4096
openssl req -new -x509 -days 3650 -key ca-key.pem -out ca.pem \
  -config openssl-relay.cnf

# 2) 服务器证书（SAN 必须包含客户端连接时校验的域名/IP）
openssl genrsa -out server-key.pem 2048
openssl req -new -key server-key.pem -out server.csr \
  -subj "/C=CN/ST=JiangSu/L=SuZhou/O=Example Org/OU=Example Unit/CN=server.example.com"
cat > server-ext.cnf <<'EOF'
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:relay.example.com, IP:127.0.0.1, IP:203.0.113.10, IP:203.0.113.11
EOF
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial \
  -days 825 -extfile server-ext.cnf -out server-cert.pem

# 3) 客户端证书（仅 mTLS 需要；每个客户端单独签一张，CN 唯一便于日志区分与吊销）
openssl genrsa -out client-key.pem 2048
openssl req -new -key client-key.pem -out client.csr \
  -subj "/C=CN/ST=JiangSu/L=SuZhou/O=Example Org/OU=Example Unit/CN=client1"
cat > client-ext.cnf <<'EOF'
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = clientAuth
EOF
openssl x509 -req -in client.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial \
  -days 365 -extfile client-ext.cnf -out client-cert.pem

# 4) 签发后必做验证（不通过就别部署）
openssl verify -CAfile ca.pem server-cert.pem client-cert.pem     # 必须两行都 OK
openssl x509 -in ca.pem -noout -text | grep -c 'CA:TRUE'          # 必须输出 1
openssl x509 -in server-cert.pem -noout -text \
  | grep -A1 'Subject Alternative Name'                           # 确认 SAN 无遗漏
```

要点：

- **CA 自签一律走自包含 `-config`**，把扩展集中声明一次。绝不用 `-addext` 给自签 CA 加 `basicConstraints`（会在多数系统上与默认 `v3_ca` 段叠加，见 3.2 坑 3）。
- 叶子证书用 `x509 -req -extfile` 提供扩展（`x509` 子命令没有默认扩展来源，不会叠加），`basicConstraints = CA:FALSE` 明确声明非 CA。
- 服务器证书 `subjectAltName` 必须覆盖客户端实际连接用的域名/IP；客户端证书无需 SAN（身份靠 CN 区分）。

SAN 多 IP / 多域名写法：`subjectAltName` 内用逗号并列多个条目，**每个条目必须带类型前缀**，DNS 与 IP 可混写：

```
subjectAltName=DNS:relay.example.com,IP:127.0.0.1,IP:203.0.113.10,IP:203.0.113.11
```

客户端 `--tls-server-name` 只需填其中**一个**条目（连接时实际使用的域名或 IP），匹配证书 SAN 中任意一项即通过。

### 3.2 两个常见报错

**报错 1**：`v2i_GENERAL_NAME_ex:missing value`

```
...value=DNS:relay.example.com,IP:127.0.0.1,IP:203.0.113.10,203.0.113.11
```

原因：最后一个 IP 漏写 `IP:` 前缀，被当成无类型裸条目。修正为 `IP:203.0.113.11`。

**报错 2**：`x509: Unrecognized flag addext`

原因：`-addext` 是 `openssl req` 子命令的选项，`openssl x509` 不支持。`x509` 签发只能用 `-extfile`（或 `-extensions`）。

| 子命令 | 可用的扩展参数 |
|---|---|
| `openssl req -x509`（自签）/ `req -new` | `-addext "..."` |
| `openssl x509 -req`（CA 签发） | `-extfile <file>` |

**坑 3（隐蔽、已实际踩过）：`-addext` 与系统默认扩展叠加，产出重复 `basicConstraints` 的畸形 CA**

```
openssl req -new -x509 -key ca.key -subj '/CN=...' -addext "basicConstraints=critical,CA:TRUE" -out ca.pem
```

多数发行版的 `/etc/ssl/openssl.cnf` 里 `[req] x509_extensions = v3_ca` 默认生效（含 `CA:TRUE` + SKI + AKI），`req -x509` 自签时会自动套用；再 `-addext` 同名扩展就**追加**而非替换，得到含两张 `basicConstraints` 的畸形 CA 证书。

危害极隐蔽：

- `openssl verify -CAfile ca.pem server-cert.pem` 报 `error 20 at 0 depth lookup: unable to get local issuer certificate`（ca.pem 明明就是签发者）
- mTLS 服务端对**所有**客户端发 `unknown_ca` alert 拒绝：现象是 TLS 握手看似完成、服务端日志只有 `connected → disconnected (unregistered, recv=0 sent=0 bytes)` 反复重连，客户端侧 token 一关都没到——与"token 错误"的表现完全不同
- 叶子证书签名本身完全正常（用公钥可验签），只有链验证会挂

检测与修复：

```bash
# 检测：输出 > 1 即中招
openssl x509 -in ca.pem -noout -text | grep -c 'CA:TRUE'

# 修复：用原 CA 私钥重新自签（公钥不变，所有叶子证书无需重签）
openssl req -new -x509 -key ca-key.pem -subj '/CN=ca.example.com' -days 3650 -out ca.pem  # 不带 -addext
openssl verify -CAfile ca.pem server-cert.pem client-cert.pem                            # 确认 OK
```

注意：`openssl x509 -in ca.pem -signkey ca-key.pem -extfile ...` **不能**用来清理——`-signkey` 会原样继承旧证书的全部扩展再叠加 `-extfile`，越修越重复。预防方法只有一个：CA 自签走 3.1 的自包含 `-config`。

### 3.3 各文件的用途与去向

| 文件 | 是什么 | 保密性 | 部署位置 |
|---|---|---|---|
| `ca.key` / `ca-key.pem` | CA 私钥（签发用） | **最高机密** | 只留在签发机，不部署到任何服务器/客户端 |
| `ca.cert` / `ca.pem` | CA 证书（信任根） | 公开可分发 | 服务端 `--tls-client-ca`、客户端 `--tls-ca` |
| `server.key` / `server-key.pem` | 服务器私钥 | 机密 | 与 relay-server 同机 → `--tls-key` |
| `server.cert` / `server-cert.pem` | 服务器证书 | 公开 | relay-server → `--tls-cert` |
| `server.csr` / `client.csr` | 签名请求（中间产物） | — | 已签完，可删 |
| `client.key` / `client-key.pem` | 客户端私钥 | 机密 | relay-client 机器 → `--tls-client-key` |
| `client.cert` / `client-cert.pem` | 客户端证书 | 公开 | relay-client → `--tls-client-cert`（仅 mTLS 需要） |

新客户端入网：只需 CA 私钥 + CA 证书再执行一遍 client 的三步（genrsa / req / x509），现有部署不用动。

## 4. relay-client TLS 配置项详解

| 选项 | 作用 | 什么时候需要 |
|---|---|---|
| `--tls` | 启用 TLS 连接的总开关 | 服务端启用 TLS 时**必须** |
| `--tls-ca` | 指定信任根，用于验证服务器证书 | 自签/私有 CA 时**必须**；正规 CA（如 Let's Encrypt）签发的证书可省略（走系统信任库） |
| `--tls-server-name` | 证书主机名校验名称 | `--server-host` 是 IP 而证书 SAN 只有域名时需要；域名直连时可省略（默认取 `--server-host`） |
| `--tls-client-cert` | 客户端证书（客户端身份） | 服务端启用 mTLS（`--tls-client-ca`）时必须 |
| `--tls-client-key` | 客户端私钥 | 与 `--tls-client-cert` **成对出现**，缺一不可 |

CLI 守护校验：未指定 `--tls` 时给出任一 `--tls-*` 参数报错；cert 与 key 不成对报错。

## 5. 部署示例

### 5.1 mTLS + token（双重认证）

```bash
# 服务端（不需要 client-*.pem）
twistunnel relay-server --host 0.0.0.0 --port 7000 \
  --tls-cert server-cert.pem --tls-key server-key.pem --tls-client-ca ca.pem \
  --token my-secret-token

# 客户端
twistunnel relay-client \
  --server-host 203.0.113.10 --server-port 7000 \
  --tls \
  --tls-ca ca.pem \
  --tls-server-name relay.example.com \
  --tls-client-cert client-cert.pem \
  --tls-client-key client-key.pem \
  --token my-secret-token \
  -R 0.0.0.0:9000:127.0.0.1:22
```

### 5.2 TLS + token（不使用 mTLS 的最小配置）

```bash
# 服务端：去掉 --tls-client-ca
twistunnel relay-server --tls-cert server-cert.pem --tls-key server-key.pem --token my-secret-token

# 客户端：去掉 --tls-client-cert/--tls-client-key
twistunnel relay-client \
  --tls --tls-ca ca.pem --token my-secret-token \
  [--tls-server-name relay.example.com]   # 用 IP 连且证书 SAN 只有域名时才需要
```

不使用 mTLS 时传输**仍然是加密的**：TLS 握手成功后，该 TCP 连接上所有流量都加密——包括 token 与转发数据（relay 数据流与控制帧复用同一条连接，不存在明文部分）。

服务端准入逻辑：TLS 层不认识客户端是谁（任何客户端都能完成握手），能否注册转发由第二层决定——配了 token 则无 token 者注册被拒（`auth_failed`）；既无 token 也无 mTLS 则任何人都能注册（启动时有 WARNING 日志）。

### 5.3 TOML 配置文件方式

```toml
[relay-server]
host = "0.0.0.0"
port = 7000
token = "my-secret-token"
tls_cert = "server-cert.pem"     # 支持 ~ 展开（如 ~/certs/server-cert.pem）；相对路径相对于配置文件所在目录
tls_key = "server-key.pem"
# tls_client_ca = "ca.pem"       # 可选：启用 mTLS

[relay-client]
server_host = "relay.example.com"
server_port = 7000
token = "my-secret-token"
remote_forwards = ["0.0.0.0:9000:127.0.0.1:22"]
tls = true
tls_ca = "ca.pem"
tls_server_name = "relay.example.com"
# tls_client_cert = "client-cert.pem"
# tls_client_key = "client-key.pem"
```

## 6. SAN 与主机名校验（重要）

twistunnel 客户端的主机名校验由 twisted `optionsForClientTLS` + service-identity 完成：

- **只匹配证书的 `subjectAltName`（DNS / IP），不回退到 CN**（RFC 6125 已废弃 CN 回退，service-identity 遵循）。
- 校验是**强制的、无法关闭**（没有 insecure-skip-verify 选项）。
- 证书一个 SAN 都没有时，`verify_service_identity` 找不到任何可匹配 pattern，直接 `VerificationError` → 握手失败；`--tls-server-name` 填 CN 值也无效，因为 CN 根本不参与匹配。
- 服务器证书只写 CN 不写 SAN 的老式证书在本项目客户端侧**无法使用**，必须补 SAN 重签（CA 与客户端证书不用动）。

自签服务器证书建议在 SAN 中同时包含：客户端连接所用的域名 + 所有直连 IP。

## 7. 证书过期

证书有效期在 **TLS 握手阶段**由 OpenSSL 链验证强制检查，过期即握手失败，到不了 token 认证：

- 服务器证书过期 → 客户端握手报 `certificate has expired`，连接失败并进入重连循环（日志表现为 `connection to relay server ... lost`）。
- 客户端证书过期（mTLS）→ 服务端在握手中直接拒绝该客户端。
- CA 证书过期 → 链上任一证书过期都算验证失败，包括根 CA。
- **已在运行的连接不受影响**：有效期只在握手时检查，存量连接继续工作，断线重连才会失败。
- token 本身不受影响（与证书无关），但 TLS 层先拒绝，效果等同于整体认证失败。

运维建议：监控证书到期时间（`openssl x509 -noout -enddate -in server-cert.pem`），服务器证书过期前重签即可，CA 与客户端证书不必动。

## 8. 安全权衡：TLS+token vs mTLS

### 8.1 token 与 mTLS 不冲突且可叠加（见第 2 节矩阵）

### 8.2 泄露面对比

| 对比项 | TLS + token | TLS + mTLS |
|---|---|---|
| 客户端凭据 | 共享秘密，要过网络（在 REGISTER 帧里） | 私钥，从不上网络 |
| 泄露后果 | token 一旦泄露，任何人都能冒充（所有客户端同一个 token 时） | 某客户端私钥泄露只影响它自己 |
| 区分客户端 | 不能（同一 token 无法区分来源） | 每客户端一张证书，CN 可区分 |
| 吊销/换发 | 只能全员换 token | 只重签单个客户端证书 |
| 拒绝层次 | 到注册帧才拒（消耗一次 PBKDF2 校验 CPU） | 握手层直接拒，协议层都到不了 |

一句话：token 是"知道秘密就能进"（秘密会流动：写配置、传网络、可截图复制），mTLS 是"持有私钥才能进"（私钥锁在文件权限里且从不上网络）。

### 8.3 关于 ca.pem

两种模式客户端都需要 `ca.pem`，但 **`ca.pem` 不是秘密**：它只是信任根（公钥证书），相当于把浏览器"内置的根证书列表"换成自己的一张。任何人拿到它也只能验证服务器身份——冒充不了服务器（没有 CA 私钥签不了证书），冒充不了客户端（mTLS 身份靠 `client-key.pem`）。可以随意拷贝、入库。

两种模式下客户端真正需要保密的东西：

| 模式 | 需要保密 | 无需保密 |
|---|---|---|
| TLS + token | `token` | `ca.pem` |
| TLS + mTLS | `client-key.pem` | `ca.pem`、`client-cert.pem` |

mTLS 并没有省掉 `ca.pem`，只是把"要保护的 token"换成"要保护的私钥"。

### 8.4 选型建议

- **TLS + token 够用**：客户端数量少、信任所有持 token 者、内部可控网络（个人/小团队最常见）。
- **mTLS 更值**：多客户端来自不同人/团队（日志记录证书 CN 可区分来源）、需要单独吊销某一家、token 泄露风险高（会出现在配置/环境变量/脚本/代码仓库）。

## 9. 故障排查速查

| 现象 | 原因 |
|---|---|
| 客户端 `failed to connect to relay server ... lost` 反复重连 | TLS 握手失败：证书过期 / 不受信 / 主机名不匹配 / mTLS 缺客户端证书 |
| 明文客户端连 TLS 服务端：连接建立后立刻断开 | 服务端 TLS 握手解析明文 REGISTER 失败，断开连接 |
| `--tls-server-name` 填了 CN 值仍失败 | CN 不参与校验，只匹配 SAN |
| 握手成功但注册被拒 `auth_failed` | token 错误（TLS 层已通过，卡在应用层认证） |
| 配置了 mTLS 的服务端日志无证书认证成功记录 | 握手没过（客户端证书缺失/不受信），连协议层都没到 |
| 握手成功但立刻断开、反复重连，服务端日志 `disconnected (unregistered, recv=0 sent=0)` 且客户端连 `auth_failed` 都没收到 | CA 证书畸形（重复 `basicConstraints`，见 3.2 坑 3）：链验证失败，服务端 mTLS 发 `unknown_ca` 拒绝一切客户端 |

## 10. 实现备注

- 证书加载在 `src/twistunnel/relay/tls.py`：`ssl.KeyPair.load` 默认按 DER 解析，PEM 必须显式传 `crypto.FILETYPE_PEM`；加载失败给出中文友好提示且不回显文件内容。
- 服务端 mTLS：`ssl.CertificateOptions(verify=True, requireCertificate=True, caCerts=[...])`；认证成功记录含证书 subject 的 INFO 日志（经 `safe_log_text` 过滤，不违反"认证日志不记录秘密"约束）。
- TLS 握手失败走 `connectionLost` 而非 `clientConnectionFailed`（表现为 "connection to relay server ... lost"），复用既有重连逻辑；`--no-reconnect` 时以退出码 1 退出。
- 测试：`tests/test_relay_tls.py`（11 个用例：TLS+token、mTLS 成功、无证书/不受信证书/主机名不匹配被拒、明文客户端连 TLS 端口失败、CLI 参数校验、TOML 配置加载）。
