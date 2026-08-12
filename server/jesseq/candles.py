"""
Проверка непрерывности истории свечей.

Зачем отдельный модуль. Дыру внутри диапазона Jesse НЕ замечает: проверено
экспериментально — бэктест поверх пятидневного разрыва прошёл со статусом
`finished` и выдал Sharpe 5.4 без единого предупреждения. Разрывы легко
возникают при параллельном импорте, а `/candles/existing` показывает только
границы min/max и про содержимое между ними не говорит ничего.

REST-путь закрыт: `/candles/get` в Jesse 3.0.5 отвечает 500 при любых
параметрах. Поэтому проверка идёт прямым запросом к той же базе, куда пишет
Jesse. Если доступ к базе не настроен, инструмент честно сообщает, что
проверить непрерывность не может, — вместо того чтобы промолчать.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

MINUTE_MS = 60_000


class CandlesUnavailable(Exception):
    """Проверка непрерывности недоступна: нет доступа к базе Jesse."""


def _to_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _from_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


GAP_QUERY = """
SELECT prev_ts, ts
FROM (
    SELECT timestamp AS ts,
           lag(timestamp) OVER (ORDER BY timestamp) AS prev_ts
    FROM candle
    WHERE exchange = %(exchange)s
      AND symbol = %(symbol)s
      AND timeframe = '1m'
      AND timestamp >= %(start_ms)s
      AND timestamp < %(end_ms)s
) t
WHERE prev_ts IS NOT NULL AND ts - prev_ts > %(step_ms)s
ORDER BY ts
LIMIT %(limit)s
"""

BOUNDS_QUERY = """
SELECT min(timestamp), max(timestamp), count(*)
FROM candle
WHERE exchange = %(exchange)s AND symbol = %(symbol)s AND timeframe = '1m'
  AND timestamp >= %(start_ms)s AND timestamp < %(end_ms)s
"""


def _connect(dsn: str):
    try:
        import psycopg
    except ImportError:
        raise CandlesUnavailable(
            "не установлен psycopg — проверка непрерывности недоступна. "
            "Поставить: uv pip install 'psycopg[binary]'"
        ) from None
    try:
        return psycopg.connect(dsn, connect_timeout=10)
    except Exception as e:
        raise CandlesUnavailable(f"не удалось подключиться к базе Jesse: {e}") from None


def find_gaps(
    dsn: str,
    exchange: str,
    symbol: str,
    start: date,
    end: date,
    limit: int = 50,
) -> dict[str, Any]:
    """
    Найти разрывы в минутных свечах на отрезке [start, end).

    Возвращает границы фактических данных, число свечей и список разрывов
    с точностью до минуты. Пустой список разрывов означает сплошную историю.
    """
    if not dsn:
        raise CandlesUnavailable(
            "не задан JESSEQ_DB_DSN — проверить непрерывность истории нельзя. "
            "Без этой проверки бэктест может молча пройти поверх пропуска в данных."
        )

    params = {
        "exchange": exchange,
        "symbol": symbol,
        "start_ms": _to_ms(start),
        "end_ms": _to_ms(end),
        "step_ms": MINUTE_MS,
        "limit": limit,
    }

    with _connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(BOUNDS_QUERY, params)
        row = cur.fetchone() or (None, None, 0)
        min_ts, max_ts, count = row

        if not count:
            return {
                "continuous": False,
                "candles": 0,
                "reason": "на этом отрезке нет ни одной свечи",
                "gaps": [],
            }

        cur.execute(GAP_QUERY, params)
        raw_gaps = cur.fetchall()

    gaps = [
        {
            "from": _from_ms(prev + MINUTE_MS),
            "to": _from_ms(ts - MINUTE_MS),
            "missing_minutes": int((ts - prev) // MINUTE_MS - 1),
        }
        for prev, ts in raw_gaps
    ]

    total_missing = sum(g["missing_minutes"] for g in gaps)
    return {
        "continuous": not gaps,
        "candles": int(count),
        "first": _from_ms(min_ts),
        "last": _from_ms(max_ts),
        "gaps": gaps,
        "gap_count": len(gaps),
        "missing_minutes_total": total_missing,
        "truncated": len(gaps) >= limit,
    }
