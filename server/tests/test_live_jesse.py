"""
Интеграционные тесты против живого Jesse.

Пропускаются, если Jesse не поднят. Именно эти тесты ловят дрейф API —
то, из-за чего jesse-mcp разошёлся с Jesse 3.x: пропавший ключ config,
переименованные метрики, изменившиеся эндпоинты. Юнит-тесты такое не видят.

Запуск: JESSE_PASSWORD=... pytest tests/test_live_jesse.py
"""

from __future__ import annotations

import os

import pytest

from jesseq.client import DEFAULT_LOGGING, JesseClient, JesseError
from jesseq.config import Settings
from jesseq.metrics import JESSE_METRICS

pytestmark = pytest.mark.integration

SYMBOL = os.environ.get("JESSEQ_TEST_SYMBOL", "BTC-USDT")
EXCHANGE = os.environ.get("JESSEQ_EXCHANGE", "Binance Perpetual Futures")


@pytest.fixture(scope="module")
def client() -> JesseClient:
    settings = Settings()
    if not (settings.password or settings.token):
        pytest.skip("не задан JESSE_PASSWORD / JESSE_API_TOKEN")
    c = JesseClient(settings)
    try:
        c.authenticate()
    except JesseError as e:
        pytest.skip(f"Jesse недоступен: {e}")
    return c


def test_health_reports_version(client: JesseClient):
    info = client.health()
    assert info["connected"] is True
    assert info["jesse_version"], "версия Jesse не определилась — изменился /system/general-info"


def test_strategy_list_excludes_service_dirs(client: JesseClient):
    names = client.list_strategies()
    assert names, "Jesse не видит ни одной стратегии"
    assert not any(n.startswith(("_", ".")) for n in names)


def test_config_carries_logging_key(client: JesseClient):
    """
    Пропуск config['logging'] роняет воркер Jesse уже после приёма запроса
    (KeyError: 'logging'), и наружу это выглядит как молчаливо умерший прогон.
    """
    config = client.build_config(EXCHANGE, "futures", 10_000, 0.0005, 1)
    assert set(config["logging"]) == set(DEFAULT_LOGGING)
    assert config["exchanges"][EXCHANGE]["futures_leverage_mode"] == "cross"
    assert "warm_up_candles" in config


def test_spot_config_has_no_leverage_fields(client: JesseClient):
    config = client.build_config(EXCHANGE, "spot", 10_000, 0.001, 1)
    assert "futures_leverage" not in config["exchanges"][EXCHANGE]


def test_backtest_returns_all_44_metrics(client: JesseClient):
    """
    Контракт с Jesse: набор метрик фиксирован. Если тест упал — Jesse
    переименовал или добавил метрику, и JESSE_METRICS надо обновить,
    а не подстраивать чтение под угаданные имена.
    """
    import uuid

    datasets = client.existing_candles()
    have = next(
        (d for d in datasets if d.get("symbol") == SYMBOL and d.get("exchange") == EXCHANGE),
        None,
    )
    if not have:
        pytest.skip(f"нет свечей {SYMBOL} на {EXCHANGE}")

    payload = {
        "id": str(uuid.uuid4()),
        "exchange": EXCHANGE,
        "routes": [
            {
                "exchange": EXCHANGE,
                "symbol": SYMBOL,
                "timeframe": "4h",
                "strategy": client.list_strategies()[0],
            }
        ],
        "data_routes": [],
        "config": client.build_config(EXCHANGE, "futures", 10_000, 0.0005, 1),
        "start_date": "2023-06-01",
        "finish_date": "2023-09-01",
        "debug_mode": False,
        "export_csv": False,
        "export_json": False,
        "export_chart": False,
        "fast_mode": True,
        "benchmark": True,
    }

    session_id = client.submit_backtest(payload)
    session = client.wait_for_backtest(session_id, timeout=600)

    assert session["status"] == "finished", session.get("exception")
    missing = [name for name in JESSE_METRICS if name not in (session.get("metrics") or {})]
    assert not missing, f"Jesse больше не отдаёт метрики: {missing}"
