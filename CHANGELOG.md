# Changelog

All notable changes to **EpochDesk** are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/) while in `0.x` Technical Preview.

## [Unreleased]

### Fixed
- Include the offline Vditor distribution in fresh source checkouts. The v0.1.3 prebuilt macOS ZIP already contains these resources.

## [0.1.3] - 2026-12-23

### Fixed
- Prevented lock inversion during SSH telemetry and probe attachment. Late polls no longer recreate deleted runs or write to stopped watchers.
- Prioritized writable logs, isolated restarted jobs and required explicit selection for ambiguous candidates. Large TensorBoard records and text lines now cross read boundaries. Trainer history is transferred in batches, with errors surfaced for invalid or oversized inputs.
- Removed command arguments from probe snapshots and new experiment records. Masked sensitive log lines and historical probe commands in the UI and API. Existing files on disk may still contain sensitive values. Review old workspaces before sharing them.
- Anonymized Colab telemetry and isolated hardware curves and diagnostics by source, host and GPU. Missing utilization stays unknown.
- Preserved notes, conflicts and run drafts across language changes. Localized hardware diagnostics and corrected single-step confidence intervals.

## [0.1.2] - 2026-12-22

### Added
- **Zero-Code Active Training Probe & Always-On Live Hardware Curves** (PR #7):
  - Added read-only agentless SSH probing (`live_probe.py`) over `ControlMaster` that discovers active remote GPU training processes and incrementally tails TensorBoard (`tfevents`), HuggingFace `trainer_state.json`, LLaMA-Factory/TRL `trainer_log.jsonl`, local W&B JSONL, CSV, plain `.log`, and `tmux` panes without touching remote code.
  - Added Live Hardware Curves (GPU utilization & VRAM sparklines) plus GPU temperature (`temp_c`), power (`power_w`), and SSH hourly rate in the Research Cockpit `Live` view (`research_ui/probe.js`, `StudioViewModel+PowerFeatures.swift`), with full bilingual `zh / en` UI support and loopback-only CORS protection on `/api/probe/*`.
- **Full Bilingual Research Cockpit (`zh` / `en`)**:
  - Added `research_ui/i18n.js` and complete English + Simplified Chinese localization across all 8 Research Cockpit views (`Live`, `Runs`, `Ideas`, `Papers`, `LLM`, `CV`, `RL`, `Systems`, `Reports`) and modals (`Diff`, `LaTeX`, `Import`, `Sync`, `Workspace`, `Run Detail`, `Active Probe`).
  - Wired macOS `LanguageManager` (`⌘⇧L` / Settings) directly to embedded `WKWebView` tabs via `window.setEpochDeskLang`, and synced the pinned `Research Cockpit` tab title on language switch.
  - Added an `EN / 中` toggle button and `?lang=en|zh` query support for standalone browser usage.
- **Community & Governance Docs**: Added structured GitHub Issue forms, a PR verification checklist, `CONTRIBUTING.md`, and `SECURITY.md`.

### Fixed
- **Full Email Redaction in Privacy Mask** (`StudioViewModel.swift`): Redacted masked Google account emails completely (`••••••@••••`) instead of keeping a 2-character prefix and domain.
- **Honor `EPOCHDESK_RESEARCH_PORT` in macOS App** (`StudioViewModel.swift`, `ResearchWebWorkspace.swift`, `SSHComputePanel.swift`): Wired the documented `EPOCHDESK_RESEARCH_PORT` environment variable into the native SwiftUI cockpit port and status pills so isolated local instances can run side by side without conflicting on `:8790`.

### Performance
- **Research Cockpit SQLite & Metrics Engine** (`research_server.py`): Eliminated SQLite temp B-Tree sorts on `query_metrics` (`step` and `env_step`/non-step axes), switched high-volume reads to raw tuple cursors, replaced `statistics`/`Fraction` inner-loop calls with direct float math in `aggregate_multiseed`/`_iqm`, optimized `downsample_lttb` (**~2.9–3.0× faster** on 400k-row scale queries, **~2.6× faster** on live `ppo-clip` RL views), indexed & bounded `hardware_ticks` to 2,000 rows/workspace, and added transparent HTTP `gzip` compression (**3.4–6.5× smaller** wire payloads).
- **MCP Server Cold Start** (`epochdesk_mcp.py`): Replaced eager top-level `requests` import with stdlib `urllib.request` for local loopback calls, cutting cold import latency from ~70–537 ms to **~20 ms**.
- **Frontend Chart Hover & Live SSE Refresh** (`research_ui/charts.js`, `app.js`): Replaced O(N) hover scan with O(log N) binary search, cached SVG bounding rect on `pointerenter`, coalesced `pointermove` via `requestAnimationFrame`, avoided full 8-endpoint reload on live metric SSE ticks, and paused clock DOM updates while tab is hidden.
- **macOS Background Polling** (`StudioViewModel+PowerFeatures.swift`, `StudioViewModel+Services.swift`): Added `isPollingSSHStatus` overlap guard, adaptive SSH polling (10s active / 30s backgrounded), and 4× fewer offline idle heartbeat wakeups.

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
