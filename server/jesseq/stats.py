"""
Поправка результата на число попыток.

Суть проблемы. Если перебрать сто вариантов стратегии, лучший из них покажет
высокий Sharpe даже когда ни один вариант не содержит преимущества — это
просто максимум из ста случайных величин. Сравнивать наблюдённый Sharpe надо
не с нулём, а с тем, какого максимума следует ожидать от такого же перебора
заведомо бесполезных вариантов.

Реализовано без внешних зависимостей: нужна только обратная функция
нормального распределения.
"""

from __future__ import annotations

import math

EULER_MASCHERONI = 0.5772156649015329


def norm_ppf(p: float) -> float:
    """
    Квантиль стандартного нормального распределения.

    Рациональная аппроксимация Акклама, точность около 1e-9 — с запасом для
    задачи, где входные данные известны куда грубее.
    """
    if not 0.0 < p < 1.0:
        raise ValueError(f"p должно быть в (0,1), получено {p}")

    a = (-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00)
    b = (-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
         3.754408661907416e00)

    p_low, p_high = 0.02425, 1 - 0.02425

    if p < p_low:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p > p_high:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )

    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1
    )


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def sharpe_standard_error(sharpe: float, observations: int) -> float:
    """
    Разброс оценки Sharpe при отсутствии преимущества.

    Классическое приближение Лоу: SE ≈ sqrt((1 + SR²/2) / T). Нужен как
    оценка разброса, когда фактического разброса по попыткам нет.
    """
    if observations < 2:
        return float("nan")
    return math.sqrt((1 + 0.5 * sharpe * sharpe) / observations)


def expected_max_sharpe(trials: int, sharpe_std: float) -> float:
    """
    Какого максимума Sharpe ждать от `trials` попыток без преимущества.

    Формула из работ по deflated Sharpe ratio: максимум выборки из
    независимых нормальных величин растёт как корень из логарифма числа
    попыток. Сто попыток дают ожидаемый максимум примерно 2.5 стандартных
    отклонения — на глаз это выглядит как отличная стратегия.
    """
    if trials < 2 or not math.isfinite(sharpe_std) or sharpe_std <= 0:
        return 0.0
    g = EULER_MASCHERONI
    term = (1 - g) * norm_ppf(1 - 1 / trials) + g * norm_ppf(1 - 1 / (trials * math.e))
    return sharpe_std * term


def deflated_sharpe(
    sharpe: float,
    trials: int,
    observations: int,
    sharpe_std: float | None = None,
) -> dict[str, float | str | bool]:
    """
    Сравнить наблюдённый Sharpe с ожидаемым максимумом от такого же перебора.

    `sharpe_std` — фактический разброс Sharpe по перебранным вариантам, если
    он известен (например, из кандидатов оптимизации). Если нет, берётся
    аналитическая оценка стандартной ошибки.
    """
    std = sharpe_std if (sharpe_std and sharpe_std > 0) else sharpe_standard_error(sharpe, observations)
    threshold = expected_max_sharpe(max(trials, 2), std)
    clears = sharpe > threshold

    if trials < 2:
        verdict = "перебора не было, поправка не требуется"
    elif clears:
        verdict = (
            f"Sharpe {sharpe:.2f} выше ожидаемого максимума от {trials} попыток "
            f"({threshold:.2f}) — перебором такой результат не объясняется"
        )
    else:
        verdict = (
            f"Sharpe {sharpe:.2f} НЕ превышает ожидаемого максимума от {trials} "
            f"попыток ({threshold:.2f}) — такой результат даёт и перебор "
            f"заведомо бесполезных вариантов"
        )

    return {
        "observed_sharpe": round(sharpe, 4),
        "trials": trials,
        "sharpe_dispersion_used": round(std, 4),
        "expected_max_from_trials": round(threshold, 4),
        "clears_threshold": clears,
        "verdict": verdict,
    }
