# Changelog

All notable changes to **EpochDesk** are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/) while in `0.x` Technical Preview.

## [Unreleased]

### Added
- **Full Bilingual Research Cockpit (`zh` / `en`)**:
  - Added `research_ui/i18n.js` and complete English + Simplified Chinese localization across all 8 Research Cockpit views (`Live`, `Runs`, `Ideas`, `Papers`, `LLM`, `CV`, `RL`, `Systems`, `Reports`) and modals (`Diff`, `LaTeX`, `Import`, `Sync`, `Workspace`, `Run Detail`).
  - Wired macOS `LanguageManager` (`⌘⇧L` / Settings) directly to embedded `WKWebView` tabs via `window.setEpochDeskLang`, and synced the pinned `Research Cockpit` tab title on language switch.
  - Added an `EN / 中` toggle button and `?lang=en|zh` query support for standalone browser usage.
- **GitHub Community Templates**: Added structured Issue forms (`.github/ISSUE_TEMPLATE/bug_report.yml`, `feature_request.yml`, `config.yml`) and a PR verification checklist (`.github/PULL_REQUEST_TEMPLATE.md`).

## [0.1.1] - 2026-12-21

### Added
- **Activity Rail, Model Hub & Environment Inspector** (PR #3):
  - Rebuilt the native macOS workspace around a 40pt top bar, 48pt vertical Activity Rail (`⌘B`, `⌘1–⌘5`), and collapsible drawer.
  - Added unified **HuggingFace + ModelScope Model Hub** (`model_hub.py`) for searching, inspecting, downloading, and serving models across Colab/Google Drive and SSH hosts.
  - Added remote runtime environment & library version inspection (Python, CUDA, PyTorch, Triton, FlashAttention) and structured console logs.
- **Machine Monitor & Subscriptions** (`machine_monitor.py`):
  - Added background Colab & multi-host SSH GPU/process monitoring, configurable alert rules, macOS menu bar & webhook notifications, a native Monitor drawer, CLI (`epochdesk-monitor`), and 3 MCP tools (`monitor_status`, `monitor_subscribe`, `monitor_alerts`) bringing total MCP tools to **24**.
- **Rebuilt Onboarding Guide** (PR #4): 4-step interactive setup flow aligned with dual compute (Colab + SSH), paper reproduction examples, Cockpit views, and Agent/MCP handoff.
- **Dot-Matrix Convergence Brand & Obsidian+Emerald Theme** (PR #6): Unified visual design across the macOS SwiftUI app, Research Cockpit Web UI, and documentation.
- **Experimental One-Way Result Sync** (PR #2): Offline-tested preview/push connectors for Overleaf, Feishu Bitable, and Notion (`research_sync.py`, `research_ui/sync.js`, and 3 `research_sync_*` MCP tools) — explicitly marked **Experimental** pending live third-party API verification.
- **Release Packaging & Documentation**:
  - Added `--release` mode to `macos_app/build_macos_app.sh` producing clean ad-hoc signed Universal (`arm64` + `x86_64`) `.zip` archives with `.sha256` checksums and automated `codesign --verify --deep --strict` verification.
  - Added English `GETTING_STARTED.md` alongside Chinese `GETTING_STARTED_CN.md`, real macOS application screenshots & demo clip, `CHANGELOG.md`, and a transparent **Known Limitations** section.

### Fixed
- **Packaging**: Included `model_hub` in `pyproject.toml` `py-modules` (imported by `colab_bridge.py` and `ssh_bridge.py`) and added `model_hub.py` to CI syntax/lint checks.
- **CI Reliability**: Switched `python-tests` CI job from `macos-15` to `ubuntu-latest` to eliminate hosted macOS runner queue starvation and re-enabled GitHub Actions CI.
- **Release Zip Signatures** (PR #5): Used `ditto --norsrc --noextattr` so extracted bundles have no `__MACOSX` or `._*` sidecars breaking code signatures; removed unused proxy heartbeat file writes and defaulted Colab wake GPU to T4 without auto-escalation.
- **RL IQM Transparency**: Exposed `iqm_fallback` (`n < 4`) from `aggregate_multiseed` and `Utils.describe`, and surfaced explicit UI indicators in the RL table/chart header when sample size `< 4` falls back to mean.
- **Python 3.12 & Bridge Cleanups** (PR #1): Fixed typing evaluation in `app.py` unit tests on Python 3.12, quoted remote SSH `bash -lc` scripts cleanly, preserved word boundaries when truncating arXiv abstracts, and normalized HuggingFace repo ID lookups.

## [0.1.0] - 2026-12-18

- Initial open-source release of **EpochDesk** (Apache-2.0, derived from `wy51ai/easycolab` baseline `fcad66f`).
- Dual compute backend (Google Colab with Cost Guard + Agentless SSH via `~/.ssh/config` and `ControlMaster`), local-first Research Cockpit (`SQLite + Markdown + TSV + Git diff`), 4 CS domain views (LLM / CV / RL / Systems), offline PDF.js + Vditor paper reader, embedded Metal `libghostty` terminal, 4 verified Colab T4 paper reproduction examples, and initial 18-tool stdio MCP server.
