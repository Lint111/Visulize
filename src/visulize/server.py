"""Visulize MCP server entry point."""

import sys
import logging

from mcp.server.fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("visulize")

mcp = FastMCP("visulize")


@mcp.tool()
async def ping() -> str:
    """Check if the Visulize server is running."""
    return "visulize v0.1.0 — ok"


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
