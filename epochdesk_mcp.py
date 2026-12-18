#!/usr/bin/env python3
"""EpochDesk MCP Server entrypoint (delegates to the shared stdio JSON-RPC server)."""

from easycolab_mcp import main

if __name__ == "__main__":
    raise SystemExit(main())
