# Contributing to EpochDesk

Thanks for your interest in contributing to **EpochDesk**! Bug reports, domain-view improvements, new log-parser support, documentation fixes, and macOS UX refinements are all welcome.

## Development Prerequisites

- **Python**: Python 3.11+ (`python3 -m pip install -r requirements.txt pytest ruff`)
- **Frontend JS**: Node.js (used for `node --check` syntax checks; the Research Cockpit UI is zero-build vanilla HTML/CSS/JS)
- **macOS Native App** (only when editing `macos_app/`): macOS 15+ with Xcode 26+ / Swift 6.2+ (the packaged app targets macOS 13.0+)

## Local Verification Checklist

Before opening a pull request, run the same checks as [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

```bash
# 1. Python syntax check
python3 -m py_compile research_server.py research_sync.py live_probe.py research_sdk.py ssh_bridge.py colab_bridge.py machine_monitor.py model_hub.py local_gateway.py epochdesk_mcp.py runtime_auth.py

# 2. Unit & integration tests
python3 -m unittest discover -s tests -v
pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py tests/test_machine_monitor.py tests/test_live_probe.py

# 3. Lint
ruff check tests/test_reader_api.py tests/test_research_sync.py tests/test_machine_monitor.py tests/test_live_probe.py epochdesk_mcp.py research_sync.py machine_monitor.py model_hub.py live_probe.py

# 4. Research Cockpit JS syntax
for f in research_ui/*.js; do node --check "$f"; done

# 5. Native macOS SwiftPM build (macOS only)
swift build --package-path macos_app
```

For fast local app iteration without building a Universal archive:

```bash
bash macos_app/build_macos_app.sh --dev --install --run
```

## Coding & Hygiene Guidelines

- **Local-First & Zero Remote Daemons**: Remote SSH features should remain agentless over `~/.ssh/config` + `ControlMaster`, and local data should stay inspectable (`SQLite + Markdown + TSV + Git diff`).
- **Bilingual UI (`zh` / `en`)**: Wrap new user-facing strings in `L(zh, en)` in both Swift (`macos_app/Sources/`) and the Research Cockpit (`research_ui/`, via `research_ui/i18n.js`).
- **Privacy & Sanitization**: Never commit personal paths (`/Users/...`), emails, API tokens, real SSH hostnames/IPs, or unpublished research logs into code, tests, screenshots, or PR descriptions.
- **Security Boundaries**: Local-only control endpoints (`/api/sync/*`, `/api/monitor/*`, `/api/probe/*`) must remain under `_is_local_only_path` (loopback-origin CORS enforcement) and validate file paths against workspace traversal.

## Submitting Pull Requests

1. Fork the repo and branch from `main`.
2. Keep changes focused and include unit/integration tests for new behavior.
3. Fill out the [Pull Request template](.github/PULL_REQUEST_TEMPLATE.md) with exact test commands and results.
4. All contributions are licensed under the [Apache License 2.0](LICENSE).
