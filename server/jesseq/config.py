"""Конфигурация jesseq: подключение к Jesse и правила исследования."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date

# Сколько свечей Jesse прогревает перед стартом окна. Значение по умолчанию
# самого Jesse (config['env']['data']['warmup_candles_num']).
DEFAULT_WARMUP_CANDLES = 240

TIMEFRAME_MINUTES: dict[str, int] = {
    "1m": 1,
    "3m": 3,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "45m": 45,
    "1h": 60,
    "2h": 120,
    "3h": 180,
    "4h": 240,
    "6h": 360,
    "8h": 480,
    "12h": 720,
    "1D": 1440,
    "3D": 4320,
    "1W": 10080,
}


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Настройки сервера. Читаются из окружения один раз при старте."""

    url: str = field(default_factory=lambda: os.environ.get("JESSE_URL", "http://localhost:9000"))
    password: str = field(default_factory=lambda: os.environ.get("JESSE_PASSWORD", ""))
    token: str = field(default_factory=lambda: os.environ.get("JESSE_API_TOKEN", ""))
    strategies_path: str = field(
        default_factory=lambda: os.environ.get("JESSE_STRATEGIES_PATH", "")
    )

    # --- дисциплина исследования -------------------------------------------
    # Данные начиная с этой даты закрыты: backtest откажется брать окно,
    # которое её задевает. Снимается ТОЛЬКО перезапуском сервера с
    # JESSEQ_HOLDOUT_UNLOCKED=1 — параметра инструмента для этого нет,
    # чтобы агент не мог открыть hold-out сам.
    holdout_start: str = field(default_factory=lambda: os.environ.get("JESSEQ_HOLDOUT_START", ""))
    holdout_unlocked: bool = field(
        default_factory=lambda: _env_flag("JESSEQ_HOLDOUT_UNLOCKED", False)
    )

    # Потолок числа прогонов за сессию сервера. 0 — без ограничения.
    max_runs: int = field(default_factory=lambda: int(os.environ.get("JESSEQ_MAX_RUNS", "0")))

    # Прямой доступ к базе Jesse: нужен для проверки непрерывности истории.
    # REST-путь закрыт (/candles/get отвечает 500), а дыру внутри диапазона
    # Jesse на бэктесте не замечает.
    db_dsn: str = field(default_factory=lambda: os.environ.get("JESSEQ_DB_DSN", ""))

    # Куда писать журнал экспериментов (только дописывается).
    journal_dir: str = field(
        default_factory=lambda: os.environ.get("JESSEQ_JOURNAL_DIR", "out/experiments")
    )

    # Эталоны, которые compare добавляет к сравнению всегда.
    baselines: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            b.strip()
            for b in os.environ.get("JESSEQ_BASELINES", "BuyAndHold").split(",")
            if b.strip()
        )
    )

    # Значения по умолчанию для прогонов
    default_exchange: str = field(
        default_factory=lambda: os.environ.get("JESSEQ_EXCHANGE", "Binance Perpetual Futures")
    )
    default_balance: float = field(
        default_factory=lambda: float(os.environ.get("JESSEQ_BALANCE", "10000"))
    )
    default_fee: float = field(default_factory=lambda: float(os.environ.get("JESSEQ_FEE", "0.0005")))

    poll_interval: float = field(
        default_factory=lambda: float(os.environ.get("JESSEQ_POLL_INTERVAL", "2"))
    )
    poll_timeout: float = field(
        default_factory=lambda: float(os.environ.get("JESSEQ_POLL_TIMEOUT", "3600"))
    )

    def holdout_date(self) -> date | None:
        if not self.holdout_start or self.holdout_unlocked:
            return None
        try:
            return date.fromisoformat(self.holdout_start)
        except ValueError:
            return None


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
