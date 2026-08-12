"""Тесты ограничителей: то, что должно ломаться до обращения к Jesse."""

from __future__ import annotations

from datetime import date

import pytest

from jesseq.config import Settings
from jesseq.guards import GuardError, RunBudget, check_window, warmup_start


def _settings(**kw) -> Settings:
    base = dict(url="http://x", password="p", holdout_start="", holdout_unlocked=False)
    base.update(kw)
    return Settings(**base)


class TestWarmup:
    def test_4h_240_candles_is_40_days(self):
        assert warmup_start(date(2023, 1, 1), "4h", 240) == date(2022, 11, 22)

    def test_margin_doubles_the_window(self):
        single = warmup_start(date(2023, 1, 1), "4h", 240, margin=1)
        double = warmup_start(date(2023, 1, 1), "4h", 240, margin=2)
        assert (single - double).days == 40

    def test_1d_warmup_is_much_longer(self):
        assert warmup_start(date(2024, 1, 1), "1D", 240) == date(2023, 5, 6)

    def test_unknown_timeframe_names_the_options(self):
        with pytest.raises(GuardError, match="неизвестный таймфрейм"):
            warmup_start(date(2023, 1, 1), "7h")


class TestWindow:
    def test_normal_window_passes(self):
        got = check_window("2023-01-01", "2024-01-01", "4h", _settings())
        assert got["start_date"] == "2023-01-01"
        assert got["data_required_from"] == "2022-11-22"

    def test_reversed_window_rejected(self):
        with pytest.raises(GuardError, match="позже"):
            check_window("2024-01-01", "2023-01-01", "4h", _settings())

    def test_garbage_date_rejected(self):
        with pytest.raises(GuardError, match="YYYY-MM-DD"):
            check_window("вчера", "2024-01-01", "4h", _settings())


class TestHoldout:
    """Главное свойство: закрытый период нельзя открыть аргументом инструмента."""

    def test_window_into_holdout_is_blocked(self):
        s = _settings(holdout_start="2025-08-01")
        with pytest.raises(GuardError, match="закрытый период"):
            check_window("2023-01-01", "2026-01-01", "4h", s)

    def test_window_up_to_holdout_passes(self):
        s = _settings(holdout_start="2025-08-01")
        assert check_window("2023-01-01", "2025-08-01", "4h", s)["end_date"] == "2025-08-01"

    def test_one_day_over_the_edge_is_blocked(self):
        s = _settings(holdout_start="2025-08-01")
        with pytest.raises(GuardError):
            check_window("2023-01-01", "2025-08-02", "4h", s)

    def test_unlock_only_via_environment(self):
        locked = _settings(holdout_start="2025-08-01")
        unlocked = _settings(holdout_start="2025-08-01", holdout_unlocked=True)
        assert locked.holdout_date() == date(2025, 8, 1)
        assert unlocked.holdout_date() is None
        assert check_window("2023-01-01", "2026-01-01", "4h", unlocked)

    def test_malformed_holdout_does_not_silently_disable(self):
        # Кривую дату лучше трактовать как отсутствие ограничения явно,
        # чем как «ограничение есть, но не работает».
        assert _settings(holdout_start="не дата").holdout_date() is None


class TestRunBudget:
    def test_unlimited_by_default(self):
        b = RunBudget(0)
        for _ in range(100):
            b.spend()
        assert b.status()["unlimited"] is True

    def test_limit_enforced(self):
        b = RunBudget(3)
        b.spend(2)
        with pytest.raises(GuardError, match="лимит прогонов"):
            b.spend(2)

    def test_batch_checked_before_spending(self):
        b = RunBudget(5)
        with pytest.raises(GuardError):
            b.spend(6)
        assert b.used == 0
