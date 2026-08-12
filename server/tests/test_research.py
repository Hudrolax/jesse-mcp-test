"""Тесты разбора исследовательских прогонов."""

from __future__ import annotations

from jesseq import research


def _candidate(rank: str, train_sharpe: float, test_sharpe: float) -> dict:
    return {
        "rank": rank,
        "trial": f"Trial {rank}",
        "params": {"atr_mult": 2.0},
        "dna": "eyJ4IjogMX0=",
        "fitness": train_sharpe,
        "training_metrics": {"sharpe_ratio": train_sharpe, "total": 60},
        "testing_metrics": {"sharpe_ratio": test_sharpe, "total": 40},
    }


class TestOverfittingReport:
    def test_total_collapse_is_called_out(self):
        """Все кандидаты хороши на обучении и провалились на проверке."""
        cands = [_candidate("#1", 2.5, -0.9), _candidate("#2", 2.4, -0.4)]
        rep = research.overfitting_report(cands)
        assert rep["survived_out_of_sample"] == 0
        assert "описывают прошлое" in rep["verdict"]

    def test_partial_survival_is_flagged_as_unstable(self):
        cands = [_candidate("#1", 2.5, -0.9), _candidate("#2", 2.4, 0.8), _candidate("#3", 2.3, -0.2)]
        rep = research.overfitting_report(cands)
        assert rep["survived_out_of_sample"] == 1
        assert "неустойчив" in rep["verdict"]

    def test_leader_change_detected(self):
        """Лучший на обучении и лучший на проверке — разные кандидаты."""
        cands = [_candidate("#1", 2.9, 0.1), _candidate("#2", 2.1, 1.4)]
        rep = research.overfitting_report(cands)
        assert rep["best_by_train"]["rank"] == "#1"
        assert rep["best_by_test"]["rank"] == "#2"
        assert rep["leader_changed"] is True

    def test_no_leader_change_when_same(self):
        cands = [_candidate("#1", 2.9, 1.4), _candidate("#2", 2.1, 0.1)]
        assert research.overfitting_report(cands)["leader_changed"] is False

    def test_missing_testing_metrics_are_skipped_not_zeroed(self):
        cands = [_candidate("#1", 2.5, 1.0), {"rank": "#2", "training_metrics": {"sharpe_ratio": 2.0}}]
        rep = research.overfitting_report(cands)
        assert rep["total_candidates"] == 1

    def test_empty_input_says_so(self):
        assert research.overfitting_report([])["verdict"] == "нет данных для сравнения"


class TestMonteCarloView:
    def _session(self) -> dict:
        return {
            "trades_session": {
                "num_scenarios": 60,
                "completed_scenarios": 60,
                "summary_metrics": [
                    {"metric": "max_drawdown", "original": -28.7, "worst_5": -54.8,
                     "median": -31.8, "best_5": -18.6},
                ],
            },
            "candles_session": {
                "num_scenarios": 60,
                "completed_scenarios": 59,
                "pipeline_type": "moving_block_bootstrap",
                "summary_metrics": [
                    {"metric": "sharpe_ratio", "original": 1.36, "worst_5": 1.33,
                     "median": 2.27, "best_5": 3.38},
                ],
            },
        }

    def test_both_blocks_parsed(self):
        got = research.monte_carlo_view(self._session())
        assert got["by_trade_order"]["scenarios"] == 60
        assert got["by_price_history"]["pipeline"] == "moving_block_bootstrap"
        assert got["by_trade_order"]["metrics"]["max_drawdown"]["worst_5"] == -54.8

    def test_drawdown_warning_when_tail_is_much_worse(self):
        warning = research.monte_carlo_view(self._session())["drawdown_warning"]
        assert "54.8" in warning and "28.7" in warning

    def test_no_warning_when_tail_is_close(self):
        session = self._session()
        session["trades_session"]["summary_metrics"][0]["worst_5"] = -30.0
        session["candles_session"]["summary_metrics"] = []
        assert "drawdown_warning" not in research.monte_carlo_view(session)

    def test_empty_session_returns_empty_not_fake_zeros(self):
        """Пустой разбор должен быть пустым — сервер по нему вернёт ошибку."""
        assert research.monte_carlo_view({"status": "finished"}) == {}


class TestSignificanceView:
    def test_significant_without_multiple_comparisons(self):
        got = research.significance_view({"results": {"p_value": 0.042}}, attempts=1)
        assert got["threshold_used"] == 0.05
        assert "отличим от случайного" in got["verdict"]

    def test_same_p_value_fails_after_many_attempts(self):
        """
        Ключевая поправка: то же p = 0.042 после 120 перебранных вариантов
        уже ничего не доказывает.
        """
        got = research.significance_view({"results": {"p_value": 0.042}}, attempts=120)
        assert got["threshold_used"] < 0.001
        assert "недостаточно" in got["verdict"]

    def test_high_p_value_rejected(self):
        got = research.significance_view({"results": {"p_value": 0.4}}, attempts=1)
        assert "не отличим" in got["verdict"]

    def test_missing_p_value_gives_empty(self):
        assert research.significance_view({"results": {"annualized_return": 5}}) == {}
