# Security Policy

## Supported Versions

EpochDesk is currently in **v0.1 Technical Preview**. Security fixes are applied to the latest `0.1.x` release and the `main` branch.

| Version | Supported |
| ------- | --------- |
| `main` / latest `0.1.x` | Yes |
| Older `0.1.x` tags | No |

## Security Model & Trust Boundaries

EpochDesk is designed as a **local-first desktop workbench** running on your own Mac:

- **Local Bindings Only**: The Research Cockpit (`research_server.py`, default `127.0.0.1:8790`) and local proxy (`local_gateway.py`) bind to loopback (`127.0.0.1`) by default. Optional bearer-token auth is supported via `EPOCHDESK_RESEARCH_TOKEN`.
- **Loopback Origin Guard**: Control-plane endpoints (`/api/sync/*`, `/api/monitor/*`, `/api/probe/*`) enforce loopback-only `Origin` checks (`_is_local_only_path`) to prevent cross-site browser requests from reaching local SSH/sync/monitoring operations.
- **Workspace Path Isolation**: Paper/Markdown reader endpoints resolve symlinks and reject `..` traversal or paths outside the active workspace directory.
- **Agentless SSH**: Remote probing and status checks reuse your existing OpenSSH `~/.ssh/config` and `ControlMaster` sockets, reject SSH option injection (`--`), and never install remote background daemons.
- **Credentials & Tokens**: Google OAuth tokens and sync secrets are stored locally (macOS Keychain / user-only `0600` config files) and never sent to any EpochDesk-operated server.
- **macOS Signing Status**: v0.1.x prebuilt binaries are currently ad-hoc signed (`codesign --sign -`) and not yet Apple-notarized. Always verify the `.sha256` checksum from [GitHub Releases](https://github.com/Snseam/EpochDesk/releases) before running `xattr -cr`.

## Reporting a Vulnerability

**Please do not report security vulnerabilities in public GitHub Issues.**

Instead, please report them privately via **GitHub Security Advisories** ("Report a vulnerability" under the **Security** tab of [Snseam/EpochDesk](https://github.com/Snseam/EpochDesk/security)), including:

1. A description of the vulnerability and its potential impact.
2. Minimal reproduction steps or proof-of-concept.
3. Affected component(s) and version/commit hash.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.
