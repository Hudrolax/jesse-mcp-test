"""
BBBreakoutTrend — пробой канала Боллинджера по тренду.

Идея: канал Боллинджера в спокойном рынке работает как "возврат к среднему",
но выход цены за границу канала В СТОРОНУ ТРЕНДА — это чаще начало импульса,
а не разворот. Поэтому торгуем пробой только в направлении старшего тренда.

Правила (таймфрейм 4h, BTC-USDT):
  Фильтр тренда : EMA(trend_period) — выше неё разрешены только лонги, ниже — только шорты.
  Вход в лонг   : close пробивает верхнюю границу BB(bb_period, bb_dev) вверх
                  И цена выше EMA тренда.
  Вход в шорт   : close пробивает нижнюю границу вниз И цена ниже EMA тренда.
  Стоп          : atr_mult * ATR(atr_period) от цены входа.
  Выход         : возврат цены за среднюю линию канала (SMA bb_period)
                  или срабатывание стопа.
  Риск          : risk_pct % депозита на сделку (размер позиции считается от стопа).
"""

import jesse.indicators as ta
from jesse.strategies import Strategy
from jesse import utils


class BBBreakoutTrend(Strategy):
    # ------------------------------------------------------------------ индикаторы

    @property
    def bb(self):
        """Полосы Боллинджера, последние два значения (для детекта пробоя)."""
        return ta.bollinger_bands(
            self.candles,
            period=self.hp["bb_period"],
            devup=self.hp["bb_dev"],
            devdn=self.hp["bb_dev"],
            sequential=True,
        )

    @property
    def trend_ema(self) -> float:
        return ta.ema(self.candles, period=self.hp["trend_period"])

    @property
    def atr(self) -> float:
        return ta.atr(self.candles, period=self.hp["atr_period"])

    # ------------------------------------------------------------------ вспомогательное

    @property
    def _enough_data(self) -> bool:
        """Нужен прогрев самого длинного индикатора + запас."""
        return len(self.candles) > self.hp["trend_period"] + 5

    def _qty(self, entry: float, stop: float) -> float:
        """Размер позиции от риска, с потолком по доступной марже."""
        if stop == entry:
            return 0
        qty = utils.risk_to_qty(
            self.available_margin,
            self.hp["risk_pct"],
            entry,
            stop,
            fee_rate=self.fee_rate,
        )
        # не выходим за доступную маржу (с запасом 5% на комиссии/проскальзывание)
        cap = (self.available_margin * 0.95) / entry
        return min(qty, cap)

    # ------------------------------------------------------------------ сигналы входа

    def should_long(self) -> bool:
        if not self._enough_data:
            return False
        bb = self.bb
        # пробой вверх именно на этой свече: прошлая внутри канала, текущая — выше
        breakout = self.close > bb.upperband[-1] and self.candles[:, 2][-2] <= bb.upperband[-2]
        return breakout and self.close > self.trend_ema

    def should_short(self) -> bool:
        if not self._enough_data:
            return False
        bb = self.bb
        breakout = self.close < bb.lowerband[-1] and self.candles[:, 2][-2] >= bb.lowerband[-2]
        return breakout and self.close < self.trend_ema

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
        """Выход по возврату за среднюю линию канала."""
        mid = self.bb.middleband[-1]
        if self.is_long and self.close < mid:
            self.liquidate()
        elif self.is_short and self.close > mid:
            self.liquidate()

    # ------------------------------------------------------------------ параметры

    def hyperparameters(self):
        return [
            {"name": "bb_period", "type": int, "min": 10, "max": 40, "default": 20},
            {"name": "bb_dev", "type": float, "min": 1.5, "max": 3.0, "default": 2.0},
            {"name": "trend_period", "type": int, "min": 50, "max": 250, "default": 200},
            {"name": "atr_period", "type": int, "min": 7, "max": 28, "default": 14},
            {"name": "atr_mult", "type": float, "min": 1.0, "max": 4.0, "default": 2.0},
            {"name": "risk_pct", "type": float, "min": 0.5, "max": 3.0, "default": 2.0},
        ]
