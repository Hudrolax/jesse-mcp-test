"""
Тесты проверки непрерывности истории.

Проверка существует потому, что Jesse разрыв внутри диапазона не замечает:
бэктест поверх пятидневного пропуска завершился со статусом finished и выдал
Sharpe 5.4. Значит непрерывность обязан проверять слой.
"""

from __future__ import annotations

from datetime import date

import pytest

from jesseq import candles
from jesseq.candles import CandlesUnavailable


class TestTimestampHelpers:
    def test_date_to_ms_is_utc_midnight(self):
        assert candles._to_ms(date(2023, 1, 1)) == 1672531200000

    def test_round_trip(self):
        ms = candles._to_ms(date(2024, 6, 15))
        assert candles._from_ms(ms) == "2024-06-15 00:00"

    def test_minute_constant(self):
        assert candles.MINUTE_MS == 60_000


class TestMissingConfiguration:
    def test_empty_dsn_says_check_is_impossible(self):
        """
        Молчаливый пропуск проверки хуже отказа: пользователь решит, что
        данные проверены.
        """
        with pytest.raises(CandlesUnavailable, match="JESSEQ_DB_DSN"):
            candles.find_gaps("", "Binance", "BTC-USDT", date(2023, 1, 1), date(2023, 2, 1))

    def test_bad_dsn_reports_connection_problem(self):
        with pytest.raises(CandlesUnavailable, match="подключиться"):
            candles.find_gaps(
                "postgresql://nobody:nobody@127.0.0.1:59999/nothing",
                "Binance",
                "BTC-USDT",
                date(2023, 1, 1),
                date(2023, 1, 2),
            )


class TestGapQuery:
    """Запрос должен искать разрывы именно в минутных свечах и в пределах окна."""

    def test_query_pins_one_minute_timeframe(self):
        assert "timeframe = '1m'" in candles.GAP_QUERY
        assert "timeframe = '1m'" in candles.BOUNDS_QUERY

    def test_query_is_window_bounded(self):
        for q in (candles.GAP_QUERY, candles.BOUNDS_QUERY):
            assert "%(start_ms)s" in q and "%(end_ms)s" in q

    def test_gap_detection_uses_lag_over_ordered_timestamps(self):
        assert "lag(timestamp) OVER (ORDER BY timestamp)" in candles.GAP_QUERY
        assert "ts - prev_ts > %(step_ms)s" in candles.GAP_QUERY


class TestLiveDatabase:
    """Проверка против живой базы стенда; пропускается, если её нет."""

    @pytest.fixture(scope="class")
    @classmethod
    def dsn(cls) -> str:
        import os

        value = os.environ.get("JESSEQ_DB_DSN", "")
        if not value:
            pytest.skip("не задан JESSEQ_DB_DSN")
        return value

    def test_research_dataset_is_continuous(self, dsn):
        """
        BTC-USDT — данные, на которых строятся все выводы стенда. Разрыв здесь
        обесценил бы любой прогон, поэтому проверка держится в наборе.
        """
        report = candles.find_gaps(
            dsn, "Binance Perpetual Futures", "BTC-USDT", date(2022, 10, 1), date(2026, 8, 10)
        )
        assert report["candles"] > 1_000_000
        assert report["continuous"], f"разрывы в BTC-USDT: {report['gaps'][:5]}"

    def test_empty_window_reported_as_not_continuous(self, dsn):
        report = candles.find_gaps(
            dsn, "Binance Perpetual Futures", "BTC-USDT", date(2015, 1, 1), date(2015, 2, 1)
        )
        assert report["continuous"] is False
        assert report["candles"] == 0
        assert "нет ни одной свечи" in report["reason"]
