"""
Работа с метриками и сделками Jesse.

Принцип: ничего не переименовываем и не угадываем имена ключей. Метрики
отдаём как есть, а список недостающих — отдельным полем. Молчаливый null
вместо значения (болезнь jesse-mcp: `win_rate_long` вместо `win_rate_longs`,
`pnl` вместо `PNL`) хуже явного пропуска.
"""

from __future__ import annotations

from typing import Any

# Полный набор метрик Jesse 3.0.5 — 44 штуки.
JESSE_METRICS: tuple[str, ...] = (
    "annual_return",
    "average_holding_period",
    "average_losing_holding_period",
    "average_loss",
    "average_win",
    "average_winning_holding_period",
    "avg_trades_per_day",
    "avg_trades_per_month",
    "avg_trades_per_week",
    "calmar_ratio",
    "current_streak",
    "expectancy",
    "expectancy_percentage",
    "expected_net_profit_every_100_trades",
    "fee",
    "finishing_balance",
    "gross_loss",
    "gross_profit",
    "largest_losing_trade",
    "largest_winning_trade",
    "longs_count",
    "longs_percentage",
    "losing_streak",
    "max_drawdown",
    "max_underwater_period",
    "net_profit",
    "net_profit_percentage",
    "omega_ratio",
    "open_pl",
    "ratio_avg_win_loss",
    "serenity_index",
    "sharpe_ratio",
    "shorts_count",
    "shorts_percentage",
    "sortino_ratio",
    "starting_balance",
    "total",
    "total_losing_trades",
    "total_open_trades",
    "total_winning_trades",
    "win_rate",
    "win_rate_longs",
    "win_rate_shorts",
    "winning_streak",
)

# Метрики, по которым имеет смысл сравнивать стратегии. Используется в сводках.
HEADLINE_METRICS: tuple[str, ...] = (
    "net_profit_percentage",
    "annual_return",
    "sharpe_ratio",
    "sortino_ratio",
    "calmar_ratio",
    "max_drawdown",
    "win_rate",
    "total",
    "ratio_avg_win_loss",
)


def extract_metrics(session: dict[str, Any]) -> dict[str, Any]:
    """
    Достать метрики сессии. Возвращает сами метрики и список тех из
    ожидаемых 44, которых в ответе не оказалось.
    """
    raw = session.get("metrics") or {}
    missing = [name for name in JESSE_METRICS if name not in raw]
    extra = [name for name in raw if name not in JESSE_METRICS]
    return {
        "metrics": dict(raw),
        "metrics_missing": missing,
        "metrics_unexpected": extra,
    }


def normalize_trade(trade: dict[str, Any]) -> dict[str, Any]:
    """
    Привести сделку Jesse к предсказуемому виду, сохранив исходные поля.

    Jesse отдаёт PNL / PNL_percentage / opened_at / closed_at (мс).
    Добавляем строчные псевдонимы, чтобы потребителю не приходилось помнить
    регистр, но исходные ключи не трогаем.
    """
    out = dict(trade)
    if "PNL" in trade:
        out["pnl"] = trade["PNL"]
    if "PNL_percentage" in trade:
        out["pnl_percentage"] = trade["PNL_percentage"]
    return out


def equity_from_trades(
    trades: list[dict[str, Any]], starting_balance: float
) -> list[dict[str, float]]:
    """
    Кривая капитала по закрытым сделкам.

    Грубее поканальной (внутрисделочные просадки не видны), но для сравнения
    прогонов и bootstrap по сделкам этого достаточно. Ключ значения — `equity`.
    """
    if not trades:
        return []

    ordered = sorted(trades, key=lambda t: t.get("closed_at") or 0)
    balance = float(starting_balance)
    curve = [{"time": ordered[0].get("opened_at"), "equity": balance}]
    for trade in ordered:
        balance += float(trade.get("PNL") or trade.get("pnl") or 0)
        curve.append({"time": trade.get("closed_at"), "equity": balance})
    return curve


def applied_hyperparameters(session: dict[str, Any]) -> dict[str, Any]:
    """
    Какие значения гиперпараметров Jesse реально использовал.

    Отдаются парами [имя, значение], включая служебную пару ["DNA", ...].
    """
    raw = session.get("hyperparameters") or []
    out: dict[str, Any] = {}
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            out[str(item[0])] = item[1]
        elif isinstance(item, dict) and "name" in item:
            out[str(item["name"])] = item.get("value")
    return out


def hyperparameters_mismatch(
    requested: dict[str, Any], applied: dict[str, Any]
) -> dict[str, Any]:
    """Сравнить запрошенные значения с фактически применёнными."""
    diff = {}
    for name, want in requested.items():
        got = applied.get(name)
        if name not in applied:
            diff[name] = {"requested": want, "applied": None, "note": "нет такого параметра"}
        elif isinstance(want, (int, float)) and isinstance(got, (int, float)):
            if abs(float(want) - float(got)) > 1e-9:
                diff[name] = {"requested": want, "applied": got}
        elif want != got:
            diff[name] = {"requested": want, "applied": got}
    return diff


def summarize(session: dict[str, Any]) -> dict[str, Any]:
    """Короткая сводка по прогону — то, что стоит показывать в первую очередь."""
    raw = session.get("metrics") or {}
    return {name: raw.get(name) for name in HEADLINE_METRICS}
