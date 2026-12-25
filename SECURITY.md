# Security Policy

## Supported Versions

Security fixes are provided for the latest released version.

| Version | Supported |
|---|---|
| 0.1.x | :white_check_mark: |

## Reporting a Vulnerability

Please **do not** report suspected security vulnerabilities through public GitHub issues, discussions, or pull requests.

Use GitHub's private vulnerability reporting instead:

1. Open the [private vulnerability report form](https://github.com/BelicZo/twistunnel/security/advisories/new).
2. Describe the affected version or commit, your environment, reproduction steps (or a proof of concept), and the impact you believe it has.
3. Include relevant logs only after removing real passwords, tokens, private keys, certificates, and internal hostnames.

If the private reporting form is unavailable, open a minimal public issue asking for a private channel without disclosing any vulnerability details.

The maintainers will review the report, ask for clarification if needed, and coordinate a fix and disclosure through the GitHub security advisory. Please allow reasonable time for a fix before publishing details.

## Scope and Deployment Notes

The following are important parts of the project's security model. Misconfiguration of these documented behaviors is generally not a vulnerability, but reports about unclear documentation or bypasses are welcome.

- **Proxy exposure**: by default, `proxy` binds to `127.0.0.1`. Running without credentials or with `--no-auth` disables authentication and emits a warning. Do not expose an unauthenticated proxy to untrusted networks.
- **Relay transport**: the relay control connection is plaintext unless TLS is configured. Without TLS, tokens and forwarded traffic are not encrypted and should only be used on trusted networks or behind another encrypted layer. For internet-facing deployments, enable TLS and token authentication, and consider mutual TLS (mTLS).
- **Credentials at rest**: proxy passwords and relay server tokens can be stored as PBKDF2 salted hashes via `hash-secret`. Relay clients still need the original token. Keep real configuration files, environment variables, certificates, and private keys out of version control.
- **TLS verification**: relay clients always verify the server certificate chain and hostname against the `subjectAltName` entries. There is intentionally no insecure skip-verify option.
- **Logging**: authentication logs are designed not to record passwords, hashes, or tokens. Review logs before sharing them publicly because they can contain client addresses, usernames, and hostnames.
- **Generated artifacts**: binaries are not code-signed by default. Verify the published `.sha256` checksum before running a binary downloaded from GitHub Releases.

## Safe Harbor

Good-faith research that avoids privacy violations, data destruction, service disruption, and unauthorized access to systems or accounts is appreciated. Please test only against systems you own or have explicit permission to test.
