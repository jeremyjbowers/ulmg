# ABOUTME: Stdio MCP entry point for clients that cannot use remote HTTPS MCP.
# ABOUTME: Proxies to the site's token-auth JSON API via ULMG_API_URL + token.
"""ULMG MCP server — stdio transport.

Preferred for most owners: connect over HTTPS to https://YOUR-HOST/mcp
with Authorization: Bearer <token> (see documents/MCP.md).

This stdio bridge is for clients that only support local MCP processes.
Wishlist writes need a read-write token. Club-manager game writes need one too.
ULMG_MCP_TOOLSET=staff serves the staff debug and commissioner tools instead
of the manager set. Only the staff set files trades.
"""
from __future__ import annotations

import os
import sys
from typing import Optional

from ulmg.mcp_app.tools import build_mcp


def main(argv: Optional[list] = None) -> None:
    toolset = os.environ.get("ULMG_MCP_TOOLSET", "manager")
    mcp = build_mcp(mode="remote", toolset=toolset)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main(sys.argv[1:])
