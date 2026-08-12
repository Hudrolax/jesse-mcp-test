"""
Клиент REST API Jesse 3.x.

Задачи слоя: аутентификация, сборка config (Jesse капризен к его форме),
схема «отправил → опрашиваю сессию до finished», внятные ошибки.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import requests

from jesseq.config import DEFAULT_WARMUP_CANDLES, Settings

logger = logging.getLogger("jesseq.client")

# Jesse читает config['env']['logging'] целиком и падает по KeyError, если
# ключа нет. Набор соответствует дефолту Jesse 3.0.5.
DEFAULT_LOGGING = {
    "strategy_execution": True,
    "order_submission": True,
    "order_cancellation": True,
    "order_execution": True,
    "position_opened": True,
    "position_increased": True,
    "position_reduced": True,
    "position_closed": True,
    "shorter_period_candles": False,
    "trading_candles": True,
    "balance_update": True,
    "exchange_ws_reconnection": True,
}

TERMINAL_STATUSES = {"finished", "stopped", "terminated", "error", "cancelled"}


class JesseError(Exception):
    """Ошибка обращения к Jesse."""


class JesseClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_url = settings.url.rstrip("/")
        self.session = requests.Session()
        self._authenticated = False

    # ------------------------------------------------------------------ auth

    def authenticate(self) -> None:
        if self._authenticated:
            return
        if self.settings.token:
            self.session.headers.update({"authorization": self.settings.token})
            self._authenticated = True
            return
        if not self.settings.password:
            raise JesseError("не задан ни JESSE_PASSWORD, ни JESSE_API_TOKEN")

        try:
            resp = requests.post(
                f"{self.base_url}/auth/login",
                json={"password": self.settings.password},
                timeout=10,
            )
        except requests.RequestException as e:
            raise JesseError(f"Jesse недоступен на {self.base_url}: {e}") from None

        if resp.status_code != 200:
            raise JesseError(f"аутентификация отклонена ({resp.status_code}): {resp.text[:200]}")

        token = resp.json().get("auth_token") or resp.json().get("token")
        if not token:
            raise JesseError(f"в ответе на login нет токена: {resp.text[:200]}")

        self.session.headers.update({"authorization": token})
        self._authenticated = True
        logger.info("аутентификация в Jesse пройдена")

    # ------------------------------------------------------------- транспорт

    def _request(self, method: str, path: str, *, timeout: float = 60, **kwargs) -> Any:
        self.authenticate()
        url = f"{self.base_url}{path}"
        try:
            resp = self.session.request(method, url, timeout=timeout, **kwargs)
        except requests.RequestException as e:
            raise JesseError(f"{method} {path}: {e}") from None

        if resp.status_code == 401:
            raise JesseError(f"{method} {path}: 401, токен недействителен")
        if resp.status_code >= 400:
            raise JesseError(f"{method} {path}: {resp.status_code} {resp.text[:300]}")
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            raise JesseError(f"{method} {path}: ответ не JSON: {resp.text[:200]}") from None

    def get(self, path: str, **kwargs) -> Any:
        return self._request("GET", path, **kwargs)

    def post(self, path: str, payload: dict | None = None, **kwargs) -> Any:
        return self._request("POST", path, json=payload or {}, **kwargs)

    # -------------------------------------------------------------- здоровье

    def health(self) -> dict[str, Any]:
        info: dict[str, Any] = {"url": self.base_url}
        try:
            self.authenticate()
            info["connected"] = True
        except JesseError as e:
            return {**info, "connected": False, "error": str(e)}

        try:
            general = self.post("/system/general-info/local", timeout=15)
            info["jesse_version"] = (general or {}).get("system_info", {}).get(
                "jesse_version"
            ) or (general or {}).get("jesse_version")
        except JesseError:
            info["jesse_version"] = None

        try:
            info["active_workers"] = self.post("/system/active-workers", timeout=15).get("data", [])
        except JesseError:
            info["active_workers"] = None

        return info

    # ---------------------------------------------------------------- свечи

    def existing_candles(self) -> list[dict[str, Any]]:
        return self.post("/candles/existing", timeout=30).get("data", [])

    def start_candle_import(self, exchange: str, symbol: str, start_date: str) -> str:
        import_id = str(uuid.uuid4())
        self.post(
            "/candles/import",
            {
                "id": import_id,
                "exchange": exchange,
                "symbol": symbol,
                "start_date": start_date,
            },
            timeout=30,
        )
        return import_id

    def candle_import_running(self, import_id: str) -> bool:
        workers = self.post("/system/active-workers", timeout=15).get("data", []) or []
        return import_id in workers

    # ------------------------------------------------------------ стратегии

    def list_strategies(self) -> list[str]:
        # Jesse отдаёт содержимое каталога как есть, включая служебные папки.
        names = self.get("/strategy/all", timeout=30).get("strategies", [])
        return sorted(n for n in names if not n.startswith(("_", ".")))

    def read_strategy(self, name: str) -> str:
        data = self.post("/strategy/get", {"name": name}, timeout=30)
        content = data.get("content") or data.get("code") or data.get("strategy")
        if content is None:
            raise JesseError(f"в ответе нет кода стратегии {name!r}: {str(data)[:200]}")
        return content

    def write_strategy(self, name: str, content: str) -> dict[str, Any]:
        return self.post("/strategy/save", {"name": name, "content": content}, timeout=30)

    # -------------------------------------------------------------- бэктест

    def build_config(
        self,
        exchange: str,
        exchange_type: str,
        balance: float,
        fee: float,
        leverage: int,
        warmup_candles: int = DEFAULT_WARMUP_CANDLES,
    ) -> dict[str, Any]:
        """
        Собрать config в форме, которую ждёт jesse.config.set_config.

        Пропуск ключа 'logging' роняет воркер Jesse с KeyError уже после
        приёма запроса — на этом легко потерять час.
        """
        entry: dict[str, Any] = {
            "name": exchange,
            "type": exchange_type,
            "balance": float(balance),
            "fee": float(fee),
        }
        if exchange_type == "futures":
            entry["futures_leverage"] = int(leverage)
            entry["futures_leverage_mode"] = "cross"

        return {
            "warm_up_candles": int(warmup_candles),
            "logging": dict(DEFAULT_LOGGING),
            "exchanges": {exchange: entry},
        }

    @staticmethod
    def encode_hyperparameters(values: dict[str, Any]) -> str:
        """
        Закодировать гиперпараметры так, как их ждёт Jesse.

        В маршруте поле `hyperparameters` — строка (DNA). Jesse (helpers.dna_to_hp)
        сначала пробует разобрать её как base64 от JSON и только при неудаче
        откатывается на legacy-кодирование символами. Base64 от JSON — путь,
        который позволяет задать произвольный набор значений.
        """
        import base64
        import json as _json

        raw = _json.dumps(values, separators=(",", ":")).encode()
        return base64.b64encode(raw).decode()

    def build_research_config(
        self,
        exchange: str,
        exchange_type: str,
        balance: float,
        fee: float,
        leverage: int,
        warmup_candles: int = DEFAULT_WARMUP_CANDLES,
        **extra: Any,
    ) -> dict[str, Any]:
        """
        Config для оптимизации, Monte Carlo и теста значимости.

        Форма ОТЛИЧАЕТСЯ от бэктестовой: здесь `exchange` — одиночный словарь,
        а не map `exchanges`, ключа `logging` нет. Подсунуть сюда бэктестовый
        config — получить KeyError: 'exchange' внутри воркера. Поля
        futures_leverage/mode Optimizer читает безусловно, поэтому для spot
        их тоже кладём.
        """
        entry: dict[str, Any] = {
            "balance": float(balance),
            "fee": float(fee),
            "type": exchange_type,
            "futures_leverage": int(leverage),
            "futures_leverage_mode": "cross",
        }
        return {"warm_up_candles": int(warmup_candles), "exchange": entry, **extra}

    # ------------------------------------------------- исследовательские прогоны

    def submit_optimization(self, payload: dict[str, Any]) -> str:
        self.post("/optimization", payload, timeout=60)
        return payload["id"]

    def get_optimization_session(self, session_id: str) -> dict[str, Any] | None:
        try:
            data = self.post(f"/optimization/sessions/{session_id}", timeout=60)
        except JesseError as e:
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
        return data.get("session", data)

    def submit_monte_carlo(self, payload: dict[str, Any]) -> str:
        self.post("/monte-carlo", payload, timeout=60)
        return payload["id"]

    def get_monte_carlo_session(self, session_id: str) -> dict[str, Any] | None:
        try:
            data = self.post(f"/monte-carlo/sessions/{session_id}", timeout=60)
        except JesseError as e:
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
        return data.get("session", data)

    def submit_significance_test(self, payload: dict[str, Any]) -> str:
        self.post("/significance-test", payload, timeout=60)
        return payload["id"]

    def get_significance_session(self, session_id: str) -> dict[str, Any] | None:
        try:
            data = self.post(f"/significance-test/sessions/{session_id}", timeout=60)
        except JesseError as e:
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
        return data.get("session", data)

    def wait_for_session(
        self,
        session_id: str,
        fetch,
        timeout: float,
        poll_interval: float | None = None,
        startup_grace: float = 30.0,
    ) -> dict[str, Any]:
        """
        Универсальный поллинг исследовательской сессии.

        `fetch` — метод, возвращающий сессию либо None, если её ещё нет.
        Логика та же, что у бэктеста: 404 в первые секунды — норма, но если
        сессии нет, а воркер уже исчез, значит прогон умер на старте.
        """
        interval = poll_interval or self.settings.poll_interval
        started = time.time()
        deadline = started + timeout

        while time.time() < deadline:
            session = fetch(session_id)
            if session is None:
                if time.time() - started > startup_grace and not self.is_worker_active(session_id):
                    raise JesseError(
                        f"прогон {session_id} завершился, не создав сессию — "
                        f"воркер Jesse упал на старте. Смотри "
                        f"docker compose logs jesse --tail 50"
                    )
                time.sleep(interval)
                continue
            if session.get("status") in TERMINAL_STATUSES:
                return session
            time.sleep(interval)

        raise JesseError(f"сессия {session_id} не завершилась за {timeout:.0f} с")

    def submit_backtest(self, payload: dict[str, Any]) -> str:
        self.post("/backtest", payload, timeout=60)
        return payload["id"]

    def get_backtest_session(self, session_id: str) -> dict[str, Any] | None:
        """Сессия бэктеста, либо None если её ещё (или уже) нет."""
        try:
            data = self.post(f"/backtest/sessions/{session_id}", timeout=60)
        except JesseError as e:
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
        return data.get("session", data)

    def is_worker_active(self, worker_id: str) -> bool:
        try:
            workers = self.post("/system/active-workers", timeout=15).get("data", []) or []
        except JesseError:
            return True  # не смогли проверить — считаем, что ещё жив
        return worker_id in workers

    def wait_for_backtest(
        self,
        session_id: str,
        poll_interval: float | None = None,
        timeout: float | None = None,
        startup_grace: float = 20.0,
    ) -> dict[str, Any]:
        """
        Опрашивать сессию, пока она не придёт в терминальный статус.

        Запись сессии появляется не мгновенно, поэтому 404 в первые секунды —
        норма. Но если её всё ещё нет, а воркер уже пропал из активных, значит
        прогон умер до создания сессии (обычно на валидации конфига) — об этом
        надо сказать прямо, а не отдавать наверх 404.
        """
        interval = poll_interval or self.settings.poll_interval
        started = time.time()
        deadline = started + (timeout or self.settings.poll_timeout)

        while time.time() < deadline:
            session = self.get_backtest_session(session_id)

            if session is None:
                waited = time.time() - started
                if waited > startup_grace and not self.is_worker_active(session_id):
                    raise JesseError(
                        f"прогон {session_id} завершился, не создав сессию — "
                        f"воркер Jesse упал на старте. Обычные причины: нет свечей "
                        f"на запрошенном окне (с учётом прогрева) или стратегия не "
                        f"импортируется. Подробности в логе контейнера: "
                        f"docker compose logs jesse --tail 50"
                    )
                time.sleep(interval)
                continue

            if session.get("status") in TERMINAL_STATUSES:
                return session
            time.sleep(interval)

        raise JesseError(
            f"бэктест {session_id} не завершился за "
            f"{timeout or self.settings.poll_timeout:.0f} с"
        )
