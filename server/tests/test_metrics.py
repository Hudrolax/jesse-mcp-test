"""
Тесты работы с метриками и сделками.

Каждый тест здесь соответствует конкретному классу ошибок, на котором
сломался jesse-mcp: угаданное имя ключа, молчаливый null, кривая капитала
из нулей, проигнорированные гиперпараметры.
"""

from __future__ import annotations

from jesseq import metrics as m


class TestMetricsExtraction:
    def test_full_set_reports_nothing_missing(self):
        session = {"metrics": {name: 1.0 for name in m.JESSE_METRICS}}
        got = m.extract_metrics(session)
        assert len(got["metrics"]) == 44
        assert got["metrics_missing"] == []

    def test_missing_metric_is_named_not_hidden(self):
        """
        jesse-mcp читал metrics.get("win_rate_long"), а ключ Jesse —
        "win_rate_longs", и всегда возвращал null. Пропуск должен быть виден.
        """
        metrics = {name: 1.0 for name in m.JESSE_METRICS}
        del metrics["win_rate_longs"]
        got = m.extract_metrics({"metrics": metrics})
        assert "win_rate_longs" in got["metrics_missing"]

    def test_new_metric_from_future_jesse_is_flagged(self):
        session = {"metrics": {**{n: 1.0 for n in m.JESSE_METRICS}, "brand_new": 5}}
        assert m.extract_metrics(session)["metrics_unexpected"] == ["brand_new"]

    def test_empty_metrics_do_not_pretend_to_be_zeros(self):
        got = m.extract_metrics({})
        assert got["metrics"] == {}
        assert len(got["metrics_missing"]) == 44


class TestTrades:
    def test_pnl_alias_added_without_losing_original(self):
        """Jesse отдаёт PNL, потребителю удобнее pnl. Нужны оба."""
        out = m.normalize_trade({"PNL": -12.5, "PNL_percentage": -0.3, "type": "long"})
        assert out["pnl"] == -12.5
        assert out["PNL"] == -12.5
        assert out["pnl_percentage"] == -0.3

    def test_unknown_fields_preserved(self):
        out = m.normalize_trade({"PNL": 1, "какое_то_поле": "значение"})
        assert out["какое_то_поле"] == "значение"


class TestEquityCurve:
    def test_curve_uses_equity_key(self):
        """
        risk_analyzer в jesse-mcp читает значение только из value/equity,
        а точку с другим ключом молча считает нулём. Ключ должен быть
        именно `equity`.
        """
        curve = m.equity_from_trades([{"PNL": 100, "opened_at": 1, "closed_at": 2}], 10_000)
        assert all("equity" in point for point in curve)

    def test_balance_accumulates_in_close_order(self):
        trades = [
            {"PNL": 100, "opened_at": 1, "closed_at": 30},
            {"PNL": -50, "opened_at": 2, "closed_at": 10},
        ]
        curve = m.equity_from_trades(trades, 1000)
        assert [p["equity"] for p in curve] == [1000, 950, 1050]

    def test_no_trades_gives_empty_curve_not_flat_line(self):
        assert m.equity_from_trades([], 10_000) == []


class TestAppliedHyperparameters:
    def test_pairs_parsed(self):
        session = {"hyperparameters": [["DNA", ""], ["atr_mult", 2.0], ["bb_period", 20]]}
        got = m.applied_hyperparameters(session)
        assert got == {"DNA": "", "atr_mult": 2.0, "bb_period": 20}

    def test_mismatch_detected(self):
        """
        Jesse 3.0.5 отбрасывает параметры маршрута, и перебор превращается
        в несколько одинаковых прогонов. Расхождение обязано всплыть.
        """
        diff = m.hyperparameters_mismatch({"atr_mult": 1.5}, {"atr_mult": 2.0})
        assert diff["atr_mult"] == {"requested": 1.5, "applied": 2.0}

    def test_match_gives_no_diff(self):
        assert m.hyperparameters_mismatch({"atr_mult": 2.0}, {"atr_mult": 2.0}) == {}

    def test_int_float_equivalence_is_not_a_mismatch(self):
        assert m.hyperparameters_mismatch({"bb_period": 20}, {"bb_period": 20.0}) == {}

    def test_unknown_parameter_reported(self):
        diff = m.hyperparameters_mismatch({"опечатка": 1}, {"atr_mult": 2.0})
        assert diff["опечатка"]["note"] == "нет такого параметра"
