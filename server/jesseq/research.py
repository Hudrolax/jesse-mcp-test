"""
Разбор результатов исследовательских прогонов Jesse.

Считает Jesse, здесь только приведение к удобному виду и то, чего Jesse
не делает сам: сравнение in-sample с out-of-sample.
"""

from __future__ import annotations

from typing import Any

from jesseq.metrics import HEADLINE_METRICS

# Метрики, у которых больше — лучше. Нужны, чтобы понимать направление
# деградации на out-of-sample.
HIGHER_IS_BETTER = {
    "net_profit_percentage",
    "annual_return",
    "sharpe_ratio",
    "sortino_ratio",
    "calmar_ratio",
    "omega_ratio",
    "serenity_index",
    "win_rate",
    "ratio_avg_win_loss",
}


def _brief(metrics: dict[str, Any] | None) -> dict[str, Any]:
    metrics = metrics or {}
    return {name: metrics.get(name) for name in HEADLINE_METRICS}


def candidate_view(candidate: dict[str, Any]) -> dict[str, Any]:
    """Кандидат оптимизации в компактном виде: параметры и обе выборки."""
    train = candidate.get("training_metrics") or {}
    test = candidate.get("testing_metrics") or {}
    return {
        "rank": candidate.get("rank"),
        "trial": candidate.get("trial"),
        "params": candidate.get("params"),
        "dna": candidate.get("dna"),
        "fitness": candidate.get("fitness"),
        "train": _brief(train),
        "test": _brief(test),
        "train_trades": train.get("total"),
        "test_trades": test.get("total"),
    }


def overfitting_report(candidates: list[dict[str, Any]], metric: str = "sharpe_ratio") -> dict[str, Any]:
    """
    Насколько результаты обучающей выборки повторились на проверочной.

    Это главный вывод оптимизации: параметры, подобранные на одном отрезке,
    почти всегда выглядят прекрасно на нём же. Значение имеет только то,
    что осталось на отрезке, который в подборе не участвовал.
    """
    rows = []
    for c in candidates:
        train = (c.get("training_metrics") or {}).get(metric)
        test = (c.get("testing_metrics") or {}).get(metric)
        if train is None or test is None:
            continue
        rows.append({"rank": c.get("rank"), "train": train, "test": test})

    if not rows:
        return {"metric": metric, "verdict": "нет данных для сравнения", "candidates": []}

    survived = [r for r in rows if r["test"] > 0] if metric in HIGHER_IS_BETTER else []
    best_test = max(rows, key=lambda r: r["test"])
    best_train = max(rows, key=lambda r: r["train"])

    if not survived:
        verdict = (
            f"ни один кандидат не удержал положительный {metric} вне обучающей выборки — "
            f"подобранные параметры описывают прошлое, а не закономерность"
        )
    elif len(survived) < len(rows) / 2:
        verdict = (
            f"вне обучающей выборки выжило {len(survived)} из {len(rows)} — "
            f"результат неустойчив, доверять лидеру таблицы нельзя"
        )
    else:
        verdict = (
            f"вне обучающей выборки выжило {len(survived)} из {len(rows)} — "
            f"устойчивость есть, но проверь размер выборки и число сделок"
        )

    return {
        "metric": metric,
        "verdict": verdict,
        "survived_out_of_sample": len(survived),
        "total_candidates": len(rows),
        "best_by_train": best_train,
        "best_by_test": best_test,
        "leader_changed": best_train["rank"] != best_test["rank"],
        "candidates": rows,
    }


def significance_view(session: dict[str, Any], attempts: int = 1) -> dict[str, Any]:
    """
    Разобрать тест значимости и перевести p-value в читаемый вывод.

    `attempts` — сколько вариантов стратегии было перебрано до этого прогона.
    При переборе порог значимости надо ужесточать (поправка Бонферрони):
    из двадцати случайных правил одно покажет p < 0.05 просто так.
    """
    raw = session.get("results") or session.get("metrics") or {}
    if not isinstance(raw, dict) or "p_value" not in raw:
        return {}

    p = float(raw["p_value"])
    threshold = 0.05 / max(1, attempts)

    if p < threshold:
        verdict = (
            f"p = {p:.3f} при пороге {threshold:.4f} — результат отличим от случайного"
        )
    elif p < 0.05:
        verdict = (
            f"p = {p:.3f} проходит обычный порог 0.05, но не поправленный на "
            f"{attempts} попыток ({threshold:.4f}) — этого недостаточно"
        )
    else:
        verdict = (
            f"p = {p:.3f} — результат не отличим от случайных входов на тех же "
            f"данных. Красивый бэктест при таком p ничего не значит."
        )

    return {
        **raw,
        "attempts_considered": attempts,
        "threshold_used": round(threshold, 5),
        "verdict": verdict,
        "note": (
            "p-value отвечает только на вопрос «отличимо ли от случайности», "
            "и ничего не говорит о том, сохранится ли преимущество в будущем."
        ),
    }


def _summary_rows(sub: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """summary_metrics приходит списком строк — переложить в словарь по метрике."""
    rows = (sub or {}).get("summary_metrics") or []
    out = {}
    for row in rows:
        name = row.get("metric")
        if name:
            out[name] = {
                "original": row.get("original"),
                "worst_5": row.get("worst_5"),
                "median": row.get("median"),
                "best_5": row.get("best_5"),
            }
    return out


def _drawdown_warning(rows: dict[str, dict[str, Any]]) -> str | None:
    """
    Сравнить фактическую просадку с худшими 5% сценариев.

    Практический смысл Monte Carlo по сделкам: те же сделки в другом порядке
    могли дать заметно более глубокую просадку. Планировать капитал надо по
    этой цифре, а не по той, что показал единственный исторический прогон.
    """
    dd = rows.get("max_drawdown")
    if not dd or dd.get("original") is None or dd.get("worst_5") is None:
        return None
    original, worst = abs(float(dd["original"])), abs(float(dd["worst_5"]))
    if worst <= original * 1.2:
        return None
    return (
        f"фактическая просадка {original:.1f}%, но в худших 5% сценариев — {worst:.1f}%. "
        f"Те же сделки в другом порядке дали бы просадку почти вдвое глубже; "
        f"рассчитывать риск нужно по худшему значению."
    )


def monte_carlo_view(session: dict[str, Any]) -> dict[str, Any]:
    """
    Разобрать сессию Monte Carlo.

    Jesse кладёт результаты в две подсессии: `trades_session` (перемешивание
    порядка сделок) и `candles_session` (пересборка самой истории цен).
    У каждой — сводка вида original / worst_5 / median / best_5.
    """
    trades = session.get("trades_session")
    candles = session.get("candles_session")

    trade_rows = _summary_rows(trades)
    candle_rows = _summary_rows(candles)

    out: dict[str, Any] = {}
    if trades:
        out["by_trade_order"] = {
            "scenarios": trades.get("completed_scenarios"),
            "requested": trades.get("num_scenarios"),
            "metrics": trade_rows,
            "note": (
                "Перемешивается порядок сделок. Итоговая доходность при этом не "
                "меняется по определению — смысл имеют только зависящие от пути "
                "метрики: просадка, Calmar, Sharpe."
            ),
        }
    if candles:
        out["by_price_history"] = {
            "scenarios": candles.get("completed_scenarios"),
            "requested": candles.get("num_scenarios"),
            "pipeline": candles.get("pipeline_type"),
            "metrics": candle_rows,
            "note": (
                "Пересобирается сама история цен. Блочный bootstrap сохраняет "
                "краткосрочную структуру, но разрушает длинные тренды, поэтому "
                "трендовые стратегии на синтетике часто выглядят иначе, чем на "
                "реальной истории — сравнивать стоит осторожно."
            ),
        }

    warning = _drawdown_warning(trade_rows) or _drawdown_warning(candle_rows)
    if warning:
        out["drawdown_warning"] = warning

    return out
