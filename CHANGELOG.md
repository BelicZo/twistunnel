# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Linux release binaries are now built inside pinned manylinux2014 containers with uv-managed portable CPython 3.10, lowering the glibc requirement from Ubuntu 22.04's 2.35 to the manylinux2014 baseline of 2.17 so older distributions do not fail with `version 'GLIBC_2.33' not found`.
- Added a native Linux `arm64` (`aarch64`) binary to the binary build and release workflow alongside Linux `x86_64`.

## [0.1.0] - 2026-12-25

Initial public release.

### Added

- Local port forwarding (`forward -L`) with multiple rules and IPv4/IPv6 support.
- Unified SOCKS5 + HTTP proxy with protocol selection, HTTP CONNECT tunnels, plain HTTP forwarding, and client-side keep-alive reuse.
- Proxy authentication: SOCKS5 username/password (RFC 1929), HTTP Basic proxy authentication, multiple users, and PBKDF2-HMAC-SHA256 salted credential hashes with an in-process verification cache.
- Remote port forwarding relay (`relay-server` / `relay-client`): multiplexed streams over one control connection, multiple `-R` rules, token authentication (plaintext or hashed on the server), automatic reconnect, and optional TLS / mutual TLS for the control connection.
- TOML configuration files, environment-variable secrets, `--config` / `TWISTUNNEL_CONFIG`, `dump-config` template generation, and `hash-secret`.
- Structured logging to stderr with levels, `-v`/`-q`, log files, color control, Twisted log bridging, and authentication audit logs that do not record secrets.
- Packaging as wheel / sdist with Hatchling, plus PyInstaller single-file binaries for Linux, Windows, and macOS with SHA-256 checksums and end-to-end smoke tests.
- GitHub Actions workflows: cross-platform lint/format/test CI, and tag-triggered three-platform binary builds with automated GitHub Release publishing.
- Documentation: Chinese and English READMEs, relay TLS/mTLS guide, configuration example, security policy, changelog, issue forms, and pull request template.

[Unreleased]: https://github.com/BelicZo/twistunnel/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/BelicZo/twistunnel/releases/tag/v0.1.0
