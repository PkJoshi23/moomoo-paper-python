# Architecture

The topology as it actually runs. The external render at
`gitdiagram.com/PkJoshi23/moomoo-paper-python` is generated, not maintained; this file is the
source of truth and is kept by hand.

```mermaid
flowchart TB
  OPERATOR(("Operator"))

  subgraph CLOUD["Cloud executor — the production path"]
    RUNNER(["Paper-cycle runner<br/>agent_00x2l4gun44qojejuieg v20<br/>Deployment dep_00x187lrtpblsx9uhq0o<br/>0/10 13-20 * * 1-5 UTC<br/>config only, not a repo file"])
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
  EMIT["live_emit.py<br/>projects the run's two files<br/>into one JSON block, decides nothing"]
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
  RUNNER -->|"python -m moomoo_pilot.live_emit over the same two files<br/>exit 0 gives a block, 2 gives none"| EMIT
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
  LIVE -->|"fallback when no block is readable"| STORE
  LIVE --> CAG
  STATUS --> CAG
  CAG -->|"read-only: deployment status, and each run's<br/>final agent.message carrying the block"| RUNNER
  EMIT -.->|"the block rides out in that run's<br/>final agent.message"| CAG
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

The dashboard has one live path and one fallback. `live.mjs` asks Cloud Agents for the deployment's
recent sessions and reads the block each run published about itself, which is why no laptop has to
be open during US market hours; Sites Storage remains only for the case where no block is readable.
Neither path can place an order, and `live_emit.py` is a projection of files the gate already wrote,
so it cannot widen a cap or revive a rejected intent.

## Known gaps this diagram exposes

- The production executor is not in the repository. Runner v20 and its prompt exist only as cloud
  config, so a clone of this repo does not reproduce how orders are actually decided.
- The live panel rides on the runner's own transcript: `live.mjs` lists the deployment's recent
  sessions through `cloud-agents.mjs`, parses the fenced block out of each final `agent.message`,
  and replaces the snapshot and market sections wholesale from the newest one. Journal rows from
  every readable block are unioned by id, oldest id wins, so a cloud row and a Storage row for the
  same cycle collapse onto one line. Verified against the published Function on 2026-12-01: one v20
  block reached the panel with no laptop involved, and the REST event rows carry `content` on the
  row itself rather than under a `payload` wrapper.
- The panel depends on a run that actually pasted a block. A cycle that halts before the gate
  writes nothing, so pre-market slots leave the panel on Sites Storage until the first
  regular-session run, and v19 and earlier wrote prose only. Nothing scheduled refreshes Storage.
- Re-pricing skips the gate. `sim_trade_modify_order` is enabled on the runner and
  `gate.py` has no modify path, so a re-priced limit is constrained by the prompt
  rather than by code. The same applies to any order the runner touches outside
  `verdict.approved`: the gate decides, but the MCP tool is still reachable.
- Share-class dedupe and the `sma20` value itself are computed by the runner, not by the gate. The
  snapshot has no issuer field and the feed exposes no SMA field. Both can narrow the entry list;
  neither can breach a numeric cap.
