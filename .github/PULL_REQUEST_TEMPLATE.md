## Summary

- What changed and why?

## Verification

- [ ] `python3 -m unittest discover -s tests -v`
- [ ] `pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py tests/test_machine_monitor.py`
- [ ] `ruff check` on modified Python files
- [ ] `node --check` on modified `research_ui/*.js` files (if applicable)
- [ ] `swift build --package-path macos_app` (if macOS sources changed)
- [ ] Verified no personal paths (`/Users/...`), tokens, private hostnames, or unpublished experiment data appear in code, screenshots, or PR description
