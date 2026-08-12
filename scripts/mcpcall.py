#!/usr/bin/env python3
"""
Мини-клиент MCP для ручной проверки серверов.

Работает с любым MCP-сервером по streamable-http, в т.ч.:
  * jesse-mcp   (сторонний)      — http://localhost:8100/mcp
  * Jesse 3.x   (встроенный)     — http://localhost:9002/mcp

Использование:
    ./mcpcall.py --url URL list
    ./mcpcall.py --url URL call <tool> '<json-args>'
    ./mcpcall.py --url URL schema <tool>
"""

import argparse
import asyncio
import json
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

DEFAULT_URL = "http://localhost:8100/mcp"


def _unwrap(result) -> object:
    """Достать полезную нагрузку из CallToolResult."""
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    out = []
    for block in result.content:
        text = getattr(block, "text", None)
        if text is None:
            out.append(repr(block))
            continue
        try:
            out.append(json.loads(text))
        except (json.JSONDecodeError, TypeError):
            out.append(text)
    return out[0] if len(out) == 1 else out


async def run(url: str, action: str, tool: str | None, args: dict, timeout: float) -> int:
    async with streamablehttp_client(url, timeout=timeout) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools

            if action == "list":
                print(f"{len(tools)} tools @ {url}\n")
                for t in sorted(tools, key=lambda x: x.name):
                    head = (t.description or "").strip().splitlines()
                    print(f"  {t.name:<38} {head[0][:90] if head else ''}")
                return 0

            match = next((t for t in tools if t.name == tool), None)
            if match is None:
                print(f"ERROR: инструмент '{tool}' не найден", file=sys.stderr)
                return 2

            if action == "schema":
                print(json.dumps(match.inputSchema, indent=2, ensure_ascii=False))
                print("\n--- description ---\n" + (match.description or ""))
                return 0

            res = await session.call_tool(tool, args)
            payload = _unwrap(res)
            print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
            return 1 if res.isError else 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--timeout", type=float, default=900.0)
    p.add_argument("action", choices=["list", "call", "schema"])
    p.add_argument("tool", nargs="?")
    p.add_argument("args", nargs="?", default="{}")
    ns = p.parse_args()

    try:
        args = json.loads(ns.args)
    except json.JSONDecodeError as e:
        print(f"ERROR: аргументы не JSON: {e}", file=sys.stderr)
        return 2

    return asyncio.run(run(ns.url, ns.action, ns.tool, args, ns.timeout))


if __name__ == "__main__":
    sys.exit(main())
