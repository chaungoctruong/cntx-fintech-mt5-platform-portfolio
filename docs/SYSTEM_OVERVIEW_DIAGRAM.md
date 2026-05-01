# So Do He Thong MT5 SaaS Bot

Tai lieu nay la ban doc nhanh cho dev moi vao du an. Muc tieu la nhin vao la hieu ngay he thong tach bien nhu the nao, lenh di dau, bot chay o dau, MT5 lam gi, va can debug theo khoa nao.

Nguon tham chieu bat buoc:

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`

## Nguyen Tac Goc

- Linux backend la control plane: API, auth, billing, account registry, scheduler, audit, config, queue, metrics, secrets.
- Linux backend khong gui lenh broker truc tiep va khong chua bot strategy logic.
- Bot logic chay trong worker Python/C++ ben trong Windows runner slot.
- MT5 chi la execution adapter: gui order, nhan fill, dong bo position/order.
- Mot active account chi map vao mot runner, mot slot, mot MT5 terminal, mot bot worker.
- Moi slot co loi thi chi slot do bi anh huong, khong lam sap ca runner node.
- PostgreSQL la system-of-record ben control plane. Redis dung cho queue, stream, coordination ngan han.

## 1. Toan He Thong

```mermaid
flowchart TB
    user["User / Telegram Mini App"]

    subgraph linux["Linux Control Plane - backend_ai"]
        api["Public API / Mini App BFF"]
        auth["Auth / User / Subscription / Billing"]
        account["Account Registry"]
        catalog["Bot Catalog / Config / Deployment"]
        scheduler["Scheduler / Runner Slot Router"]
        risk["Risk / Audit / Event Store"]
        pg[("PostgreSQL\nsystem-of-record")]
    end

    redis[("Redis\nrunner queues / streams")]

    subgraph runner["Windows VPS Runner Node"]
        node["Node Control / Runner Manager"]
        listener["Command Listener / Redis Consumer"]
        queue["Local Account Command Queue"]
        slots["Slot Manager\nsticky allocation / state"]
        events["Event Publisher\nheartbeat / logs / status"]
        watchdog["Watchdog / Recovery / Warm Guard"]

        subgraph slot01["slot-01"]
            worker01["Bot Runtime Worker\nPython / C++"]
            risk01["Per-slot Risk Guard"]
            adapter01["MT5 Adapter / EA Bridge"]
            mt501["Dedicated MT5 Terminal"]
        end

        subgraph slot02["slot-02"]
            worker02["Bot Runtime Worker"]
            adapter02["MT5 Adapter / EA Bridge"]
            mt502["Dedicated MT5 Terminal"]
        end

        subgraph slotN["slot-N"]
            workerN["Bot Runtime Worker"]
            adapterN["MT5 Adapter / EA Bridge"]
            mt5N["Dedicated MT5 Terminal"]
        end
    end

    broker["Broker / MT5 Server"]

    user --> api
    api --> auth
    api --> account
    api --> catalog
    scheduler --> pg
    account --> pg
    catalog --> pg
    risk --> pg

    scheduler -->|"verification / START_BOT / STOP_BOT"| redis
    redis --> listener
    listener --> queue
    queue --> node
    node --> slots
    slots --> slot01
    slots --> slot02
    slots --> slotN

    worker01 --> risk01
    risk01 --> adapter01
    adapter01 --> mt501
    mt501 --> broker

    worker02 --> adapter02
    adapter02 --> mt502
    mt502 --> broker

    workerN --> adapterN
    adapterN --> mt5N
    mt5N --> broker

    slot01 --> events
    slot02 --> events
    slotN --> events
    watchdog --> node
    events -->|"POST /api/v2/runner/events\nPOST /api/v2/runner/heartbeat\nPOST delivery callback"| api
    api --> risk
```

## 2. Bien So Huu Trach Nhiem

| Vung | Duoc phep lam | Khong duoc lam |
| --- | --- | --- |
| Linux backend | Validate user, account, subscription, bot config; chon runner/slot; ghi PostgreSQL; day Redis command; nhan event/callback | Khong chay bot logic, khong dieu khien MT5 truc tiep, khong gui broker order truc tiep |
| Redis | Queue command theo runner, verification job, stream/event ngan han | Khong la database ben vung |
| Windows runner node | Pull queue, cap slot, start/stop worker, quan ly MT5 slot, publish heartbeat/event | Khong luu system-of-record, khong pha slot isolation |
| Bot worker | Chua strategy, indicator, DCA, EMA, SL/TP, snapshot, order intent | Khong lam control-plane scheduling |
| MT5 adapter | Gui order/modify/close, doc fill/position/order, sync broker state | Khong chua strategy chinh, khong phu thuoc UI chart |

## 3. Ben Trong Mot Runner Node

```mermaid
flowchart LR
    redisCmd[("Redis commands\nmt5:runner:{runner_id}:commands")]
    redisVerify[("Redis verification\nmt5:runner:{runner_id}:verification")]

    subgraph runner["Windows Runner Node"]
        consumer["RunnerControlPlaneService\nqueue consumers"]
        listener["Command Listener API\nlegacy/local ingress"]
        bridge["TCP Message Bridge\nlegacy/local ingress"]
        acctQueue["AccountCommandQueue\nserialize by account_id"]
        manager["RunnerManager"]
        slotManager["SlotManager\nsticky / anti-double-bind"]
        launcher["RuntimeLauncher\nPython/C++ package launcher"]
        state["StateSyncService\nsnapshot / heartbeat"]
        publisher["BackendIntegratedEventPublisher\nretry store"]
        recovery["MT5 Liveness Watchdog\nRecovery Coordinator"]

        subgraph slot["One Slot Runtime"]
            binding["Account Binding"]
            worker["Bot Runtime Worker\nowns strategy"]
            guard["Risk Guard"]
            execBridge["Inline Execution Bridge"]
            mt5["Exact Slot MT5 Terminal"]
            localState["Local runtime state\nactive job / snapshot / logs"]
        end
    end

    backend["Linux Internal Runner API"]

    redisCmd --> consumer
    redisVerify --> consumer
    listener --> acctQueue
    bridge --> acctQueue
    consumer --> acctQueue
    acctQueue --> manager
    manager --> slotManager
    slotManager --> launcher
    launcher --> binding
    binding --> worker
    worker --> guard
    guard --> execBridge
    execBridge --> mt5
    worker --> localState
    mt5 --> state
    worker --> state
    state --> publisher
    recovery --> slotManager
    recovery --> mt5
    publisher --> backend
```

## 4. Verify Account Flow

Verification chi kiem tra credential. No khong tao sticky slot runtime cho user.

```mermaid
sequenceDiagram
    participant U as User / Mini App
    participant L as Linux backend_ai
    participant R as Redis
    participant W as Windows runner
    participant T as Template MT5 terminal
    participant B as Broker
    participant P as PostgreSQL

    U->>L: Submit server/login/password
    L->>P: Store pending verification metadata
    L->>R: Enqueue verification job
    W->>R: Pull verification job
    W->>T: Lock template terminal
    W->>T: mt5.initialize + mt5.login
    T->>B: Check broker/account readiness
    B-->>T: account_info / terminal_info
    T-->>W: verification result
    W->>L: POST /api/v2/runner/account-verifications/result
    L->>P: Mark verified or failed
    L-->>U: Verification status
```

Dev can nho:

- Template terminal tach rieng voi runtime slot.
- Verify thanh cong khong co nghia la bot da chay.
- Runtime slot chi duoc chon khi `START_BOT`.

## 5. Start Bot Flow

```mermaid
sequenceDiagram
    participant U as User / Mini App
    participant L as Linux backend_ai
    participant P as PostgreSQL
    participant R as Redis
    participant W as Windows runner
    participant S as Slot Manager
    participant BW as Bot Worker
    participant M as Slot MT5
    participant B as Broker

    U->>L: Press Start Bot
    L->>P: Validate account, bot, subscription, deployment
    L->>P: Resolve runner/slot policy and durable command
    L->>R: Push START_BOT to mt5:runner:{runner_id}:commands
    W->>R: Pull START_BOT
    W->>L: Delivery callback: dispatched
    W->>S: Allocate sticky/healthy slot
    S->>S: Reject double bind or busy/degraded slot
    S->>BW: Launch selected bot package
    BW->>M: Lock exact slot terminal
    BW->>M: Attach/login with account credentials
    BW->>BW: Load config, restore snapshot, start strategy
    BW->>M: Host execution bridge
    M->>B: Broker session ready
    W->>L: POST BOT_STARTED + HEARTBEAT + slot snapshot
    L->>P: Persist runtime state and audit
    L-->>U: Show ACTIVE only after callback
```

Dieu kien de Mini App hien `ACTIVE`:

- Dung runner da nhan lenh.
- Dung slot da duoc cap.
- Worker bot da `running`.
- MT5 terminal dung slot da attach/login.
- Da gui duoc heartbeat/snapshot/event ve Linux.

## 6. Order Execution Flow

```mermaid
flowchart LR
    bot["Bot Worker\nstrategy decision"]
    intent["Order Intent\nplace / modify / close"]
    guard["Per-slot Risk Guard\nlimits / throttle / storm block"]
    bridge["Execution Bridge"]
    mt5["MT5 Adapter"]
    broker["Broker"]
    sync["State Sync"]
    event["Event Publisher"]
    linux["Linux backend_ai"]
    pg[("PostgreSQL")]

    bot --> intent
    intent --> guard
    guard -->|"accepted"| bridge
    guard -->|"rejected"| event
    bridge --> mt5
    mt5 --> broker
    broker --> mt5
    mt5 --> sync
    sync -->|"ORDER_SENT / ORDER_FILLED / ORDER_REJECTED\nPOSITION_UPDATED / RUNTIME_LOG"| event
    event --> linux
    linux --> pg
```

Rule quan trong:

- Bot worker quyet dinh co vao lenh hay khong.
- Risk Guard chan spam, storm modify, vuot gioi han account.
- MT5 chi gui lenh va tra trang thai broker.
- Linux chi nhan event/audit, khong tu y gui broker order.

## 7. Stop Bot Flow

```mermaid
sequenceDiagram
    participant U as User / Mini App
    participant L as Linux backend_ai
    participant R as Redis
    participant W as Windows runner
    participant S as Slot Manager
    participant BW as Bot Worker
    participant M as Slot MT5
    participant P as PostgreSQL

    U->>L: Press Stop Bot
    L->>R: Push STOP_BOT
    W->>R: Pull STOP_BOT
    W->>S: Find active slot by account/deployment
    S->>S: ACTIVE -> STOPPING
    S->>BW: Stop worker process tree
    BW-->>S: Worker stopped, runtime artifacts cleared
    S->>M: Preserve terminal if always-on policy allows
    S->>S: Clear active_account_id, keep sticky_account_id if policy requires
    W->>L: POST BOT_STOPPED + delivery callback
    L->>P: Persist stopped state
    L-->>U: Show stopped
```

Stop khong duoc:

- Xoa sticky owner cua account khac.
- Bien parking account thanh sticky owner.
- Kill nham terminal ngoai slot duoc cap.
- De worker/bot logic chay ngam sau khi da stop.

## 8. Slot State Machine

```mermaid
stateDiagram-v2
    [*] --> EMPTY
    EMPTY --> PREPARING: START_BOT
    STOPPED --> PREPARING: restart
    PREPARING --> READY: worker + MT5 prepared
    READY --> ACTIVE: bot running + first sync
    ACTIVE --> DEGRADED: worker/MT5/sync issue
    DEGRADED --> ACTIVE: recovered
    DEGRADED --> BROKEN: unrecoverable
    BROKEN --> REBUILDING: repair slot only
    REBUILDING --> READY: repair done
    ACTIVE --> STOPPING: STOP_BOT
    STOPPING --> STOPPED: worker stopped
```

External meaning:

- `READY` / `WARM`: slot healthy, terminal co the san sang, chua co active user bot.
- `VERIFYING`: dang verify, khong chon cho viec khac.
- `ACTIVE`: mot real account + mot bot worker dang chay.
- `DEGRADED`: slot bi loi nhe, scheduler phai skip.
- `BROKEN`: slot can repair/rebuild, scheduler phai skip.

## 9. Sticky Slot Va Parking

```mermaid
flowchart TB
    account["Real user account"]
    sticky["sticky_account_id"]
    active["active_account_id"]
    parking["parking_login"]
    slot["slot-03"]
    mt5["slot-03 MT5 terminal"]
    worker["bot worker"]

    account -->|"first START_BOT"| sticky
    account -->|"while running"| active
    sticky --> slot
    active --> slot
    parking -->|"warm only, no ownership"| slot
    slot --> mt5
    slot --> worker
```

Quy tac:

- Sticky owner uu tien lay lai slot cu neu slot healthy.
- Slot sticky cua account khac khong duoc lay.
- Parking chi giu MT5 am, khong phai user account.
- Parking khong set `sticky_account_id` va khong set `active_account_id`.
- Khi stop, clear `active_account_id`; giu `sticky_account_id` neu policy yeu cau.

## 10. Debug Nhanh Theo Correlation

Khi debug mot su co, dung cac khoa nay de lan theo ca duong di:

| Khoa | Y nghia |
| --- | --- |
| `runner_id` | Windows runner node nao nhan lenh |
| `slot_id` | Slot nao dang/da chay, vi du `slot-03` |
| `account_id` | Account user nao |
| `deployment_id` | Ban deploy bot nao |
| `command_id` | Lenh START/STOP/order nao |
| `trace_id` | Vet request xuyen Linux -> Redis -> Windows -> callback |
| `event_id` | Event nao da publish ve Linux |

Duong debug mac dinh:

```text
Mini App status
  -> Linux PostgreSQL command/deployment/account rows
  -> Redis runner queue by runner_id
  -> Windows runner delivery lifecycle by command_id
  -> slot registry by slot_id
  -> active job / worker log by deployment_id
  -> execution snapshot by slot_id
  -> backend event store by event_id / trace_id
```

## 11. File Va Module De Doc Tiep

| Can hieu | Doc tiep |
| --- | --- |
| Target Windows runner cluster | `WINDOWS_RUNNER_CLUSTER_SPEC.md` |
| Module runner da implement | `ARCHITECTURE_RUNNER.md` |
| Contract Linux/Redis/Windows/slot | `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md` |
| Backend Linux boundary | `docs/ARCHITECTURE_BACKEND.md` |
| Live runner bring-up | `docs/RUNNER_LIVE_BRINGUP.md` |
| Windows service/watchdog | `docs/RUNNER_CLUSTER_SERVICE.md` |

## 12. Checklist Truoc Khi Sua Kien Truc

- Linux van la control plane only.
- Bot logic van nam trong Python/C++ worker.
- MT5 van la adapter mong.
- Mot active account khong bao gio chiem hon mot active slot.
- Mot slot khong bao gio chay hon mot active user account.
- Sticky slot cua account khac khong bi ghi de.
- Parking khong tro thanh owner.
- Slot loi khong lam sap node.
- Event, heartbeat, status, log van callback ve Linux.
- Du lieu ben vung van ghi PostgreSQL.
