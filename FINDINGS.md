# Результаты проверки jesse-mcp на живом стенде

Дата: 2026-08-10. Jesse 3.0.5 (docker), jesse-mcp — git HEAD `f1705d5` (2026-05-09).
Данные: BTC-USDT, Binance Perpetual Futures, 1 964 051 минутная свеча,
2022-10-01 → 2026-08-10, без разрывов.

## Коротко

Ядро (бэктест) работает и работает хорошо. Всё, что вокруг ядра —
оптимизация, walk-forward, риск-отчёты, «агентные» инструменты — либо не
работает, либо, что хуже, отдаёт правдоподобный мусор без признака ошибки.

## Что проверено по инструментам

| Инструмент | Статус | Комментарий |
|---|---|---|
| `backtest` | ✅ работает | 3.5 года 4h за ~25 с, метрики + сделки, корректный поллинг сессии |
| `backtest_batch` | ✅ работает | параллельные прогоны, матрица сравнения |
| `active_workers` | ✅ работает | видит импорты/бэктесты |
| `jesse_status` | 🟡 частично | `connected: true`, но `jesse_version: "unknown"` |
| `strategy_list` / `strategy_read` | 🟡 после патча | без патча пути — пустой список |
| `analyze_results` | 🟡 после патча | без патча `KeyError: 'pnl'` |
| `monte_carlo` | 🟡 условно | считает только если кривую капитала подсунуть вручную |
| `candles_import` | ❌ таймаут | жёсткий лимит 120 с, реальный импорт идёт часами |
| `optimize` | ❌ не работает | payload без `trials` → воркер Jesse падает; и **нет инструмента опроса результата** |
| `walk_forward` | ❌ не работает | ошибка выходной схемы MCP; вдобавок `best_parameters: {}` — оптимизации внутри нет |
| `risk_report` | ❌ опасно | см. ниже |
| ~23 «agent tools» | ❌ заглушки | возвращают текст промпта, ничего не считают |
| `live_*` / `paper_*` | не проверялись | нужен платный live-плагин Jesse |

## Три находки, ради которых стоило это гонять

### 1. `risk_report` инвертирует оценку риска

Стратегии с просадкой **28%** инструмент выдал:

```json
"risk": { "level": "Very Low", "rating": "A+", "score": -2809.0 }
```

Причина в `risk_analyzer.py`: формула ждёт просадку долей (`0.28`), а Jesse
отдаёт процент со знаком (`-28.13`). Итог — `min(-28.13 * 100, 30) = -2813`.
**Чем хуже просадка, тем ниже «риск-скор» и выше рейтинг.** Ошибок не
возвращает, рекомендация — «профиль риска сбалансирован, продолжайте
наблюдение».

### 2. Пустая кривая капитала + молчаливые нули

`backtest` никогда не возвращает `equity_curve`: в payload к Jesse жёстко
зашито `export_chart: False`, а параметр `include_equity_curve` до payload
не доезжает. Из-за этого `monte_carlo`/`var_calculation`/`risk_report`
работают вслепую.

Хуже другое: нормализатор кривой в `risk_analyzer._normalize_equity_curve`
пропускает точку, если у неё есть ключ `time`, но значение читает только из
`value`/`equity`. Кривая с любым другим именем поля (например `balance`)
молча становится нулевой — и Monte Carlo рапортует «успех» с нулями:

```json
"final_value_stats": {"mean": 10000.0, "std": 0.0, "min": 10000.0, "max": 10000.0}
"probability_of_profit": 0.0
```

### 3. `optimize` — тупик по дизайну

Инструмент запускает оптимизацию в Jesse и возвращает `session_id`.
Инструмента, который бы этот `session_id` опросил, в сервере **нет** — есть
только `optimization_cancel`. То есть даже если починить payload, LLM-агент
физически не сможет забрать результат.

## Встроенный MCP-сервер Jesse 3.x — и его ограничение

Jesse 3.0.5 поднимает **свой** MCP на порту 9002, 56 инструментов, API не
дрейфует (работает внутри процесса Jesse).

Но исполнение исследований через него закрыто аккаунтом jesse.trade:

```json
{"status": "limit_reached", "is_guest": true, "used": 0, "limit": 0,
 "message": "Running research through the AI assistant — backtests, Monte Carlo,
             optimizations, and significance tests — requires a Jesse account."}
```

| Через встроенный MCP | Доступно гостю |
|---|---|
| `run_backtest`, `run_monte_carlo`, `run_optimization`, `run_significance_test` | ❌ нужен аккаунт, дневная квота |
| чтение сессий, `list_indicators` (177 шт. с документацией), `get_candles`, `get_existing_candles` | ✅ |
| `import_candles`, черновики, `read_strategy`/`write_strategy`, конфиг | ✅ |

**Тот же бэктест через обычный REST API Jesse не ограничен ничем** — именно
поэтому `backtest` из jesse-mcp отработал 3.5 года данных без вопросов.
Это и есть единственная реальная ценность стороннего сервера: он ходит в
REST в обход гейта «AI assistant».

Даже с бесплатным аккаунтом остаётся суточная квота (`reset_at`), то есть
автономный агент, перебирающий сотни прогонов, в неё упрётся.

## Патчи, наложенные на jesse-mcp

Все помечены `PATCH(local)`, смотреть `cd mcp/src && git diff`.

1. `core/integrations.py` — читать `JESSE_PROJECT_PATH`; иначе остаются
   захардкоженные пути машины автора (`/home/bk/source/jesse-bot`).
2. `core/rest/backtest/helpers.py` — `export_chart` берётся из
   `include_equity_curve`, а не жёсткое `False`.
3. `core/rest/backtest/helpers.py` — `fast_mode` берётся из параметра,
   а не жёсткое `True`.
4. `optimizer.py` — привести сделки Jesse (`PNL`/`opened_at`/`closed_at`)
   к схеме анализатора (`pnl`/`entry_date`/`exit_date`).

Не чинилось: `risk_report` (нужна ревизия всей формулы), `optimize`
(нужен формат payload Jesse 3 + новый инструмент опроса), `walk_forward`
(внутри нет оптимизации, это переписывание).

## Дрейф API: jesse-mcp писался под Jesse 1.13.x

В коде так и написано: `"""Build backtest payload matching Jesse 1.13.x format."""`
Расхождения с 3.0.5, которые видно сразу: `GET /strategies` → `GET /strategy/all`,
`GET /system/active-workers` → `POST`, конфиг оптимизации требует `trials`.

## Ещё две потери на стыке с Jesse 3.x

**Метрики режутся больше чем вдвое.** Jesse считает 44 метрики, jesse-mcp
пробрасывает 21. Теряются ровно те, по которым оценивают стратегию:
`calmar_ratio`, `sortino_ratio`, `omega_ratio`, `serenity_index`,
`gross_profit`/`gross_loss`, `ratio_avg_win_loss`, разбивка longs/shorts,
средние времена удержания, частота сделок.

**`win_rate_long`/`win_rate_short` всегда `null`.** В `rest/backtest/api.py`
читается `metrics.get("win_rate_long")`, а ключ Jesse — `win_rate_longs`.
Тот же класс ошибки, что и с `pnl`/`PNL`: молчаливый `null` вместо значения.

## Чистка клона

Из `mcp/src` удалено (клон стал одноразовым, патчи вынесены в
`mcp/patches/jesse-mcp-local.patch`):

* `CLAUDE.md`, `AGENTS.md`, `mcp_system_prompt.md` — инструкции для агентов
  от автора репозитория. В `CLAUDE.md` было предписание обязательно делать
  `git push` в конце сессии.
* `.claude/settings.json` — хуки `SessionStart`/`PreCompact`, запускающие
  команду `bd prime`. Сессия Claude Code, открытая в этом каталоге, выполнила
  бы её автоматически.
* `.beads/` — трекер задач автора, на который эти инструкции ссылались.
* `.github/workflows/publish.yml` — публикация пакета в PyPI под именем
  `jesse-mcp`; `PKGBUILD`, `.SRCINFO` — упаковка в AUR.
* `Dockerfile`, `docker-compose.override.yml`, `temp_compose.yml` — сборка
  под чужой MetaMCP.
* `agents/`, `system/` (systemd-юниты), `shared-state/`, `patterns/`,
  `config/`, `strategies/`, `scripts/` (в т.ч. `push-deploy.sh`) —
  скаффолдинг чужого мультиагентного эксперимента. Ничего из этого пакетом
  не импортируется.
* 15 файлов дневника разработки (`*_COMPLETE.md`, `*_SUMMARY.md`,
  `REFACTORING_*.md`, `jessegpt.md` на 77 КБ и генератор к нему,
  `demo_trading_system.py`).

Осталось: `jesse_mcp/`, `tests/`, `docs/`, `pyproject.toml`, `LICENSE`,
`README.md`. Пакет импортируется, сервер поднимается, 82 инструмента на месте.


## Дополнение (2026-08-12): Jesse не замечает разрывов в данных

Проверено экспериментально. В минутных свечах ETH-USDT был удалён отрезок
2026-07-15 .. 2026-07-19 (7200 свечей), после чего запущен бэктест на окне,
полностью накрывающем пропуск.

Результат: `status: finished`, ошибок нет, метрики выглядят отлично —
`sharpe_ratio: 5.42`, `annual_return: 889%`, `max_drawdown: -3.76%`.
Ни одного признака, что треть окна отсутствует.

`POST /candles/existing` при этом продолжает показывать прежние границы
`2026-07-01 .. 2026-08-10`: границы — это min/max, про содержимое между
ними они не говорят ничего.

Практический вывод: непрерывность истории обязан проверять слой доступа.
В `jesseq` это `candles_check` — прямой запрос к базе Jesse (REST-путь
закрыт, `/candles/get` отвечает 500 при любых параметрах). Проверка нашла
удалённый отрезок с точностью до минуты.

Заодно перепроверен рабочий набор: BTC-USDT за 2022-10-01 .. 2026-08-10 —
2 029 775 свечей, разрывов нет. Все результаты стенда получены на сплошных
данных.
