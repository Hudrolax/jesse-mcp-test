#!/usr/bin/env python3
"""
Прогон обеих стратегий через jesse-mcp и сравнение результатов.

Всё идёт исключительно через MCP-протокол — так же, как это делал бы
LLM-агент. Никаких прямых вызовов Jesse REST в обход MCP.

Шаги:
  1. backtest         — по каждой стратегии на заданном окне
  2. analyze_results  — разбор метрик средствами MCP
  3. monte_carlo      — устойчивость результата (на equity curve из сделок)
  4. сводная таблица + JSON в out/

Запуск:
    ./scripts/run_comparison.py --start 2023-01-01 --end 2026-06-01
"""

import argparse
import asyncio
import json
import pathlib
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "out"
MCP_URL = "http://localhost:8100/mcp"

STRATEGIES = ["EmaTrendAtr", "BBBreakoutTrend"]
EXCHANGE = "Binance Perpetual Futures"
SYMBOL = "BTC-USDT"
TIMEFRAME = "4h"


def unwrap(result):
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    for block in result.content:
        text = getattr(block, "text", None)
        if text is not None:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
    return None


def equity_from_trades(bt: dict) -> list:
    """
    Восстановить equity curve из списка сделок.

    Нужно потому, что backtest-инструмент jesse-mcp всегда возвращает пустой
    equity_curve (в payload к Jesse не уходит export_chart), а risk-инструменты
    без него не работают. Кривая по закрытым сделкам грубее поканальной, но
    для Monte Carlo по сделкам этого достаточно.
    """
    trades = bt.get("trades") or []
    if not trades:
        return []
    balance = float(bt.get("starting_balance") or 10000)
    # ВАЖНО: ключ обязан называться "equity" (или "value"). risk_analyzer
    # читает только эти два имени, а точку с любым другим ключом молча
    # засчитывает как equity=0 — Monte Carlo тогда возвращает нули без ошибки.
    curve = [{"time": trades[0].get("opened_at"), "equity": balance}]
    for t in sorted(trades, key=lambda x: x.get("closed_at") or 0):
        balance += float(t.get("PNL") or 0)
        curve.append({"time": t.get("closed_at"), "equity": balance})
    return curve


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2023-01-01")
    ap.add_argument("--end", default="2026-06-01")
    ap.add_argument("--balance", type=float, default=10000)
    ap.add_argument("--fee", type=float, default=0.0005)
    ap.add_argument("--leverage", type=float, default=1)
    ap.add_argument("--sims", type=int, default=5000)
    ns = ap.parse_args()

    OUT.mkdir(exist_ok=True)
    report = {"window": [ns.start, ns.end], "symbol": SYMBOL, "timeframe": TIMEFRAME}

    async with streamablehttp_client(MCP_URL, timeout=1800) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def call(tool, args):
                res = await session.call_tool(tool, args)
                return unwrap(res)

            for name in STRATEGIES:
                print(f"\n=== {name} ===", flush=True)

                bt = await call(
                    "backtest",
                    {
                        "strategy": name,
                        "symbol": SYMBOL,
                        "timeframe": TIMEFRAME,
                        "start_date": ns.start,
                        "end_date": ns.end,
                        "exchange": EXCHANGE,
                        "starting_balance": ns.balance,
                        "fee": ns.fee,
                        "leverage": ns.leverage,
                        "exchange_type": "futures",
                        "include_trades": True,
                    },
                )
                if not isinstance(bt, dict) or bt.get("status") != "finished":
                    print(f"  backtest FAILED: {str(bt)[:300]}")
                    report[name] = {"backtest_error": bt}
                    continue

                print(
                    f"  return {bt['total_return']:+.2f}%  "
                    f"sharpe {bt.get('sharpe_ratio') or 0:.2f}  "
                    f"maxDD {bt.get('max_drawdown') or 0:.2f}%  "
                    f"trades {bt.get('total_trades')}"
                )

                entry = {"backtest": {k: v for k, v in bt.items() if k != "trades"}}
                entry["trades_count"] = len(bt.get("trades") or [])

                analysis = await call(
                    "analyze_results",
                    {"backtest_result": bt, "analysis_type": "detailed"},
                )
                entry["analysis"] = analysis
                if isinstance(analysis, dict) and "error" in analysis:
                    print(f"  analyze_results: ERROR {analysis['error'][:120]}")
                else:
                    print("  analyze_results: ok")

                curve = equity_from_trades(bt)
                if len(curve) >= 2:
                    mc = await call(
                        "monte_carlo",
                        {
                            "backtest_result": {**bt, "equity_curve": curve},
                            "simulations": ns.sims,
                            "resample_method": "block_bootstrap",
                        },
                    )
                    entry["monte_carlo"] = mc
                    if isinstance(mc, dict) and "error" in mc:
                        print(f"  monte_carlo: ERROR {str(mc['error'])[:120]}")
                    else:
                        print("  monte_carlo: ok")
                else:
                    entry["monte_carlo"] = {"error": "нет сделок для кривой капитала"}

                report[name] = entry

    (OUT / "comparison.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str)
    )

    print("\n" + "=" * 78)
    print(f"{'стратегия':<18}{'return%':>10}{'sharpe':>9}{'maxDD%':>9}{'trades':>8}{'winrate':>9}")
    print("-" * 78)
    for name in STRATEGIES:
        b = (report.get(name) or {}).get("backtest")
        if not b:
            print(f"{name:<18}{'—':>10}")
            continue
        print(
            f"{name:<18}{b['total_return']:>10.2f}{(b.get('sharpe_ratio') or 0):>9.2f}"
            f"{(b.get('max_drawdown') or 0):>9.2f}{b.get('total_trades', 0):>8}"
            f"{(b.get('win_rate') or 0) * 100:>8.1f}%"
        )
    print("=" * 78)
    print(f"\nПодробности: {OUT / 'comparison.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
