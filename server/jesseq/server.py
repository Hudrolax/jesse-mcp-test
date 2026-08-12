"""
jesseq — тонкий MCP-слой между агентом и Jesse.

Никакой собственной аналитики: считает Jesse, слой отвечает за доступ,
корректность окна прогона и ограничители исследования.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastmcp import FastMCP

from jesseq import metrics as m
from jesseq import research
from jesseq import stats
from jesseq.candles import CandlesUnavailable, find_gaps
from jesseq.client import JesseClient, JesseError
from jesseq.config import DEFAULT_WARMUP_CANDLES, get_settings
from jesseq.guards import (
    GuardError,
    RunBudget,
    check_timeframe,
    check_window,
    parse_date,
    warmup_start,
)
from jesseq.journal import Journal, JournalError

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("jesseq")

mcp = FastMCP("jesseq")

_settings = get_settings()
_client = JesseClient(_settings)
_budget = RunBudget(_settings.max_runs)
_journal = Journal(_settings.journal_dir)


def _fail(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, **extra}


def _missing_candles_hint(session: dict[str, Any]) -> dict[str, Any] | None:
    """
    Разобрать отказ Jesse из-за нехватки свечей.

    Jesse точен, когда данных не хватает НА КРАЯХ окна: он называет дату,
    с которой нужно догрузить историю. Разрыв в середине диапазона он не
    замечает вовсе — это проверяет candles_check.
    """
    exception = session.get("exception") or ""
    traceback = session.get("traceback") or ""
    blob = f"{exception}\n{traceback}"
    if "CandlesNotFound" not in blob and "Missing candles" not in blob:
        return None
    return {
        "reason": "missing_candles",
        "detail": exception or blob[-600:],
        "hint": (
            "Догрузить историю через candles_ensure с датой из сообщения Jesse. "
            "Учти прогрев: Jesse требует свечи ДО начала окна."
        ),
    }


# =========================================================== диагностика


@mcp.tool
def jesse_health() -> dict[str, Any]:
    """
    Состояние стека: доступен ли Jesse, его версия, активные воркеры,
    режим hold-out и расход бюджета прогонов.

    Вызывай первым, если что-то ведёт себя странно.
    """
    info = _client.health()
    holdout = _settings.holdout_date()
    return {
        "ok": bool(info.get("connected")),
        **info,
        "holdout": {
            "start": _settings.holdout_start or None,
            "active": holdout is not None,
            "unlocked": _settings.holdout_unlocked,
        },
        "run_budget": _budget.status(),
    }


# ================================================================ свечи


@mcp.tool
def candles_coverage() -> dict[str, Any]:
    """
    Что лежит в базе: биржа, символ, границы диапазона.

    Границы — это min/max, наличие данных ВНУТРИ диапазона они не гарантируют,
    и Jesse на бэктесте разрыв тоже не заметит: проверено — прогон поверх
    пятидневной дыры завершился успешно и выдал Sharpe 5.4. Непрерывность
    проверяй отдельно, через candles_check.
    """
    try:
        return {"ok": True, "datasets": _client.existing_candles()}
    except JesseError as e:
        return _fail(str(e))


@mcp.tool
def candles_required_range(
    start_date: str,
    timeframe: str,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
) -> dict[str, Any]:
    """
    С какой даты нужны данные, чтобы прогон с start_date запустился.

    Jesse прогревает индикаторы на warmup_candles свечах ДО начала окна:
    на 4h при 240 свечах это 40 суток. Без них прогон падает уже в воркере.
    """
    try:
        start = parse_date(start_date, "start_date")
        minimum = warmup_start(start, timeframe, warmup_candles, margin=1)
        recommended = warmup_start(start, timeframe, warmup_candles, margin=2)
        minutes = check_timeframe(timeframe)
    except GuardError as e:
        return _fail(str(e))

    return {
        "ok": True,
        "start_date": start.isoformat(),
        "timeframe": timeframe,
        "warmup_candles": warmup_candles,
        "data_required_from": minimum.isoformat(),
        "data_recommended_from": recommended.isoformat(),
        "warmup_days": round(minutes * warmup_candles / 1440, 1),
        "note": (
            "data_required_from — строгий минимум. data_recommended_from — с запасом, "
            "который советует сам Jesse; бери его, если стратегия смотрит несколько "
            "таймфреймов: прогрев тогда считается по самому старшему."
        ),
    }


@mcp.tool
def candles_ensure(
    symbol: str,
    start_date: str,
    exchange: str = "",
    wait: bool = True,
    timeout_minutes: float = 180,
) -> dict[str, Any]:
    """
    Убедиться, что история с start_date есть; если нет — запустить импорт.

    Импорт минутных свечей идёт часами (порядок величины: год данных ≈ 15 мин).
    При wait=True инструмент ждёт завершения, при wait=False возвращает
    import_id, а прогресс смотри через candles_coverage.
    """
    exchange = exchange or _settings.default_exchange
    try:
        datasets = _client.existing_candles()
    except JesseError as e:
        return _fail(str(e))

    existing = next(
        (d for d in datasets if d.get("exchange") == exchange and d.get("symbol") == symbol),
        None,
    )
    if existing and existing.get("start_date", "9999") <= start_date:
        return {
            "ok": True,
            "action": "already_present",
            "dataset": existing,
        }

    try:
        import_id = _client.start_candle_import(exchange, symbol, start_date)
    except JesseError as e:
        return _fail(str(e))

    if not wait:
        return {
            "ok": True,
            "action": "import_started",
            "import_id": import_id,
            "note": "Прогресс смотри через candles_coverage.",
        }

    deadline = time.time() + timeout_minutes * 60
    while time.time() < deadline:
        time.sleep(15)
        try:
            if not _client.candle_import_running(import_id):
                break
        except JesseError:
            continue
    else:
        return _fail(
            f"импорт не уложился в {timeout_minutes:g} мин",
            import_id=import_id,
            hint="Импорт продолжается в фоне, следи через candles_coverage.",
        )

    try:
        datasets = _client.existing_candles()
    except JesseError as e:
        return _fail(str(e))

    return {
        "ok": True,
        "action": "imported",
        "import_id": import_id,
        "dataset": next(
            (d for d in datasets if d.get("exchange") == exchange and d.get("symbol") == symbol),
            None,
        ),
    }


@mcp.tool
def candles_check(
    symbol: str,
    start_date: str,
    end_date: str,
    exchange: str = "",
    max_gaps: int = 50,
) -> dict[str, Any]:
    """
    Проверить, что история свечей на отрезке сплошная.

    Обязательный шаг перед прогоном на новых данных. Jesse разрыв внутри
    диапазона НЕ обнаруживает: бэктест поверх пропуска завершается успешно
    и выдаёт правдоподобные метрики. Разрывы возникают, например, при
    параллельном импорте нескольких отрезков.

    Возвращает список разрывов с точностью до минуты. Проверяются минутные
    свечи — из них Jesse собирает все остальные таймфреймы.
    """
    exchange = exchange or _settings.default_exchange
    try:
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
    except GuardError as e:
        return _fail(str(e))

    try:
        report = find_gaps(_settings.db_dsn, exchange, symbol, start, end, max_gaps)
    except CandlesUnavailable as e:
        return _fail(str(e))
    except Exception as e:  # noqa: BLE001 — наружу нужна причина, а не трейс
        return _fail(f"проверка непрерывности не удалась: {e}")

    result = {
        "ok": True,
        "symbol": symbol,
        "exchange": exchange,
        "window": {"start_date": start.isoformat(), "end_date": end.isoformat()},
        **report,
    }
    if not report["continuous"]:
        result["warning"] = (
            f"история не сплошная: {report.get('gap_count', 0)} разрыв(ов), "
            f"пропущено минут: {report.get('missing_minutes_total', 0)}. "
            f"Бэктест на этом окне выполнится без ошибки, но результат будет "
            f"посчитан по неполным данным. Догрузи историю через candles_ensure."
        )
    return result


# =========================================================== стратегии


@mcp.tool
def strategy_list() -> dict[str, Any]:
    """Список стратегий, которые видит Jesse."""
    try:
        names = _client.list_strategies()
    except JesseError as e:
        return _fail(str(e))
    return {"ok": True, "strategies": names, "count": len(names)}


@mcp.tool
def strategy_read(name: str) -> dict[str, Any]:
    """Исходный код стратегии."""
    try:
        return {"ok": True, "name": name, "content": _client.read_strategy(name)}
    except JesseError as e:
        return _fail(str(e))


@mcp.tool
def strategy_write(name: str, content: str) -> dict[str, Any]:
    """
    Записать код стратегии (создать или перезаписать).

    Перед прогоном имеет смысл убедиться, что класс называется так же, как
    стратегия, и наследует jesse.strategies.Strategy.
    """
    if f"class {name}" not in content:
        return _fail(
            f"в коде нет класса {name}; Jesse ищет класс, совпадающий с именем стратегии"
        )
    try:
        _client.write_strategy(name, content)
    except JesseError as e:
        return _fail(str(e))
    return {"ok": True, "name": name, "bytes": len(content.encode())}


# ============================================================== бэктест


def _run_one_backtest(
    strategy: str,
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    exchange: str,
    starting_balance: float,
    fee: float,
    leverage: int,
    exchange_type: str,
    hyperparameters: dict[str, Any] | None,
    include_trades: bool,
    warmup_candles: int,
) -> dict[str, Any]:
    window = check_window(start_date, end_date, timeframe, _settings, warmup_candles)

    config = _client.build_config(
        exchange=exchange,
        exchange_type=exchange_type,
        balance=starting_balance,
        fee=fee,
        leverage=leverage,
        warmup_candles=warmup_candles,
    )

    route: dict[str, Any] = {
        "exchange": exchange,
        "symbol": symbol,
        "timeframe": timeframe,
        "strategy": strategy,
    }
    if hyperparameters:
        route["hyperparameters"] = _client.encode_hyperparameters(hyperparameters)

    payload = {
        "id": str(uuid.uuid4()),
        "exchange": exchange,
        "routes": [route],
        "data_routes": [],
        "config": config,
        "start_date": window["start_date"],
        "finish_date": window["end_date"],
        "debug_mode": False,
        "export_csv": False,
        "export_json": False,
        "export_chart": False,
        "fast_mode": True,
        "benchmark": True,
    }

    session_id = _client.submit_backtest(payload)
    session = _client.wait_for_backtest(session_id)

    result: dict[str, Any] = {
        "session_id": session_id,
        "status": session.get("status"),
        "strategy": strategy,
        "symbol": symbol,
        "timeframe": timeframe,
        "hyperparameters": hyperparameters,
        "window": window,
        "execution_duration": session.get("execution_duration"),
    }

    if session.get("status") != "finished":
        missing = _missing_candles_hint(session)
        result["ok"] = False
        result["error"] = "бэктест не завершился успешно"
        if missing:
            result["missing_candles"] = missing
        else:
            result["detail"] = (session.get("exception") or "")[:600]
        return result

    applied = m.applied_hyperparameters(session)
    result["hyperparameters_applied"] = applied

    # Jesse 3.0.5 в routes.set_routes создаёт Route(..., dna=None) — то есть
    # поле `hyperparameters` из маршрута молча отбрасывается, и прогон идёт
    # на значениях по умолчанию. Сверяем запрошенное с применённым, чтобы
    # не выдать за результат перебора четыре одинаковых прогона.
    if hyperparameters:
        diff = m.hyperparameters_mismatch(hyperparameters, applied)
        if diff:
            result["ok"] = False
            result["error"] = (
                "Jesse проигнорировал переданные гиперпараметры — прогон выполнен "
                "на значениях по умолчанию, результат не относится к запрошенному "
                "набору. В Jesse 3.0.5 бэктест по REST не принимает параметры "
                "маршрута. Менять значения нужно в самой стратегии либо через "
                "оптимизацию, которая перебирает их штатно."
            )
            result["hyperparameters_ignored"] = diff
            return result

    result["ok"] = True
    result.update(m.extract_metrics(session))
    result["summary"] = m.summarize(session)

    trades = session.get("trades") or []
    result["trades_count"] = len(trades)
    result["equity_curve"] = m.equity_from_trades(
        trades, (session.get("metrics") or {}).get("starting_balance", starting_balance)
    )
    if include_trades:
        result["trades"] = [m.normalize_trade(t) for t in trades]

    return result


@mcp.tool
def backtest(
    strategy: str,
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    hyperparameters: dict[str, Any] | None = None,
    include_trades: bool = False,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
) -> dict[str, Any]:
    """
    Прогнать стратегию на историческом окне и дождаться результата.

    Возвращает все 44 метрики Jesse (`metrics`), короткую сводку (`summary`)
    и кривую капитала по сделкам. Список недостающих метрик — в
    `metrics_missing`, пустой при исправном Jesse.

    Окно проверяется до отправки: даты, таймфрейм, наличие прогрева и
    попадание в закрытый период (hold-out). Если данных не хватает, отказ
    Jesse приходит структурно в `missing_candles`.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee

    try:
        _budget.spend(1)
        result = _run_one_backtest(
            strategy,
            symbol,
            timeframe,
            start_date,
            end_date,
            exchange,
            starting_balance,
            fee,
            leverage,
            exchange_type,
            hyperparameters,
            include_trades,
            warmup_candles,
        )
    except GuardError as e:
        return _fail(str(e))
    except JesseError as e:
        return _fail(str(e))

    _journal.record_run(
        "backtest",
        ok=bool(result.get("ok")),
        params={"strategy": strategy, "symbol": symbol, "timeframe": timeframe,
                "start_date": start_date, "end_date": end_date,
                "hyperparameters": hyperparameters},
        summary=result.get("summary"),
        attempts=1,
    )
    return result


@mcp.tool
def backtest_batch(
    strategy: str,
    symbols: list[str],
    timeframes: list[str],
    start_date: str,
    end_date: str,
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    variants: list[dict[str, Any]] | None = None,
    concurrency: int = 3,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
) -> dict[str, Any]:
    """
    Прогнать стратегию по сетке символов, таймфреймов и наборов параметров.

    `variants` — список словарей с гиперпараметрами; None означает один прогон
    на значениях по умолчанию. Число прогонов = symbols × timeframes × variants
    и списывается из бюджета целиком, поэтому сетку стоит держать небольшой:
    чем больше перебрано, тем менее осмысленен лучший результат.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee
    variant_list: list[dict[str, Any] | None] = list(variants) if variants else [None]

    combos = [
        (sym, tf, var) for sym in symbols for tf in timeframes for var in variant_list
    ]
    if not combos:
        return _fail("пустая сетка: нужны хотя бы один символ и один таймфрейм")

    try:
        _budget.spend(len(combos))
    except GuardError as e:
        return _fail(str(e), planned_runs=len(combos))

    def run(combo) -> dict[str, Any]:
        sym, tf, var = combo
        try:
            return _run_one_backtest(
                strategy, sym, tf, start_date, end_date, exchange,
                starting_balance, fee, leverage, exchange_type, var,
                False, warmup_candles,
            )
        except (GuardError, JesseError) as e:
            return {
                "ok": False, "error": str(e), "strategy": strategy,
                "symbol": sym, "timeframe": tf, "hyperparameters": var,
            }

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        results = list(pool.map(run, combos))

    ok = [r for r in results if r.get("ok")]
    _journal.record_run(
        "backtest_batch",
        ok=bool(ok),
        params={"strategy": strategy, "symbols": symbols, "timeframes": timeframes,
                "variants": len(variant_list), "start_date": start_date, "end_date": end_date},
        summary={"succeeded": len(ok), "failed": len(results) - len(ok)},
        attempts=len(combos),
    )
    ranked = sorted(
        ok, key=lambda r: (r.get("summary") or {}).get("sharpe_ratio") or float("-inf"), reverse=True
    )

    return {
        "ok": True,
        "runs": len(results),
        "succeeded": len(ok),
        "failed": len(results) - len(ok),
        "results": results,
        "ranking_by_sharpe": [
            {
                "symbol": r["symbol"],
                "timeframe": r["timeframe"],
                "hyperparameters": r.get("hyperparameters"),
                "summary": r.get("summary"),
            }
            for r in ranked
        ],
        "caution": (
            f"перебрано вариантов: {len(combos)}. Чем больше перебор, тем выше "
            f"шанс, что лидер таблицы — случайность, а не преимущество."
        ),
    }


# ====================================================== исследование


def _research_route(exchange: str, symbol: str, timeframe: str, strategy: str) -> dict[str, Any]:
    return {
        "exchange": exchange,
        "symbol": symbol,
        "timeframe": timeframe,
        "strategy": strategy,
    }


@mcp.tool
def optimize(
    strategy: str,
    symbol: str,
    timeframe: str,
    training_start: str,
    training_end: str,
    testing_start: str,
    testing_end: str,
    objective: str = "sharpe",
    trials_per_parameter: int = 30,
    best_candidates: int = 10,
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    cpu_cores: int = 3,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
    timeout_minutes: float = 90,
) -> dict[str, Any]:
    """
    Подобрать гиперпараметры стратегии на обучающем окне и сразу проверить
    их на отдельном проверочном — это и есть честный walk-forward.

    Перебор ведёт Optuna внутри Jesse по диапазонам из hyperparameters()
    стратегии. `trials_per_parameter` умножается на число параметров:
    у стратегии с 6 параметрами и значением 30 получится 180 прогонов.

    Главное в ответе — не лидер обучающей выборки, а поле `overfitting`:
    сколько кандидатов удержали результат на проверочном окне. Если ни один,
    подобранные параметры описывают прошлое, а не закономерность.

    Оба окна проверяются на попадание в hold-out.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee

    try:
        train_window = check_window(training_start, training_end, timeframe, _settings, warmup_candles)
        test_window = check_window(testing_start, testing_end, timeframe, _settings, warmup_candles)
    except GuardError as e:
        return _fail(str(e))

    payload = {
        "id": str(uuid.uuid4()),
        "exchange": exchange,
        "routes": [_research_route(exchange, symbol, timeframe, strategy)],
        "data_routes": [],
        "config": _client.build_research_config(
            exchange, exchange_type, starting_balance, fee, leverage, warmup_candles,
            trials=int(trials_per_parameter),
            objective_function=objective,
            best_candidates_count=int(best_candidates),
        ),
        "training_start_date": train_window["start_date"],
        "training_finish_date": train_window["end_date"],
        "testing_start_date": test_window["start_date"],
        "testing_finish_date": test_window["end_date"],
        "optimal_total": int(best_candidates),
        "fast_mode": True,
        "cpu_cores": int(cpu_cores),
        "state": {},
    }

    try:
        session_id = _client.submit_optimization(payload)
        session = _client.wait_for_session(
            session_id, _client.get_optimization_session, timeout=timeout_minutes * 60
        )
    except JesseError as e:
        return _fail(str(e))

    if session.get("status") != "finished":
        return {
            "ok": False,
            "session_id": session_id,
            "status": session.get("status"),
            "error": "оптимизация не завершилась успешно",
            "detail": str(session.get("exception") or "")[:600],
        }

    candidates = session.get("best_candidates") or []
    _journal.record_run(
        "optimize",
        ok=True,
        params={"strategy": strategy, "symbol": symbol, "timeframe": timeframe,
                "training": train_window, "testing": test_window, "objective": objective},
        summary={"best_score": session.get("best_score"),
                 "candidates": len(candidates)},
        # Каждый trial — проверенный вариант. Именно это число, а не единица,
        # должно попасть в поправку на множественные сравнения.
        attempts=int(session.get("total_trials") or 1),
    )
    return {
        "ok": True,
        "session_id": session_id,
        "strategy": strategy,
        "symbol": symbol,
        "timeframe": timeframe,
        "training_window": train_window,
        "testing_window": test_window,
        "objective": objective,
        "trials_completed": session.get("completed_trials"),
        "trials_total": session.get("total_trials"),
        "best_score": session.get("best_score"),
        "candidates": [research.candidate_view(c) for c in candidates],
        "overfitting": research.overfitting_report(candidates),
    }


@mcp.tool
def optimization_result(session_id: str) -> dict[str, Any]:
    """
    Забрать результат ранее запущенной оптимизации по её session_id.

    Нужен, если optimize упёрся в свой таймаут: сама оптимизация в Jesse
    при этом продолжается.
    """
    try:
        session = _client.get_optimization_session(session_id)
    except JesseError as e:
        return _fail(str(e))
    if session is None:
        return _fail(f"сессия {session_id} не найдена")

    candidates = session.get("best_candidates") or []
    return {
        "ok": session.get("status") == "finished",
        "session_id": session_id,
        "status": session.get("status"),
        "trials_completed": session.get("completed_trials"),
        "trials_total": session.get("total_trials"),
        "best_score": session.get("best_score"),
        "candidates": [research.candidate_view(c) for c in candidates],
        "overfitting": research.overfitting_report(candidates) if candidates else None,
    }


@mcp.tool
def monte_carlo(
    strategy: str,
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    scenarios: int = 200,
    resample: str = "candles",
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    cpu_cores: int = 3,
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
    timeout_minutes: float = 90,
) -> dict[str, Any]:
    """
    Прогнать стратегию по множеству синтетических вариантов истории.

    Отвечает на вопрос «результат — закономерность или удачная
    последовательность событий». `resample`: "candles" пересобирает саму
    историю цен (moving block bootstrap), "trades" перемешивает порядок
    сделок, "both" делает и то и другое.

    Считает Monte Carlo самого Jesse, а не собственная реализация.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee

    if resample not in {"candles", "trades", "both"}:
        return _fail('resample: допустимы "candles", "trades" или "both"')

    try:
        window = check_window(start_date, end_date, timeframe, _settings, warmup_candles)
    except GuardError as e:
        return _fail(str(e))

    payload = {
        "id": str(uuid.uuid4()),
        "exchange": exchange,
        "routes": [_research_route(exchange, symbol, timeframe, strategy)],
        "data_routes": [],
        "config": _client.build_research_config(
            exchange, exchange_type, starting_balance, fee, leverage, warmup_candles
        ),
        "start_date": window["start_date"],
        "finish_date": window["end_date"],
        "run_trades": resample in {"trades", "both"},
        "run_candles": resample in {"candles", "both"},
        "num_scenarios": int(scenarios),
        "fast_mode": True,
        "cpu_cores": int(cpu_cores),
        "pipeline_type": "moving_block_bootstrap",
        "pipeline_params": None,
        "state": {},
    }

    try:
        session_id = _client.submit_monte_carlo(payload)
        session = _client.wait_for_session(
            session_id, _client.get_monte_carlo_session, timeout=timeout_minutes * 60
        )
    except JesseError as e:
        return _fail(str(e))

    if session.get("status") != "finished":
        return {
            "ok": False,
            "session_id": session_id,
            "status": session.get("status"),
            "error": "Monte Carlo не завершился успешно",
            "detail": str(session.get("exception") or "")[:600],
        }

    results = research.monte_carlo_view(session)
    if not results:
        return {
            "ok": False,
            "session_id": session_id,
            "status": session.get("status"),
            "error": (
                "Jesse отчитался о завершении, но не вернул ни одной сводки. "
                "Пустой результат нельзя выдавать за успешный прогон."
            ),
            "session_keys": sorted(session),
        }

    _journal.record_run(
        "monte_carlo",
        ok=True,
        params={"strategy": strategy, "symbol": symbol, "timeframe": timeframe,
                "window": window, "scenarios": scenarios, "resample": resample},
        summary={"drawdown_warning": results.get("drawdown_warning")},
        # Проверка устойчивости ничего не выбирает, поэтому в счётчик
        # перебранных вариантов не идёт.
        attempts=0,
    )
    return {
        "ok": True,
        "session_id": session_id,
        "strategy": strategy,
        "symbol": symbol,
        "timeframe": timeframe,
        "window": window,
        "scenarios": scenarios,
        "resample": resample,
        "results": results,
    }


@mcp.tool
def significance_test(
    strategy: str,
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    simulations: int = 1000,
    variants_tried: int = 1,
    random_seed: int = 0,
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
    timeout_minutes: float = 90,
) -> dict[str, Any]:
    """
    Проверить, отличается ли результат стратегии от случайного.

    Jesse сравнивает правила стратегии со случайными входами на тех же
    данных. Стратегия, чей результат не отличим от случайного, бессмысленна
    независимо от того, насколько красив её бэктест.

    `variants_tried` — сколько вариантов стратегии было перебрано до этого
    прогона. Укажи честно: порог значимости делится на это число. Из двадцати
    случайных правил одно покажет p < 0.05 само по себе, и без поправки такой
    результат ничего не стоит.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee

    try:
        window = check_window(start_date, end_date, timeframe, _settings, warmup_candles)
    except GuardError as e:
        return _fail(str(e))

    payload: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "exchange": exchange,
        "routes": [_research_route(exchange, symbol, timeframe, strategy)],
        "data_routes": [],
        "config": _client.build_research_config(
            exchange, exchange_type, starting_balance, fee, leverage, warmup_candles
        ),
        "start_date": window["start_date"],
        "finish_date": window["end_date"],
        "n_simulations": int(simulations),
        "state": {},
    }
    if random_seed:
        payload["random_seed"] = int(random_seed)

    try:
        session_id = _client.submit_significance_test(payload)
        session = _client.wait_for_session(
            session_id, _client.get_significance_session, timeout=timeout_minutes * 60
        )
    except JesseError as e:
        return _fail(str(e))

    if session.get("status") != "finished":
        return {
            "ok": False,
            "session_id": session_id,
            "status": session.get("status"),
            "error": "тест значимости не завершился успешно",
            "detail": str(session.get("exception") or "")[:600],
        }

    results = research.significance_view(session, attempts=max(1, variants_tried))
    if not results:
        return {
            "ok": False,
            "session_id": session_id,
            "status": session.get("status"),
            "error": (
                "тест завершился, но p-value в ответе нет — пустой результат "
                "нельзя выдавать за успешный прогон"
            ),
            "session_keys": sorted(session),
        }

    _journal.record_run(
        "significance_test",
        ok=True,
        params={"strategy": strategy, "symbol": symbol, "timeframe": timeframe,
                "window": window, "simulations": simulations},
        summary={"p_value": results.get("p_value"), "verdict": results.get("verdict")},
        attempts=0,
    )
    return {
        "ok": True,
        "session_id": session_id,
        "strategy": strategy,
        "symbol": symbol,
        "timeframe": timeframe,
        "window": window,
        "simulations": simulations,
        "results": results,
    }


# ================================================= дисциплина эксперимента


@mcp.tool
def experiment_open(hypothesis: str, success_criteria: str) -> dict[str, Any]:
    """
    Открыть эксперимент: зафиксировать гипотезу и критерий успеха ДО прогонов.

    Это не формальность. Критерий, сформулированный после просмотра
    результатов, всегда выполняется — под любой исход находится объяснение.
    Записанный заранее, он делает опровержение возможным.

    Дальше все прогоны считаются автоматически, и `compare` использует это
    число для поправки на перебор. Самоотчёт агента тут не участвует.
    """
    try:
        event = _journal.open_experiment(hypothesis, success_criteria)
    except JournalError as e:
        return _fail(str(e))
    return {
        "ok": True,
        "experiment_id": event["experiment_id"],
        "hypothesis": event["hypothesis"],
        "success_criteria": event["success_criteria"],
        "note": "Все последующие прогоны записываются в этот эксперимент.",
    }


@mcp.tool
def experiment_status() -> dict[str, Any]:
    """Текущий открытый эксперимент и сколько вариантов уже перебрано."""
    current = _journal.active()
    if current is None:
        return {
            "ok": True,
            "active": None,
            "note": (
                "Открытого эксперимента нет. Прогоны не записываются, и поправку "
                "на перебор считать будет не от чего."
            ),
        }
    counts = _journal.attempts(current["experiment_id"])
    return {
        "ok": True,
        "active": {
            "experiment_id": current["experiment_id"],
            "hypothesis": current["hypothesis"],
            "success_criteria": current["success_criteria"],
            "opened_at": current["ts"],
            **counts,
        },
    }


@mcp.tool
def experiment_close(experiment_id: str, conclusion: str, outcome: str) -> dict[str, Any]:
    """
    Закрыть эксперимент выводом.

    `outcome`: "confirmed", "rejected" или "inconclusive". Сверься с
    критерием, записанным при открытии, а не с тем, что хочется увидеть
    сейчас. Отрицательный результат — полноценный результат: он избавляет
    от возврата к этой же идее через месяц.
    """
    try:
        event = _journal.close_experiment(experiment_id, conclusion, outcome)
    except JournalError as e:
        return _fail(str(e))
    return {
        "ok": True,
        "experiment_id": experiment_id,
        "outcome": event["outcome"],
        "runs": event.get("runs"),
        "attempts": event.get("attempts"),
    }


@mcp.tool
def experiment_list(limit: int = 20) -> dict[str, Any]:
    """История экспериментов: гипотезы, число попыток, выводы."""
    return {"ok": True, "experiments": _journal.experiments(limit)}


@mcp.tool
def compare(
    strategies: list[str],
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    exchange: str = "",
    starting_balance: float = 0,
    fee: float = -1,
    leverage: int = 1,
    exchange_type: str = "futures",
    warmup_candles: int = DEFAULT_WARMUP_CANDLES,
) -> dict[str, Any]:
    """
    Сравнить стратегии между собой и с эталонами на одном окне.

    К списку всегда добавляются эталоны из JESSEQ_BASELINES (по умолчанию
    BuyAndHold). Без них цифра доходности не значит ничего: на растущем
    рынке почти любая длинная позиция покажет прибыль.

    Sharpe лидера сравнивается с тем, какого максимума следует ожидать от
    уже сделанного числа попыток. Число попыток берётся из журнала
    эксперимента, а не из аргумента.
    """
    exchange = exchange or _settings.default_exchange
    starting_balance = starting_balance or _settings.default_balance
    fee = _settings.default_fee if fee < 0 else fee

    baselines = [b for b in _settings.baselines if b and b not in strategies]
    to_run = list(dict.fromkeys([*strategies, *baselines]))
    if not to_run:
        return _fail("нечего сравнивать: список стратегий пуст")

    try:
        _budget.spend(len(to_run))
    except GuardError as e:
        return _fail(str(e))

    rows: list[dict[str, Any]] = []
    for name in to_run:
        try:
            result = _run_one_backtest(
                name, symbol, timeframe, start_date, end_date, exchange,
                starting_balance, fee, leverage, exchange_type, None, False, warmup_candles,
            )
        except (GuardError, JesseError) as e:
            rows.append({"strategy": name, "ok": False, "error": str(e)})
            continue
        rows.append(
            {
                "strategy": name,
                "ok": result.get("ok", False),
                "is_baseline": name in baselines,
                "error": result.get("error"),
                "summary": result.get("summary"),
                "observations": result.get("trades_count"),
            }
        )

    good = [r for r in rows if r.get("ok") and r.get("summary")]
    if not good:
        return {"ok": False, "error": "ни один прогон не завершился успешно", "results": rows}

    def sharpe_of(row: dict[str, Any]) -> float:
        value = (row.get("summary") or {}).get("sharpe_ratio")
        return float(value) if isinstance(value, (int, float)) else float("-inf")

    ranked = sorted(good, key=sharpe_of, reverse=True)
    leader = ranked[0]
    best_baseline = max(
        (r for r in good if r.get("is_baseline")), key=sharpe_of, default=None
    )

    verdict_parts = []
    if best_baseline and leader.get("is_baseline"):
        verdict_parts.append(
            f"лучший результат показал эталон {best_baseline['strategy']} — "
            f"ни одна из проверяемых стратегий его не обошла"
        )
    elif best_baseline:
        gap = sharpe_of(leader) - sharpe_of(best_baseline)
        verdict_parts.append(
            f"лидер {leader['strategy']} обходит эталон "
            f"{best_baseline['strategy']} по Sharpe на {gap:.2f}"
        )

    counts = {"runs": 0, "attempts": 0}
    active = _journal.active()
    if active:
        counts = _journal.attempts(active["experiment_id"])

    dispersion = None
    sharpes = [sharpe_of(r) for r in good if math.isfinite(sharpe_of(r))]
    if len(sharpes) > 2:
        mean = sum(sharpes) / len(sharpes)
        dispersion = (sum((s - mean) ** 2 for s in sharpes) / (len(sharpes) - 1)) ** 0.5

    # Поправку применяем к лучшей ПРОВЕРЯЕМОЙ стратегии, а не к лидеру
    # таблицы: эталон никто не подбирал перебором, и «сдувать» его результат
    # числом попыток бессмысленно.
    tested = [r for r in good if not r.get("is_baseline")]
    subject = max(tested, key=sharpe_of) if tested else None
    haircut = (
        stats.deflated_sharpe(
            sharpe=sharpe_of(subject),
            trials=max(counts["attempts"], len(tested)),
            observations=max(int(subject.get("observations") or 0), 2),
            sharpe_std=dispersion,
        )
        if subject
        else None
    )

    result = {
        "ok": True,
        "window": {"start_date": start_date, "end_date": end_date},
        "symbol": symbol,
        "timeframe": timeframe,
        "results": rows,
        "ranking": [
            {
                "strategy": r["strategy"],
                "baseline": bool(r.get("is_baseline")),
                "summary": r["summary"],
            }
            for r in ranked
        ],
        "baseline_verdict": "; ".join(verdict_parts) or None,
        "attempts_from_journal": counts,
        "multiple_testing": (
            {"subject": subject["strategy"], **haircut} if haircut else None
        ),
    }
    if not active:
        result["warning"] = (
            "эксперимент не открыт — число попыток посчитано только по этому "
            "вызову, поправка на перебор занижена. Открой experiment_open."
        )

    _journal.record_run(
        "compare",
        ok=True,
        params={"strategies": to_run, "symbol": symbol, "timeframe": timeframe,
                "start_date": start_date, "end_date": end_date},
        summary={"leader": leader["strategy"], "leader_sharpe": sharpe_of(leader)},
        attempts=len(to_run),
    )
    return result
