"""
Реестр экспериментов: гипотеза фиксируется до прогонов, прогоны считаются
автоматически.

Зачем. Цикл «поправил стратегию → прогнал → посмотрел» без записи
превращается в подгонку под историю: после сотни прогонов лучший результат
объясняется задним числом и выглядит как открытие. Реестр решает две задачи:

  1. Гипотеза и критерий успеха записываются ДО первого прогона.
  2. Число попыток считает инструмент, а не агент. Самоотчёт тут не работает:
     занизить его выгодно, а проверить некому.

Журнал только дописывается. Переписать историю нельзя — при разборе
результата это важнее удобства.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Iterator


class JournalError(Exception):
    """Нарушение порядка ведения эксперимента."""


class Journal:
    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "journal.jsonl"

    # ------------------------------------------------------------- чтение

    def _events(self) -> Iterator[dict[str, Any]]:
        if not self.path.exists():
            return
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue

    def _append(self, event: dict[str, Any]) -> dict[str, Any]:
        event = {"ts": time.time(), **event}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def active(self) -> dict[str, Any] | None:
        """Открытый эксперимент, если он есть."""
        opened: dict[str, dict[str, Any]] = {}
        for event in self._events():
            kind = event.get("kind")
            if kind == "experiment_opened":
                opened[event["experiment_id"]] = event
            elif kind == "experiment_closed":
                opened.pop(event.get("experiment_id"), None)
        if not opened:
            return None
        return max(opened.values(), key=lambda e: e["ts"])

    def attempts(self, experiment_id: str) -> dict[str, int]:
        """
        Сколько прогонов уже сделано в рамках эксперимента.

        `attempts` — не число вызовов, а число проверенных вариантов:
        оптимизация из 120 trials добавляет 120, а не 1. Именно это число
        нужно для поправки на множественные сравнения.
        """
        runs = 0
        attempts = 0
        failures = 0
        for event in self._events():
            if event.get("kind") != "run" or event.get("experiment_id") != experiment_id:
                continue
            if event.get("ok"):
                runs += 1
                # attempts=0 у проверок вроде Monte Carlo: они ничего не выбирают,
                # значит и завышать поправку на перебор не должны.
                raw = event.get("attempts")
                attempts += int(raw) if raw is not None else 1
            else:
                failures += 1
        return {"runs": runs, "attempts": attempts, "failed_runs": failures}

    def runs(self, experiment_id: str, limit: int = 50) -> list[dict[str, Any]]:
        found = [
            e
            for e in self._events()
            if e.get("kind") == "run" and e.get("experiment_id") == experiment_id
        ]
        return found[-limit:]

    def experiments(self, limit: int = 20) -> list[dict[str, Any]]:
        opened: dict[str, dict[str, Any]] = {}
        closed: dict[str, dict[str, Any]] = {}
        for event in self._events():
            if event.get("kind") == "experiment_opened":
                opened[event["experiment_id"]] = event
            elif event.get("kind") == "experiment_closed":
                closed[event["experiment_id"]] = event

        out = []
        for exp_id, ev in opened.items():
            counts = self.attempts(exp_id)
            out.append(
                {
                    "experiment_id": exp_id,
                    "hypothesis": ev.get("hypothesis"),
                    "success_criteria": ev.get("success_criteria"),
                    "opened_at": ev.get("ts"),
                    "closed": exp_id in closed,
                    "conclusion": closed.get(exp_id, {}).get("conclusion"),
                    "outcome": closed.get(exp_id, {}).get("outcome"),
                    **counts,
                }
            )
        return sorted(out, key=lambda e: e["opened_at"], reverse=True)[:limit]

    # ------------------------------------------------------------- запись

    def open_experiment(self, hypothesis: str, success_criteria: str) -> dict[str, Any]:
        hypothesis = (hypothesis or "").strip()
        success_criteria = (success_criteria or "").strip()

        if len(hypothesis) < 20:
            raise JournalError(
                "гипотеза должна быть сформулирована содержательно (минимум 20 символов): "
                "что именно проверяется и почему это должно работать"
            )
        if len(success_criteria) < 20:
            raise JournalError(
                "нужен критерий успеха, заданный ДО прогонов: какой результат "
                "будет считаться подтверждением, а какой — опровержением. "
                "Критерий, придуманный после просмотра результатов, бесполезен"
            )

        current = self.active()
        if current:
            raise JournalError(
                f"уже открыт эксперимент {current['experiment_id']} — закрой его "
                f"через experiment_close, прежде чем начинать новый. Прогоны из "
                f"разных гипотез нельзя смешивать в одном счётчике попыток"
            )

        return self._append(
            {
                "kind": "experiment_opened",
                "experiment_id": str(uuid.uuid4())[:8],
                "hypothesis": hypothesis,
                "success_criteria": success_criteria,
            }
        )

    def close_experiment(self, experiment_id: str, conclusion: str, outcome: str) -> dict[str, Any]:
        current = self.active()
        if current is None:
            raise JournalError("нет открытого эксперимента")
        if current["experiment_id"] != experiment_id:
            raise JournalError(
                f"открыт эксперимент {current['experiment_id']}, а закрыть просят {experiment_id}"
            )
        if outcome not in {"confirmed", "rejected", "inconclusive"}:
            raise JournalError(
                'outcome должен быть "confirmed", "rejected" или "inconclusive"'
            )
        if len((conclusion or "").strip()) < 20:
            raise JournalError("вывод нужно сформулировать содержательно")

        return self._append(
            {
                "kind": "experiment_closed",
                "experiment_id": experiment_id,
                "conclusion": conclusion.strip(),
                "outcome": outcome,
                **self.attempts(experiment_id),
            }
        )

    def record_run(
        self,
        tool: str,
        ok: bool,
        params: dict[str, Any],
        summary: dict[str, Any] | None = None,
        attempts: int = 1,
    ) -> None:
        """Записать прогон в активный эксперимент. Вне эксперимента — молча пропустить."""
        current = self.active()
        if current is None:
            return
        self._append(
            {
                "kind": "run",
                "experiment_id": current["experiment_id"],
                "tool": tool,
                "ok": bool(ok),
                "attempts": int(attempts),
                "params": params,
                "summary": summary,
            }
        )
