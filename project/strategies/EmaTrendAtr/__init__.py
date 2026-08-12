"""
EmaTrendAtr — базовая трендовая стратегия (эталон для сравнения).

Нужна как точка отсчёта: любая более сложная стратегия должна обыгрывать
этот примитив, иначе сложность не оправдана.

Правила (таймфрейм 4h, BTC-USDT):
  Вход в лонг  : EMA(fast) пересекает EMA(slow) снизу вверх.
  Вход в шорт  : EMA(fast) пересекает EMA(slow) сверху вниз.
  Стоп         : atr_mult * ATR(atr_period) от цены входа.
  Выход        : обратное пересечение EMA или стоп.
  Риск         : risk_pct % депозита на сделку.
"""

import jesse.indicators as ta
from jesse.strategies import Strategy
from jesse import utils


class EmaTrendAtr(Strategy):
    # ------------------------------------------------------------------ индикаторы

    @property
    def ema_fast(self):
        return ta.ema(self.candles, period=self.hp["fast_period"], sequential=True)

    @property
    def ema_slow(self):
        return ta.ema(self.candles, period=self.hp["slow_period"], sequential=True)

    @property
    def atr(self) -> float:
        return ta.atr(self.candles, period=self.hp["atr_period"])

    # ------------------------------------------------------------------ вспомогательное

    @property
    def _enough_data(self) -> bool:
        return len(self.candles) > self.hp["slow_period"] + 5

    def _qty(self, entry: float, stop: float) -> float:
        if stop == entry:
            return 0
        qty = utils.risk_to_qty(
            self.available_margin,
            self.hp["risk_pct"],
            entry,
            stop,
            fee_rate=self.fee_rate,
        )
        cap = (self.available_margin * 0.95) / entry
        return min(qty, cap)

    # ------------------------------------------------------------------ сигналы входа

    def should_long(self) -> bool:
        if not self._enough_data:
            return False
        f, s = self.ema_fast, self.ema_slow
        return f[-2] <= s[-2] and f[-1] > s[-1]

    def should_short(self) -> bool:
        if not self._enough_data:
            return False
        f, s = self.ema_fast, self.ema_slow
        return f[-2] >= s[-2] and f[-1] < s[-1]

    def should_cancel_entry(self) -> bool:
        return True

    # ------------------------------------------------------------------ исполнение

    def go_long(self):
        entry = self.price
        stop = entry - self.hp["atr_mult"] * self.atr
        qty = self._qty(entry, stop)
        if qty <= 0:
            return
        self.buy = qty, entry
        self.stop_loss = qty, stop

    def go_short(self):
        entry = self.price
        stop = entry + self.hp["atr_mult"] * self.atr
        qty = self._qty(entry, stop)
        if qty <= 0:
            return
        self.sell = qty, entry
        self.stop_loss = qty, stop

    # ------------------------------------------------------------------ сопровождение

    def update_position(self):
        f, s = self.ema_fast, self.ema_slow
        if self.is_long and f[-1] < s[-1]:
            self.liquidate()
        elif self.is_short and f[-1] > s[-1]:
            self.liquidate()

    # ------------------------------------------------------------------ параметры

    def hyperparameters(self):
        return [
            {"name": "fast_period", "type": int, "min": 10, "max": 80, "default": 50},
            {"name": "slow_period", "type": int, "min": 100, "max": 300, "default": 200},
            {"name": "atr_period", "type": int, "min": 7, "max": 28, "default": 14},
            {"name": "atr_mult", "type": float, "min": 1.0, "max": 4.0, "default": 2.5},
            {"name": "risk_pct", "type": float, "min": 0.5, "max": 3.0, "default": 2.0},
        ]
