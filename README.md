# twistunnel

[English](README.md) · [简体中文](README.zh-CN.md) · [Changelog](CHANGELOG.md) · [Security Policy](SECURITY.md)

[![CI](https://github.com/BelicZo/twistunnel/actions/workflows/ci.yml/badge.svg)](https://github.com/BelicZo/twistunnel/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A Python Twisted-based network tunneling and proxy toolkit: local port forwarding, SOCKS5 + HTTP proxy, and remote port forwarding relay (ssh -R style).

## Features

- **Local port forwarding** (similar to `ssh -L`): multiple `-L` rules, IPv4/IPv6 support, and loopback-only (`127.0.0.1`) listening by default
- **SOCKS5 + HTTP proxy**: automatically detects SOCKS5 / HTTP on the same port (or restrict it with `--protocol`); supports HTTP CONNECT tunnels, plain HTTP forwarding, and client-side keep-alive connection reuse
- **Proxy authentication**: SOCKS5 username/password authentication (RFC 1929) and HTTP Basic proxy authentication (`Proxy-Authorization`), multiple users, PBKDF2 salted hashes, and an explicit `--no-auth` switch
- **Remote port forwarding** (similar to `ssh -R`): bundled `relay-server` and `relay-client`; one control connection multiplexes multiple data streams, with multiple `-R` rules, token authentication, automatic reconnection, and optional TLS encryption or mutual TLS (mTLS) for the control connection
- **Clear, leveled logging**: `DEBUG/INFO/WARNING/ERROR/CRITICAL`, `-v`/`-q`, log files, color control, and audit logs for successful and failed proxy/relay authentication
- **Configuration files and environment variables**: sensitive values such as passwords and tokens can come from environment variables or a TOML file, and can be stored as salted hashes instead of plaintext on the command line or in config files
- **Python 3.10+**, managed with `uv`, formatted and checked with `ruff`, and packaged as wheel / sdist
- **Standalone binaries**: PyInstaller builds single-file executables for Linux (x86_64 / arm64), Windows, and macOS, with GitHub Actions workflows for multi-platform builds, smoke tests, and release publishing

Have a question or suggestion? Please open an [issue](https://github.com/BelicZo/twistunnel/issues). For security vulnerabilities, follow the [Security Policy](SECURITY.md) and report them privately.

## Requirements

- Python >= 3.10
- [uv](https://docs.astral.sh/uv/)

Runtime dependencies: `twisted[tls]>=24.3.0` and `click>=8.1.7`; Python 3.10 additionally needs `tomli>=2.0` (Python 3.11+ uses the standard library `tomllib` to parse TOML). The core networking is built directly on Twisted's event-driven model (epoll by default on Linux, select on macOS / Windows), and forwarding and proxying are asynchronous streaming relays. `uv sync` also installs the development dependencies (`pytest`, `ruff`, `pyinstaller`).

## Quick start

```bash
# Create a virtual environment and install dependencies (including dev dependencies)
uv sync

# Show help
uv run twistunnel --help
uv run twistunnel proxy --help

# Alternatively, invoke the executable in the virtual environment directly
.venv/Scripts/twistunnel.exe --help   # Windows
.venv/bin/twistunnel --help           # Linux / macOS
```

The examples below use `uv run twistunnel` throughout.

## 1. Local port forwarding

Syntax: `-L [BIND_HOST:]LISTEN_PORT:TARGET_HOST:TARGET_PORT`; `BIND_HOST` defaults to `127.0.0.1`.

```bash
# Local 8080 -> remote example.com:80
uv run twistunnel forward -L 8080:example.com:80

# Multiple rules, with an explicit bind address
uv run twistunnel forward \
  -L 127.0.0.1:8080:example.com:80 \
  -L 0.0.0.0:2222:127.0.0.1:22

# Use brackets for IPv6 addresses
uv run twistunnel forward -L "[::1]:8080:[::1]:9000"
```

When a client disconnects or the target connection fails, the forwarded connection is closed and the event is logged. `--connect-timeout` controls how long connecting to the target may take (default: 10 seconds).

## 2. SOCKS5 + HTTP proxy

```bash
# Serve SOCKS5 and HTTP on the same port without authentication (logs a security warning)
uv run twistunnel proxy --port 1080 --no-auth

# SOCKS5 only, with username/password authentication
uv run twistunnel proxy --port 1080 --protocol socks5 -u alice -p s3cret

# HTTP proxy only, with authentication
uv run twistunnel proxy --port 8080 --protocol http --username alice --password s3cret

# Only specify the username: the password is prompted for interactively (no echo)
uv run twistunnel proxy --port 1080 --username alice

# Read the password from an environment variable (keeps it out of the command line / process list)
export TWISTUNNEL_PROXY_PASSWORD=s3cret          # PowerShell: $env:TWISTUNNEL_PROXY_PASSWORD = "s3cret"
uv run twistunnel proxy --port 1080 --username alice

# Load all settings from a TOML file (see "Configuration files and environment variables")
uv run twistunnel --config ./twistunnel.toml proxy
```

Supported protocols and behavior:

- **SOCKS5**: RFC 1928 CONNECT (IPv4 / domain / IPv6); authentication uses RFC 1929 username/password sub-negotiation. When authentication is enabled, only username/password is accepted; otherwise no-authentication is used. Commands such as BIND and UDP ASSOCIATE return `command not supported`.
- **HTTP proxy**: `CONNECT host:port` establishes a long-lived tunnel; plain HTTP requests (e.g. `GET http://host/path`) are rewritten to origin-form and forwarded to the target. When authentication is enabled, `Proxy-Authorization: Basic ...` is required; failures return `407` with `Proxy-Authenticate` and close the connection.
- **HTTP connection reuse**: for HTTP/1.1 requests without a body (no `Content-Length > 0` and no `Transfer-Encoding`) that do not ask for `Connection: close` / `Upgrade`, the proxy supports keep-alive on the same client TCP connection. Upstream traffic still uses one connection per request with `Connection: close`; the proxy rewrites the response `Connection` header to `keep-alive`. The client connection is reused after the complete response body described by `Content-Length` (or a bodyless response) has been received. If a response cannot be delimited (no `Content-Length`, not chunked, not a bodyless status), the response header is rewritten to `Connection: close` and the client connection closes after the response ends. Connections are also closed for requests with a body (POST, PUT, chunked request bodies, etc.), HTTP/1.0 requests, client-requested close, truncated upstream responses, or malformed responses. HTTP pipelining is not supported (the next request must wait for the current response).
- Authentication is enabled by `--username` + `--password` (from the command line, environment variables, or the config file). `--no-auth` explicitly disables authentication and ignores credentials from the environment/config; combining it with `--username`/`--password` on the command line is an error.
- Without credentials, authentication is disabled and a `WARNING` is logged at startup. Never expose an unauthenticated proxy to the public internet.

Client examples:

```bash
# HTTP proxy (authenticated)
curl -x http://alice:s3cret@127.0.0.1:8080 http://example.com/
curl -x http://alice:s3cret@127.0.0.1:8080 https://example.com/     # via CONNECT

# SOCKS5 (authenticated; socks5h lets the proxy resolve domain names)
curl -x socks5h://alice:s3cret@127.0.0.1:1080 https://example.com/
```

Other options: `--host` (default `127.0.0.1`), `--port` (default 1080, `0` picks a random port), `--protocol both|socks5|http`, and `--connect-timeout`.

## 3. Remote port forwarding (ssh -R style relay)

The relay server and client work together: the client connects to the relay server and registers remote listening ports. When an external user connects to a remote port on the relay, traffic is multiplexed over the control connection back to the client, which forwards it to the local target.

### Start the relay server

```bash
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 --token my-secret-token
```

- The control port defaults to `0.0.0.0:7000`; `--token` can also be supplied through the `TWISTUNNEL_TOKEN` environment variable.
- Without a token, a security warning is logged and any client is allowed to register.
- `--handshake-timeout` limits how long a client may take to register (default: 10 seconds, `0` disables the limit).
- `--tls-cert` + `--tls-key` enable TLS on the control port (both must be provided together). Adding `--tls-client-ca` requires clients to present a certificate signed by that CA, i.e. mutual TLS (mTLS), which can be combined with token authentication.

```bash
# Enable TLS (encryption + server certificate only)
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 --token my-secret-token \
  --tls-cert server-cert.pem --tls-key server-key.pem

# Enable mutual TLS (clients must hold a certificate signed by ca.pem; can be combined with a token)
uv run twistunnel relay-server --host 0.0.0.0 --port 7000 \
  --tls-cert server-cert.pem --tls-key server-key.pem --tls-client-ca ca.pem
```

For generating CA / server / client certificates and troubleshooting (verified `openssl` commands and common errors), see the [Relay TLS/mTLS guide](docs/relay-tls.md) (in Chinese).

### Start the forwarding client

Syntax: `-R [BIND_HOST:]REMOTE_PORT:LOCAL_HOST:LOCAL_PORT`; `BIND_HOST` is the address listened on by the relay server and defaults to `127.0.0.1` (consistent with `ssh -R`). Write `0.0.0.0` explicitly to expose it externally.

```bash
# Forward port 9000 on the relay to port 22 on this machine
uv run twistunnel relay-client \
  --server-host relay.example.com --server-port 7000 \
  --token my-secret-token \
  -R 0.0.0.0:9000:127.0.0.1:22

# Multiple rules
uv run twistunnel relay-client \
  --server-host 127.0.0.1 --server-port 7000 \
  -R 127.0.0.1:9000:127.0.0.1:8000 \
  -R 127.0.0.1:9001:127.0.0.1:8001
```

- The client reconnects automatically by default (exponential backoff up to 30 seconds; initial interval `--reconnect-interval`, default 2 seconds). Use `--no-reconnect` to disable it.
- Relay authentication failure, invalid registration parameters, and remote bind failures are fatal: the client exits with code `1`.
- Setting the remote port to `0` lets the relay allocate a random port; the actual bound port is logged by both the client and the relay.
- The relay protocol is a custom binary framing protocol (control frames + multiplexed data streams) and is not encrypted by default. When the server enables TLS, clients must connect with `--tls`.
- `--token` can come from the command line, the `TWISTUNNEL_TOKEN` environment variable, or the config file.

### Enable a TLS connection (when the server uses TLS)

```bash
uv run twistunnel relay-client \
  --server-host relay.example.com --server-port 7000 \
  --tls \
  --tls-ca ca.pem \
  --tls-server-name relay.example.com \
  --tls-client-cert client-cert.pem --tls-client-key client-key.pem \
  -R 0.0.0.0:9000:127.0.0.1:22
```

- `--tls` enables TLS and the client verifies the server certificate's hostname (`--tls-server-name`, default: `--server-host`; when connecting by IP, specify the domain name in the certificate).
- `--tls-ca` specifies the trusted CA PEM file (for a self-signed certificate, the server certificate itself may be used). Without it, the system trust store is used. For self-signed server certificates, include the domain or IP used by clients in the certificate SAN.
- `--tls-client-cert` + `--tls-client-key` (must be supplied together) provide the client certificate for the server's mutual TLS authentication.
- TLS handshake failures (untrusted certificate, hostname mismatch, missing client certificate, etc.) follow the normal reconnect logic; with `--no-reconnect`, the client exits with code `1`.

## Configuration files and environment variables

Export a fully commented configuration template first, then edit it as needed:

```bash
# Print to standard output
uv run twistunnel dump-config

# Write to a file (parent directories are created; use --force to overwrite an existing file)
uv run twistunnel dump-config -o ./twistunnel.toml
uv run twistunnel dump-config -o ./twistunnel.toml --force
```

An identical example is available in the repository: [`examples/twistunnel.toml.example`](examples/twistunnel.toml.example). The template documents every supported section and key. The `change-me` / `change-me-token` values are placeholders; replace them before use.

Passwords and relay tokens do not need to appear on the command line. Supported sources, in descending priority:

1. Explicit command-line options
2. Environment variables
3. TOML configuration file (`--config FILE` or the `TWISTUNNEL_CONFIG` environment variable)
4. Built-in defaults

### Environment variables

| Variable | Purpose | Corresponding option |
|---|---|---|
| `TWISTUNNEL_TOKEN` | Relay authentication token | `--token` for `relay-server` / `relay-client` |
| `TWISTUNNEL_PROXY_USERNAME` | Proxy username | `--username` for `proxy` |
| `TWISTUNNEL_PROXY_PASSWORD` | Proxy password | `--password` for `proxy` (the password is still prompted for if the username is omitted) |
| `TWISTUNNEL_CONFIG` | Path to the TOML configuration file | Global `--config` |

```bash
# Provide the token through an environment variable for the relay server/client (both sides use the same token)
export TWISTUNNEL_TOKEN=my-secret-token
uv run twistunnel relay-server --host 0.0.0.0 --port 7000
uv run twistunnel relay-client --server-host relay.example.com --server-port 7000 \
  -R 0.0.0.0:9000:127.0.0.1:22
```

### TOML configuration file

Load it with `--config` or `TWISTUNNEL_CONFIG`. Configuration only provides defaults for subcommand options; the command line and environment variables always take precedence. Example:

```toml
[log]
level = "INFO"
file = "twistunnel.log"    # supports ~ expansion; relative paths resolve against the config file's directory
no_color = true

[forward]
local_forwards = ["127.0.0.1:8080:example.com:80"]

[proxy]
host = "127.0.0.1"
port = 1080
protocol = "both"
connect_timeout = 10.0
# Single-user mode: username + password (do not combine with [proxy.users] below)
# username = "alice"
# password = "s3cret"

# Multi-user mode: username = password or hash (hashes generated by hash-secret are recommended)
[proxy.users]
alice = "pbkdf2_sha256$100000$<salt>$<hash>"
bob = "pbkdf2_sha256$100000$<salt>$<hash>"

[relay-server]
host = "0.0.0.0"
port = 7000
# The server may store a hash (clients still configure the original token)
# token = "pbkdf2_sha256$100000$<salt>$<hash>"
token = "my-secret-token"
handshake_timeout = 10.0
# Enable TLS on the control port (supports ~ expansion, e.g. ~/certs/server-cert.pem; relative paths resolve against the config file's directory)
tls_cert = "server-cert.pem"
tls_key = "server-key.pem"
# Optional: require client certificates (mutual TLS authentication)
# tls_client_ca = "ca.pem"

[relay-client]
server_host = "relay.example.com"
server_port = 7000
token = "my-secret-token"
remote_forwards = ["0.0.0.0:9000:127.0.0.1:22"]
connect_timeout = 10.0
reconnect = true
reconnect_interval = 2.0
# Enable TLS (supports ~ expansion; relative paths resolve against the config file's directory)
tls = true
tls_ca = "ca.pem"
tls_server_name = "relay.example.com"
# Provide these when the server requires client certificates
# tls_client_cert = "client-cert.pem"
# tls_client_key = "client-key.pem"
```

```bash
# Start with a config file (the [proxy] section supplies defaults for the proxy subcommand)
uv run twistunnel --config ./twistunnel.toml proxy

# Override the port from the command line and explicitly disable authentication (ignores configured credentials)
uv run twistunnel --config ./twistunnel.toml proxy --port 2080 --no-auth

# Alternatively, specify the config file through an environment variable
export TWISTUNNEL_CONFIG=/etc/twistunnel/twistunnel.toml
uv run twistunnel proxy
```

Configuration notes:

- Supported sections: `log`, `forward`, `proxy`, `relay-server`, `relay-client`; `[log]` supports `level`, `file`, `no_color`.
- Path options (`[log].file`, `tls_cert`, `tls_key`, `tls_client_ca`, `tls_ca`, `tls_client_cert`, `tls_client_key`) support `~` expansion (e.g. `~/certs/server-cert.pem`); relative paths resolve against the config file's directory.
- Keys may use underscores or hyphens (e.g. `server_host` / `server-host`); `local_forwards` / `remote_forwards` are string arrays; booleans use TOML `true`/`false`.
- Multi-user proxy credentials use `[proxy.users]` (`username = password or hash`) and cannot be combined with `username`/`password` in `[proxy]`. Command-line `--username`/`--password` or environment-variable credentials override the configured users table.
- `--no-auth` ignores proxy credentials from the environment and config file; it only errors when `--username`/`--password` are also given explicitly on the command line.
- Configuration validation errors report only the section/key name and expected type; configured values are never echoed.
- Security advice: do not commit real configuration files to version control; on POSIX give them mode `600`. On shared machines environment variables may also be readable by the same user or administrators; combine least privilege and access controls in production.

### Multi-user authentication and salted hashes

The proxy supports multiple username/password pairs. Proxy passwords and relay server tokens may be stored as plaintext (for compatibility) or as salted hashes.

Generate a hash:

```bash
# Interactive input (no echo, must be entered twice)
uv run twistunnel hash-secret

# Script-friendly: read one line from standard input (keeps plaintext off the command line)
printf '%s\n' 'my-secret-token' | uv run twistunnel hash-secret --stdin

# Custom iteration count (range 1000 ~ 10000000, default 100000)
uv run twistunnel hash-secret --iterations 600000
```

Hash format: `pbkdf2_sha256$<iterations>$<base64 salt>$<base64 hash>`. It uses PBKDF2-HMAC-SHA256 with an independent random 16-byte salt per password/token, 100000 iterations by default, and constant-time verification. Salt and parameters are stored with the hash, so no extra fields are needed; the same password produces a different hash every time. The format is a one-way hash and cannot recover the original password.

The default of 100000 iterations keeps the CPU cost of online proxy authentication low (PBKDF2 is deliberately slow; 600000 iterations can cost hundreds of milliseconds of CPU for each verification that misses the cache). Existing hashes verify using their own recorded iteration count and are unaffected by changes to the default; to lower the cost for existing users, regenerate and replace their hashes with the new default. Security tradeoff: OWASP recommends around 600000 iterations for offline password storage; if config leakage risk is high or users choose weak passwords, generate hashes with `--iterations 600000` (or higher) and combine with source restrictions, strong passwords, and TLS/VPN.

```toml
# Multi-user proxy (hashes recommended; plaintext is also accepted)
[proxy.users]
alice = "pbkdf2_sha256$100000$..."
bob = "pbkdf2_sha256$100000$..."

# Relay server: may store a token hash; clients still authenticate with the original token
[relay-server]
token = "pbkdf2_sha256$100000$..."
```

Notes and recommendations:

- **Store passwords/tokens as salted hashes, not reversible encryption**: the server only needs to verify them, not recover them. With reversible encryption the decryption key must live in the same environment, so it does not really protect against leakage.
- Proxy authentication is verified once per new connection (HTTP Basic sends credentials on every request), and PBKDF2 verification costs CPU. The implementation keeps a short-lived in-process cache of recently successful credentials (300 seconds / 128 entries); cache hits use a fast HMAC digest check instead of repeating PBKDF2. Adjust iteration counts for production as your security requirements dictate.
- Relay server token hashes are verified only once, when a client establishes the control connection and registers. **Clients must still configure the original token**; do not give a hash to `relay-client`.
- Proxy credential hashes can come from a config file. `--username`/`--password`/environment variables still accept plaintext, and also accept the hash format string (but the environment variables themselves still need protection).

## Logging

All logs are written to **stderr**. Format:

```
2026-12-24 22:32:45 INFO     twistunnel.proxy: proxy server listening on 127.0.0.1:1080 ...
```

Global options must come before the subcommand:

```bash
uv run twistunnel --log-level DEBUG proxy --port 1080 --no-auth
uv run twistunnel -v proxy --port 1080 --no-auth          # increase verbosity to DEBUG
uv run twistunnel -q proxy --port 1080 --no-auth          # decrease verbosity
uv run twistunnel --log-file twistunnel.log proxy --port 1080 --no-auth  # also write to a UTF-8 file
uv run twistunnel --no-color proxy --port 1080 --no-auth
# Logging defaults can also be placed in the [log] config section; CLI options take precedence
uv run twistunnel --config ./twistunnel.toml proxy
```

Levels: `DEBUG` (default `INFO`), `INFO`, `WARNING`, `ERROR`, `CRITICAL`. `-v`/`-q` may be repeated (bounded by `DEBUG` and `CRITICAL`). Twisted's own warnings/errors are bridged to the standard library logging module.

Proxy logs: at `INFO`, startup information and every proxy request (e.g. `HTTP GET host:port`, `SOCKS5 CONNECT host:port`) are logged. Client connection close traffic statistics (`closed (mode=..., recv=... sent=...)`) are at `DEBUG`; use `-v` or `--log-level DEBUG` to see them. If per-request logs are too noisy, use `-q` to raise the level to `WARNING`.

Authentication logs:

- **Success** (`INFO`):
  - Proxy: `SOCKS5 authentication succeeded for user 'alice'`; `HTTP proxy authentication succeeded for user 'alice'`. SOCKS5 authenticates once per client connection. The HTTP proxy logs the first successful authentication for a given user on a keep-alive connection only once to avoid log spam; switching users on the same connection is logged again.
  - Relay server: `relay client <addr>: token authentication succeeded` (logged after successful registration when a token is configured); `relay client <addr>: TLS client certificate authentication succeeded (CN=...)` (logged when mutual TLS is enabled; subject is sanitized).
- **Failure** (`WARNING`): logs client address, protocol, and failure reason / attempted username (e.g. authentication failure, missing/malformed `Proxy-Authorization`, client offering no acceptable SOCKS5 authentication method, relay token mismatch).
- Logs **never contain passwords, password hashes, or tokens**. Usernames are stripped of non-printable characters and truncated (at most 64 characters) before logging to prevent log injection.

## Python packaging (wheel / sdist)

```bash
# Build wheel and source distribution into dist/
uv build

# Install a build artifact (example; adjust to the actual file name)
uv pip install dist/twistunnel-0.1.0-py3-none-any.whl

# Verify
twistunnel --version
```

Build configuration lives in `pyproject.toml`: the backend is `hatchling`, the entry point is `twistunnel = "twistunnel.cli:main"`, the wheel contains only `src/twistunnel`, and the sdist additionally includes tests, docs, packaging scripts, and CI workflows.

## Standalone binaries (Windows / Linux / macOS)

PyInstaller `--onefile` bundles a single executable with an embedded Python interpreter and dependencies; target machines do not need Python installed. PyInstaller cannot cross-compile, so Linux, Windows, and macOS binaries are built on their respective systems.

### Local build (current platform)

```bash
uv sync                                        # install dependencies (including pyinstaller)
uv run python packaging/build_binary.py        # build the current platform's binary into dist/bin/
uv run python packaging/smoke_binary.py        # end-to-end smoke test against the built binary
```

Artifact naming: `twistunnel-<version>-<platform>-<arch>[.exe]`, accompanied by a `.sha256` checksum file. Examples:

- `dist/bin/twistunnel-0.1.0-windows-x86_64.exe`
- `dist/bin/twistunnel-0.1.0-linux-x86_64`
- `dist/bin/twistunnel-0.1.0-linux-arm64`
- `dist/bin/twistunnel-0.1.0-macos-arm64`

`packaging/build_binary.py`:

- uses `packaging/entrypoint.py` as the binary entry point (`twistunnel.cli:main`)
- adds Twisted's dynamically imported reactors as hidden imports per platform (Linux: `epollreactor` / `pollreactor` / `selectreactor`; Windows / macOS: `selectreactor`) and copies Twisted package metadata
- produces a `--onefile --console` binary and writes its `SHA256`

`packaging/smoke_binary.py` actually executes the artifact and verifies: `--version`, local forwarding, authenticated SOCKS5 + HTTP proxy (including plain HTTP keep-alive reuse and CONNECT to domain targets), TOML config loading (hashed multi-user credentials and logging), passwords/tokens from environment variables, and relay-server + relay-client remote forwarding. You can pass a path: `uv run python packaging/smoke_binary.py dist/bin/<binary>`.

### Automated multi-platform builds in CI

The repository includes the GitHub Actions workflow `.github/workflows/build-binaries.yml`:

- Triggers: `workflow_dispatch` manually, or pushing a `v*` tag (e.g. `git tag v0.1.0 && git push origin v0.1.0`)
- Matrix:
  - Linux x86_64: `ubuntu-22.04` host + `quay.io/pypa/manylinux2014_x86_64:2026.12.26-1` container
  - Linux arm64: native `ubuntu-24.04-arm` host + `quay.io/pypa/manylinux2014_aarch64:2026.12.26-1` container
  - Windows x86_64: `windows-latest`
  - macOS arm64: `macos-latest`
- Every platform first runs on the host: install Python 3.10 → `uv sync --locked` → `pytest` → `ruff` lint/format checks
- Linux then builds inside the pinned manylinux2014 container (CentOS 7, glibc 2.17 baseline) using uv's managed portable CPython 3.10 (which ships a shared `libpython`; the image's built-in static CPython cannot be used by PyInstaller), installing dependencies from `uv.lock` and running both `build_binary.py` and `smoke_binary.py` there so the artifact and its smoke test both execute on the minimum glibc baseline; Windows / macOS build and smoke test directly on the host
- Each platform uploads an artifact: `twistunnel-linux-x86_64`, `twistunnel-linux-arm64`, `twistunnel-windows-x86_64`, `twistunnel-macos-arm64`
- Pushing a `v*` tag runs an additional release job that collects all binaries and `.sha256` files into a GitHub Release

```bash
# Manual trigger (requires GitHub CLI)
gh workflow run build-binaries.yml

# Or publish by tag
git tag v0.1.0
git push origin v0.1.0
```

### Running and verifying

- **Linux**: `chmod +x dist/bin/twistunnel-*-linux-*` and run. `x86_64` and `arm64` (`aarch64`) builds are provided; the workflow builds them with Python 3.10 inside manylinux2014 containers, so they require **glibc 2.17 or newer** (64-bit glibc distributions such as CentOS/RHEL 7+, Debian 8+, Ubuntu 14.04+) and no longer depend on Ubuntu 22.04's glibc 2.35. musl distributions such as Alpine are not supported.
- **Windows**: run the `.exe` directly. The one-file executable extracts to a temporary directory on first launch, so a slightly slower startup is normal. Binaries are not code-signed and SmartScreen may warn; choose "Run anyway" if you trust the source.
- **macOS**: binaries are not signed or notarized by an Apple Developer, so Gatekeeper may block them. Run `xattr -dr com.apple.quarantine dist/bin/twistunnel-*-macos-*` or right-click → Open. Architecture depends on the build runner (Apple Silicon runners produce `arm64`, Intel runners `x86_64`); add the appropriate runners to the workflow if you need both.
- **Checksums**: on Linux/macOS use `sha256sum -c twistunnel-*.sha256`; on Windows compare `Get-FileHash .\twistunnel-*.exe -Algorithm SHA256` with the `.sha256` file.

## Development and testing

```bash
uv sync                                  # create .venv and install runtime + dev dependencies
uv run ruff format src tests packaging   # format
uv run ruff check src tests packaging    # lint
uv run pytest                            # unit + integration tests
uv run python packaging/build_binary.py  # build a single-file binary for this platform
uv run python packaging/smoke_binary.py  # end-to-end smoke test for the binary
```

Pushing to `main` or opening a pull request triggers `.github/workflows/ci.yml`, which runs `ruff` checks and the full test suite: Linux covers Python 3.10–3.13, Windows covers Python 3.10 and 3.13, and macOS covers Python 3.10 and 3.13 on Intel runners (`macos-15-intel`).

Test coverage:

- `tests/test_units.py`: endpoint parsing, SOCKS5/HTTP codecs, authentication parsing, relay frame parsing
- `tests/test_forward.py`: local port forwarding (single/multiple rules, unreachable targets)
- `tests/test_proxy_http.py`: HTTP GET/POST forwarding, client keep-alive reuse, `Connection: close` / close-delimited / truncated responses, CONNECT tunnels, authentication (407/200), error handling
- `tests/test_proxy_socks.py`: SOCKS5 with/without authentication, domain targets, failure replies, auto-detection on a shared port
- `tests/test_relay.py`: remote forwarding with single/multiple rules, token checks, exit without reconnect, automatic reconnect after a server restart
- `tests/test_relay_tls.py`: relay TLS (token over TLS, mutual certificate authentication, rejection of missing/untrusted/mismatched certificates, plaintext client against a TLS server, CLI validation, TOML config)
- `tests/test_logging.py`: log levels, `-v`/`-q`, log files, proxy service logs
- `tests/test_config.py`: TOML config, environment variables, CLI/env/config precedence, config validation errors, `dump-config` template output and consistency with the example file
- `tests/test_credentials.py`: PBKDF2 salted hash generation/verification, multi-user credential store, HTTP/SOCKS5 multi-user auth, relay server token hashes, `hash-secret` command
- `tests/test_version.py`: runtime version matches `pyproject.toml`
- `packaging/smoke_binary.py`: end-to-end smoke tests of the PyInstaller artifact (version / forwarding / proxy / config and environment variables / relay)

## Project layout

```
src/twistunnel/
  cli.py              Click CLI entry point (forward / proxy / relay-server / relay-client / hash-secret / dump-config)
  config.py           TOML loading, type validation, default_map conversion
  config_template.py  Commented TOML config template (dump-config output)
  credentials.py      Multi-user credential store, PBKDF2 salted hashes, verification cache
  log.py              Logging setup, level parsing, Twisted log bridging
  endpoints.py        -L / -R rule parsing, host:port parsing, credential validation
  stream.py           Bidirectional stream bridge, target connections, buffering, close handling
  forward.py          Local port forwarding
  proxy.py            SOCKS5 / HTTP unified proxy connection state machine
  socks.py            SOCKS5 message parsing and construction
  http_proxy.py       HTTP proxy request/response parsing, auth, header rewriting, response building
  relay/
    protocol.py       Relay binary framing and streaming parser
    server.py         Relay server
    client.py         Relay client (registration, multiplexing, reconnect)
    tls.py            Relay TLS certificate/key loading and TLS context construction
docs/
  relay-tls.md        Relay TLS/mTLS guide (Chinese)
examples/
  twistunnel.toml.example  Commented config example (identical to dump-config output)
packaging/
  entrypoint.py       PyInstaller entry point
  build_binary.py     Single-file binary builder for the current platform (hidden imports, checksum)
  smoke_binary.py     End-to-end binary smoke tests
tests/                pytest unit and end-to-end integration tests
.github/
  workflows/
    ci.yml            Lint/format/test matrix for pushes and pull requests
    build-binaries.yml  Three-platform binary build and release workflow
  ISSUE_TEMPLATE/     GitHub issue forms
  PULL_REQUEST_TEMPLATE.md
```

## Known limitations

- SOCKS5 supports only TCP CONNECT; UDP ASSOCIATE and BIND are not supported.
- Plain HTTP proxying uses one upstream connection per request (`Connection: close`, no upstream pool). Client-side keep-alive is supported only for HTTP/1.1 requests without a body whose responses can be delimited; requests with bodies and undelimited responses close the connection afterward. HTTP pipelining is unsupported. Use CONNECT for HTTPS.
- The relay protocol is unencrypted by default and the authentication token travels in plaintext inside the custom protocol. Data streams and control frames share the same TCP connection; with TLS enabled (server `--tls-cert/--tls-key`, client `--tls`) the whole connection is encrypted, including the token and forwarded data. Without TLS, use it only on trusted networks or behind an outer encrypted layer.
- Each stream/connection may buffer up to 1 MiB before the target connection is established; exceeding the limit closes the connection to protect memory.
- PyInstaller binaries are not code-signed at the OS level (Windows Authenticode / Apple notarization). Sign them yourself if your distribution requires it.

## License

[MIT](LICENSE) © twistunnel contributors
