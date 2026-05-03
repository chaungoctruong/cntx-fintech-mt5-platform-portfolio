# Spider AI / CNTx Labs Trading Telemetry Layer

This module is an independent research-grade telemetry foundation for Spider AI / CNTx Labs.
It is not a simple operational log package. Its job is to turn every bot decision, rejected
signal, risk rejection, order intent, MT5 execution event, fill, position lifecycle update,
and trade outcome into structured data that can be researched, replayed, audited, compared,
and used later for fund-grade analytics and alpha generation.

Core principle:

```text
Every trade and every non-trade decision must become a replayable research sample.
```

## System Flow

```text
Windows Runner / MT5 Slot
    -> emit telemetry event
    -> Redis stream or Backend API
    -> Linux backend validate
    -> PostgreSQL raw_events / normalized tables
```

This module only creates the isolated telemetry infrastructure. It does not change live
start/stop/verify flows, does not add database migrations, and does not write to PostgreSQL.

## Non-Negotiable Rules

- No telemetry, no production.
- Partner bots must not write directly to the main database.
- Bot/runner code only emits telemetry events.
- Linux backend/control plane validates, normalizes, and persists data.
- Never emit passwords, broker secrets, API tokens, private keys, or credentials.
- Every event must include `schema_version`.
- Every trade lifecycle must include `correlation_id`.
- Backend-owned context should verify account, deployment, runner, and slot identity.

## Required Event Types

```text
BOT_STARTED
SIGNAL_GENERATED
SIGNAL_REJECTED
RISK_REJECTED
ORDER_INTENT
ORDER_SENT
ORDER_REJECTED
ORDER_FILLED
POSITION_OPENED
POSITION_UPDATED
POSITION_CLOSED
TRADE_OUTCOME_LABELED
BOT_ERROR
BOT_STOPPED
HEARTBEAT
```

## Example Lifecycle

```text
SIGNAL_GENERATED
    -> ORDER_INTENT
    -> ORDER_SENT
    -> ORDER_FILLED
    -> POSITION_CLOSED
    -> TRADE_OUTCOME_LABELED
```

All events in that lifecycle share the same `correlation_id`, so quant/research systems can
join the original strategy decision with execution quality and final outcome.

## Package Contents

```text
trading_telemetry/
├── README.md
├── __init__.py
├── event_types.py
├── schemas.py
├── emitter.py
├── collector.py
├── context.py
├── privacy.py
├── correlation.py
├── examples/
│   ├── emit_signal_generated_example.py
│   ├── emit_order_lifecycle_example.py
│   └── payload_samples.json
└── tests/
    ├── test_event_schema.py
    ├── test_privacy_sanitizer.py
    └── test_correlation.py
```

## Event Envelope

Every telemetry event uses the same base envelope:

```text
- event_id
- event_type
- schema_version
- occurred_at
- emitted_at
- correlation_id
- customer_id
- account_id
- deployment_id
- bot_id
- bot_version
- runner_id
- slot_id
- mt5_login
- broker_server
- symbol
- timeframe
- payload
```

The envelope is strict. The payload stays flexible enough for strategy-specific research data,
but it must never contain secret keys.

## Research-Grade Data Targets

The emitted raw events should later feed:

- `raw_events`
- `bot_decisions`
- `orders`
- `fills`
- `positions`
- `trade_outcomes`
- analytics views
- anonymized quant datasets

`raw_events` should be append-only when persisted by the backend. Normalized tables can be derived
from raw events or written in the same backend transaction after raw event insertion.

## Local Examples

From the repository root:

```powershell
python .\trading_telemetry\examples\emit_signal_generated_example.py
python .\trading_telemetry\examples\emit_order_lifecycle_example.py
```

Both examples emit JSON events to stdout. They do not write to databases or touch live runner flows.

## Test Command

```powershell
python -m unittest discover -s .\trading_telemetry\tests
```

## Future Integration Phases

Phase 1:

```text
raw event contract
local telemetry emitter
privacy sanitizer
schema validation
correlation helpers
```

Phase 2:

```text
backend ingestion endpoint or Redis consumer
PostgreSQL raw_events persistence
normalized order/position/outcome tables
```

Phase 3:

```text
analytics views
bot ranking
market-regime analysis
partner bot scoring
anonymized research exports
```

Phase 4:

```text
warehouse or OLAP replication when data volume requires it
ClickHouse or similar analytical store
long-term archive
replay and model-training pipelines
```
