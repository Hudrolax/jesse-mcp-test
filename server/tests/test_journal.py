"""Тесты реестра экспериментов."""

from __future__ import annotations

import pytest

from jesseq.journal import Journal, JournalError

GOOD_HYPOTHESIS = "Пробой канала Боллинджера по тренду даёт преимущество над удержанием позиции"
GOOD_CRITERIA = "Sharpe выше эталона при просадке не глубже эталонной, иначе гипотеза отвергается"


@pytest.fixture
def journal(tmp_path) -> Journal:
    return Journal(tmp_path / "exp")


class TestPreRegistration:
    def test_opens_with_proper_hypothesis(self, journal):
        event = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)
        assert journal.active()["experiment_id"] == event["experiment_id"]

    def test_rejects_empty_hypothesis(self, journal):
        with pytest.raises(JournalError, match="содержательно"):
            journal.open_experiment("проверим", GOOD_CRITERIA)

    def test_rejects_vague_criteria(self, journal):
        """Критерий успеха — главное, что должно быть записано заранее."""
        with pytest.raises(JournalError, match="критерий успеха"):
            journal.open_experiment(GOOD_HYPOTHESIS, "будет лучше")

    def test_two_open_experiments_forbidden(self, journal):
        journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)
        with pytest.raises(JournalError, match="уже открыт"):
            journal.open_experiment(GOOD_HYPOTHESIS + " ещё", GOOD_CRITERIA)

    def test_can_open_again_after_close(self, journal):
        first = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.close_experiment(first, "Гипотеза не подтвердилась на проверочном окне", "rejected")
        assert journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)


class TestAttemptCounting:
    """Число попыток считает инструмент — самоотчёту агента тут доверять нельзя."""

    def test_backtest_counts_as_one(self, journal):
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("backtest", ok=True, params={}, attempts=1)
        assert journal.attempts(exp)["attempts"] == 1

    def test_optimization_counts_every_trial(self, journal):
        """
        Оптимизация из 120 trials — это 120 проверенных вариантов, а не один
        вызов. Иначе поправка на множественные сравнения занижена в сто раз.
        """
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("optimize", ok=True, params={}, attempts=120)
        assert journal.attempts(exp)["attempts"] == 120

    def test_robustness_checks_do_not_inflate(self, journal):
        """Monte Carlo ничего не выбирает, поэтому перебором не считается."""
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("monte_carlo", ok=True, params={}, attempts=0)
        counts = journal.attempts(exp)
        assert counts["runs"] == 1
        assert counts["attempts"] == 0

    def test_failed_runs_counted_separately(self, journal):
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("backtest", ok=False, params={}, attempts=1)
        counts = journal.attempts(exp)
        assert counts["attempts"] == 0
        assert counts["failed_runs"] == 1

    def test_runs_outside_experiment_are_dropped(self, journal):
        journal.record_run("backtest", ok=True, params={}, attempts=1)
        assert journal.active() is None

    def test_counts_do_not_leak_between_experiments(self, journal):
        first = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("optimize", ok=True, params={}, attempts=50)
        journal.close_experiment(first, "Проверочное окно не подтвердило результат", "rejected")

        second = journal.open_experiment(GOOD_HYPOTHESIS + " (вариант 2)", GOOD_CRITERIA)[
            "experiment_id"
        ]
        journal.record_run("backtest", ok=True, params={}, attempts=1)

        assert journal.attempts(first)["attempts"] == 50
        assert journal.attempts(second)["attempts"] == 1


class TestClosing:
    def test_outcome_must_be_known_value(self, journal):
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        with pytest.raises(JournalError, match="outcome"):
            journal.close_experiment(exp, "Достаточно длинный вывод про результат", "успех")

    def test_cannot_close_a_different_experiment(self, journal):
        journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)
        with pytest.raises(JournalError, match="открыт эксперимент"):
            journal.close_experiment("deadbeef", "Достаточно длинный вывод про результат", "rejected")

    def test_conclusion_must_be_substantive(self, journal):
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        with pytest.raises(JournalError, match="содержательно"):
            journal.close_experiment(exp, "не вышло", "rejected")


class TestAppendOnly:
    def test_history_is_not_rewritten(self, journal):
        """
        Журнал только дописывается: закрытие не стирает прогоны, а прошлые
        эксперименты остаются видны целиком.
        """
        exp = journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)["experiment_id"]
        journal.record_run("backtest", ok=True, params={"n": 1}, attempts=1)
        journal.close_experiment(exp, "Результат не отличим от эталона на проверке", "rejected")

        lines = journal.path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 3
        assert journal.attempts(exp)["attempts"] == 1

    def test_corrupt_line_does_not_break_reading(self, journal):
        journal.open_experiment(GOOD_HYPOTHESIS, GOOD_CRITERIA)
        with journal.path.open("a", encoding="utf-8") as fh:
            fh.write("это не json\n")
        assert journal.active() is not None
