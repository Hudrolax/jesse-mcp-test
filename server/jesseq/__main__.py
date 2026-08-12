"""Точка входа: jesseq [--transport stdio|http] [--port N]."""

from __future__ import annotations

import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(prog="jesseq", description="MCP-слой над Jesse")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8200)
    ns = parser.parse_args()

    from jesseq.server import mcp

    if ns.transport == "http":
        mcp.run(transport="http", host=ns.host, port=ns.port)
    else:
        mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
