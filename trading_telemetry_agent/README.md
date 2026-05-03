# Spider AI / CNTx Labs Trading Telemetry Agent

`trading_telemetry_agent` is an independent MT5 observer service scaffold.

It does not replace the Windows runner, does not execute orders, does not start or stop bots,
does not write to PostgreSQL, and does not change production runner flows. Its phase-2 purpose is
to stand outside a running MT5 terminal, poll read-only MT5 state, detect changes, and emit
research-grade telemetry events through the `trading_telemetry` SDK.

## Boundary

```text
c:/hatang/trading_telemetry/
    = event contract, schema, privacy, emitter, correlation

c:/hatang/trading_telemetry_agent/
    = read-only observer that polls MT5 and emits telemetry events
```

## Data Flow

```text
MT5 already running
    -> telemetry_agent polling
    -> positions_get / orders_get / history_orders_get / history_deals_get / symbol_info_tick / account_info
    -> state diff
    -> trading_telemetry TelemetryEmitter
    -> stdout/file/noop first
    -> backend ingest later
```

## Safety Rules

- Read-only observer only.
- No direct PostgreSQL writes.
- No production backend calls in this phase.
- No order placement, modification, or close calls.
- No UI clicking or AutoHotkey.
- No broker password, token, private key, or secret in telemetry payloads.
- Do not use this as a substitute for runner state sync or worker-owned execution.
- Do not connect it deeply to live bot/risk/start/stop flows until the stdout/file path is proven.

## Event Mapping

The observer maps MT5 changes to telemetry events:

```text
new active order       -> ORDER_SENT
new history deal       -> ORDER_FILLED
new active position    -> POSITION_OPENED
changed position       -> POSITION_UPDATED
missing old position   -> POSITION_CLOSED
poll heartbeat         -> HEARTBEAT
poll/read error        -> BOT_ERROR
```

Because this observer stands outside the bot runtime, it may not know the original
`SIGNAL_GENERATED` or `ORDER_INTENT`. It creates deterministic correlation IDs from context and
MT5 tickets so later backend ingestion can join what it can observe.

## Local Example

Run the fake MT5 example. It uses no live terminal:

```powershell
.\.venv\Scripts\python.exe .\trading_telemetry_agent\examples\run_fake_agent_once.py
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s .\trading_telemetry_agent\tests
```

## Future Live Usage Shape

Live MT5 attachment should remain deliberate and explicit. The agent should be run in the same
Windows session that can read the intended terminal, and it should observe only the selected slot.

Future live command shape:

```powershell
python -m trading_telemetry_agent.cli `
  --live `
  --terminal-path C:\path\to\slot\terminal64.exe `
  --symbol EURUSD `
  --timeframe M15 `
  --runner-id runner-win-01 `
  --slot-id slot-01 `
  --account-id account-id `
  --deployment-id deployment-id `
  --bot-id observed-mt5 `
  --sink file `
  --file-path .\logs\telemetry_agent.jsonl
```

This phase intentionally does not include broker password arguments.
