# Architecture

The topology as it actually runs. The external render at
`gitdiagram.com/PkJoshi23/moomoo-paper-python` is generated, not maintained; this file is the
source of truth and is kept by hand.

```mermaid
flowchart TB
  OPERATOR(("Operator"))

  subgraph CLOUD["Cloud executor — the production path"]
    RUNNER(["Paper-cycle runner<br/>agent_00x2l4gun44qojejuieg v19<br/>Deployment dep_00x187lrtpblsx9uhq0o<br/>0/10 13-20 * * 1-5 UTC<br/>config only, not a repo file"])
  end

  subgraph DECIDE["Pilot decisions — broker-agnostic, stdlib only"]
    GATE["gate.py<br/>snapshot schema 2"]
    RISK["risk.py"]
    EXIT["exit.py"]
    UNI["universe.py"]
    STRAT["strategy.py"]
    PIPE["pipeline.py"]
    FIX["fixtures.py"]
  end

  subgraph OFFLINE["Event runtime — OFFLINE / AUDIT ONLY. Not an executor. Needs a local OpenD session, which the production laptop does not run."]
    DAEMON["daemon.py"]
    ENG["engine.py"]
    GW["gateway.py"]
    BUS["bus.py"]
    CLK["clock.py"]
    NORM["normalize.py"]
    EVT["events.py"]
    REC["recorder.py"]
    REP["replay.py"]
    LAT["latency.py"]
  end

  CLI["cli.py<br/>inspect-only fixture run"]
  OPEND[("Local OpenD gateway")]
  MCP(["Moomoo MCP"])
  PAPER[("Paper account 5829703 / market 100")]

  subgraph DASH["Monitoring dashboard — read-only, no trading controls"]
    APP["app.js"]
    HANDLER["functions/handler.mjs + index.ts"]
    LIVE["functions/live.mjs"]
    STATUS["functions/status.mjs"]
    CAG["functions/cloud-agents.mjs<br/>read-only QCA client"]
    STORE[("Sites Storage<br/>live/snapshot.json<br/>live/execution-journal.json")]
    BUNDLE[("data/*.json in the site bundle<br/>snapshot, execution-journal,<br/>market-breadth, sector-rotation")]
    COLLECT["scripts/collect_live.py + build_*.py<br/>manual, needs the moomoo CLI on this machine"]
  end

  RUNNER -->|"git clone --depth 1, then python -m moomoo_pilot.gate<br/>snapshot.json in, verdict.json out<br/>exit 0 gates submission; 1 and 2 submit nothing"| GATE
  GATE --> EXIT
  GATE --> UNI
  GATE --> STRAT
  GATE --> RISK
  EXIT --> RISK
  UNI --> STRAT
  PIPE --> UNI
  PIPE --> STRAT
  PIPE --> FIX
  CLI --> PIPE

  RUNNER -->|"sim_trade_input_order, only rows in verdict.approved"| MCP
  MCP --> PAPER

  ENG --> RISK
  ENG --> EXIT
  ENG --> UNI
  ENG --> STRAT
  DAEMON --> ENG
  DAEMON --> GW
  DAEMON --> BUS
  DAEMON --> CLK
  DAEMON --> REC
  DAEMON --> REP
  GW --> NORM
  GW --> OPEND
  NORM --> EVT
  EVT --> BUS
  REP -->|"drives the same engine on recorded events"| ENG
  REC -->|"writes gzip JSONL sessions"| REP
  OPEND --> PAPER

  OPERATOR -->|"views monitoring"| APP
  OPERATOR -->|"runs fixtures"| CLI
  OPERATOR -->|"runs collection by hand"| COLLECT
  APP -->|"routes"| HANDLER
  HANDLER --> LIVE
  HANDLER --> STATUS
  LIVE --> STORE
  STATUS --> CAG
  CAG -->|"reads agent and deployment status"| RUNNER
  APP -->|"fetch ./data/*.json"| BUNDLE
  COLLECT --> BUNDLE
  COLLECT -.->|"uploaded manually; nothing in the repo refreshes Storage"| STORE
```

## Reading the graph

Two paths reach the paper account, and only one is live in production. The cloud runner is the
executor every 10 weekday minutes. The `Event runtime` block is offline tooling: it decides the
same way, through the same modules, but it needs a local OpenD session and a machine that stays
on. It is kept for three reasons that the cloud path cannot serve:

- `engine.py` is the second, independent implementation of the decision core. Schema 2 moved the
  identical `UniverseSelectorV1` plus `strategy.evaluate` call into `run_gate`, so the two paths
  can be diffed against each other rather than one path being the only definition of correct.
- `recorder.py` and `replay.py` reproduce a session byte-for-byte from a gzip JSONL log. The cloud
  runner has no equivalent audit artifact.
- The live path is the only sub-minute reaction option. The cloud cadence is a schedule, not a
  subscription.

Never run both executors at the same time. The 3-order-per-run budget, the no-same-day-rebuy rule
and the position cap are counted per process, so two concurrent executors roughly double the
intended daily activity.

## Known gaps this diagram exposes

- The production executor is not in the repository. Runner v19 and its prompt exist only as cloud
  config, so a clone of this repo does not reproduce how orders are actually decided.
- `collect_live.py` writes the local bundle only. The hosted dashboard's live panel reads Sites
  Storage, and no scheduled job refreshes it, so with the laptop closed during US market hours the
  panel freezes at the last manual upload.
- Share-class dedupe and the `sma20` value itself are computed by the runner, not by the gate. The
  snapshot has no issuer field and the feed exposes no SMA field. Both can narrow the entry list;
  neither can breach a numeric cap.
