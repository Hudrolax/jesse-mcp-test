"""
Ограничители, которые нельзя обойти из промпта.

Всё, что тут проверяется, проверяется в коде инструмента до обращения к Jesse.
У инструментов нет аргумента, которым это можно отключить.
"""

from __future__ import annotations

from datetime import date, timedelta

from jesseq.config import DEFAULT_WARMUP_CANDLES, TIMEFRAME_MINUTES, Settings


class GuardError(Exception):
    """Прогон запрещён правилами исследования либо задан некорректно."""


def parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise GuardError(
            f"{field_name}: ожидается дата в формате YYYY-MM-DD, получено {value!r}"
        ) from None


def check_timeframe(timeframe: str) -> int:
    """Вернуть длину свечи в минутах, либо объяснить, что доступно."""
    minutes = TIMEFRAME_MINUTES.get(timeframe)
    if minutes is None:
        raise GuardError(
            f"неизвестный таймфрейм {timeframe!r}; доступны: "
            + ", ".join(TIMEFRAME_MINUTES)
        )
    return minutes


def warmup_start(
    start: date,
    timeframe: str,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
    margin: int = 1,
) -> date:
    """
    С какой даты нужны данные, чтобы прогон с `start` вообще запустился.

    Строгое требование Jesse (candle_service): warmup_candles свечей ДО начала
    окна, то есть на 4h при 240 свечах — 40 суток.

    При этом сам Jesse в сообщении об ошибке советует импортировать вдвое
    больше (в backtest_mode стоит множитель 2). Запас не лишний: если
    стратегия смотрит несколько таймфреймов, прогрев считается по самому
    старшему из них, а мы про это из маршрута не знаем.
    """
    minutes = check_timeframe(timeframe)
    return start - timedelta(minutes=minutes * warmup_candles * margin)


def check_window(
    start_date: str,
    end_date: str,
    timeframe: str,
    settings: Settings,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
) -> dict[str, str]:
    """
    Проверить окно прогона. Возвращает нормализованные даты и дату,
    с которой нужны данные с учётом прогрева. Бросает GuardError, если
    окно некорректно или залезает в закрытый период.
    """
    start = parse_date(start_date, "start_date")
    end = parse_date(end_date, "end_date")

    if end <= start:
        raise GuardError(f"end_date ({end}) должен быть позже start_date ({start})")

    holdout = settings.holdout_date()
    if holdout is not None and end > holdout:
        raise GuardError(
            f"окно задевает закрытый период: hold-out начинается {holdout}, "
            f"запрошено до {end}. Эти данные зарезервированы под финальную "
            f"проверку и недоступны на этапе исследования. "
            f"Максимальная допустимая end_date — {holdout}."
        )

    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "data_required_from": warmup_start(start, timeframe, warmup_candles).isoformat(),
    }


class RunBudget:
    """Счётчик прогонов за время жизни процесса."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def spend(self, count: int = 1) -> None:
        if self.limit and self.used + count > self.limit:
            raise GuardError(
                f"исчерпан лимит прогонов за сессию: {self.used}/{self.limit}. "
                f"Лимит существует потому, что чем больше вариантов перебрано, "
                f"тем выше шанс, что лучший из них — случайность."
            )
        self.used += count

    def status(self) -> dict[str, int | bool]:
        return {"used": self.used, "limit": self.limit, "unlimited": self.limit == 0}
