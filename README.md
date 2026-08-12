# Тестовый стенд jesse-mcp + Jesse

Изолированная песочница для проверки MCP-сервера
[bkuri/jesse-mcp](https://github.com/bkuri/jesse-mcp) поверх фреймворка
[Jesse](https://jesse.trade). Всё внутри этой папки: контейнеры, база со
свечами, венв, стратегии, результаты. Снаружи ничего не создаётся.

## Документация

| Файл | О чём |
|---|---|
| [AGENTS.md](AGENTS.md) | как работать с проектом: запуск, правила, грабли |
| [CLAUDE.md](CLAUDE.md) | короткая выжимка из AGENTS.md |
| [server/README.md](server/README.md) | инструменты `jesseq` и что делает слой |
| [PLAN.md](PLAN.md) | план работ, статус фаз, решения по архитектуре |
| [FINDINGS.md](FINDINGS.md) | разбор стороннего jesse-mcp и найденные баги Jesse |

## Что где лежит

```
jesse-mcp-test/
├── docker-compose.yml      стек: jesse 3.0.5 + postgres 14 + redis 6
├── .env                    пароли стенда (chmod 600, локальные, одноразовые)
├── project/                проект Jesse, монтируется в контейнер как /home
│   ├── strategies/         стратегии
│   └── storage/            кэш и логи Jesse
├── data/postgres/          ← исторические свечи (несколько ГБ)
├── mcp/
│   ├── .venv/              питон-окружение для jesse-mcp
│   ├── src/                клон jesse-mcp (editable install, с патчами)
│   └── mcp.env             конфиг jesse-mcp
├── scripts/
│   ├── m                   обёртка: ./scripts/m call <tool> '<json>'
│   ├── mcpcall.py          мини-клиент MCP (list / call / schema)
│   └── run_comparison.py   прогон стратегий через MCP + сводка
└── out/                    результаты, логи сервера
```

## Порты

| Порт | Что |
|------|-----|
| 9000 | дашборд и REST API Jesse |
| 9001 | LSP Jesse |
| 9002 | **встроенный MCP-сервер Jesse 3.x** |
| 8100 | сторонний jesse-mcp (streamable-http) |
| 5432 | postgres (для ручных запросов к свечам) |

## Запуск

```bash
cd ~/code/jesse-mcp-test && docker compose up -d
```

Затем сторонний MCP-сервер:

```bash
cd ~/code/jesse-mcp-test && set -a && . ./mcp/mcp.env && set +a && ./mcp/.venv/bin/jesse-mcp --transport http --port 8100 > out/jesse-mcp.log 2>&1 &
```

Пароль от дашборда — в `.env`, переменная `PASSWORD`.

## Работа с MCP

```bash
./scripts/m list
./scripts/m schema backtest
./scripts/m call backtest '{"strategy":"BBBreakoutTrend","symbol":"BTC-USDT","timeframe":"4h","start_date":"2023-01-01","end_date":"2026-06-01","exchange":"Binance Perpetual Futures","leverage":1,"exchange_type":"futures","fee":0.0005}'
```

Встроенный MCP самого Jesse — тот же клиент, другой URL:

```bash
MCP_URL=http://localhost:9002/mcp ./scripts/m list
```

## Стратегии

| Стратегия | Идея |
|-----------|------|
| `EmaTrendAtr` | эталон: пересечение EMA 50/200, стоп 2.5·ATR, риск 2% |
| `BBBreakoutTrend` | пробой канала Боллинджера по тренду (фильтр EMA200), стоп 2·ATR, выход по возврату за среднюю линию |

Обе — с `hyperparameters()`, то есть годятся для инструмента `optimize`.

## Патчи к jesse-mcp

`mcp/src` — это клон апстрима с локальными правками, помеченными `PATCH(local)`.
Посмотреть все: `cd mcp/src && git diff`. Кратко:

1. `core/integrations.py` — пути к проекту Jesse были захардкожены под машину
   автора; добавлено чтение `JESSE_PROJECT_PATH`. Без этого `strategy_list`
   и `strategy_read` возвращают пустоту.
2. `core/rest/backtest/helpers.py` — `export_chart` был жёстко `False`,
   параметр `include_equity_curve` никуда не доезжал.
3. `core/rest/backtest/helpers.py` — `fast_mode` был жёстко `True`,
   одноимённый параметр функции игнорировался.

## Остановка и удаление

```bash
cd ~/code/jesse-mcp-test && docker compose down
```

Удалить вместе с данными — просто снести папку (тома bind-mount, снаружи
ничего не остаётся).

## Развернуть с нуля из репозитория

```bash
cp .env.example .env && chmod 600 .env
cp server/jesseq.env.example server/jesseq.env && chmod 600 server/jesseq.env
```

Заполнить пароли (сгенерировать: `python3 -c "import secrets;print(secrets.token_urlsafe(18))"`),
поднять стек, затем загрузить историю через `candles_ensure` и проверить её
через `candles_check`. Свечи в репозитории не хранятся — качаются с биржи.

## Результаты

Прогон обеих стратегий: BTC-USDT 4h, 2023-01-01 → 2026-08-01,
Binance Perpetual Futures, депозит 10 000, плечо 1, комиссия 0.05%.

| стратегия | доход | годовых | Sharpe | макс. просадка | сделок | winrate | profit factor |
|---|---|---|---|---|---|---|---|
| EmaTrendAtr | +156.7% | 30.1% | 1.11 | −25.5% | 38 | 31.6% | 2.45 |
| BBBreakoutTrend | +167.1% | 31.5% | 1.21 | −28.1% | 198 | 34.8% | 1.41 |

Monte Carlo (5000 прогонов, block bootstrap по сделкам):

| стратегия | P(прибыль) | капитал q5 / медиана / q95 | просадка медиана / q95 |
|---|---|---|---|
| EmaTrendAtr | 100% | 15.9k / 25.7k / 42.2k | 13.6% / 17.1% |
| BBBreakoutTrend | 92.6% | 9.2k / 25.0k / 90.4k | 23.1% / 38.3% |

Разбор состояния самого MCP — в [FINDINGS.md](FINDINGS.md).
