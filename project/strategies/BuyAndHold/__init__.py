"""
BuyAndHold — эталон сравнения.

Покупает на первой свече окна и не делает больше ничего. Нужна затем, что
без неё цифра доходности стратегии не значит ничего: на растущем рынке
почти любая длинная позиция покажет прибыль.

Прогоняется тем же движком, с той же комиссией и тем же учётом плеча, что
и проверяемая стратегия, поэтому сравнение честное.
"""

from jesse.strategies import Strategy


class BuyAndHold(Strategy):
    def should_long(self) -> bool:
        # Единственный вход — на первой же свече, когда позиции ещё нет.
        return True

    def should_short(self) -> bool:
        return False

    def should_cancel_entry(self) -> bool:
        return False

    def go_long(self):
        # Весь доступный капитал, с небольшим запасом на комиссию.
        qty = (self.available_margin * 0.98) / self.price
        if qty > 0:
            self.buy = qty, self.price

    def update_position(self):
        # Ничего: позиция держится до конца окна.
        pass
