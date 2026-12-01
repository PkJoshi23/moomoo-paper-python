# Architecture

The topology as it actually runs. The external render at
`gitdiagram.com/PkJoshi23/moomoo-paper-python` is generated, not maintained; this file is the
source of truth and is kept by hand.

```mermaid
flowchart TB
  OPERATOR(("Operator"))

  subgraph CLOUD["Cloud executor — the production path"]
    RUNNER(["Paper-cycle runner<br/>agent_00x2l4gun44qojejuieg v23<br/>Deployment dep_00x187lrtpblsx9uhq0o<br/>0/10 13-20 * * 1-5 UTC<br/>config only, not a repo file"])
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

  subgraph OFFLINE["Reference runtime — OFFLINE / AUDIT ONLY. Not an executor, and no broker connection exists in the tree."]
    ENG["engine.py"]
    BUS["bus.py"]
    CLK["clock.py"]
    EVT["events.py"]
    REC["recorder.py"]
    REP["replay.py"]
    LAT["latency.py"]
  end

  CLI["cli.py<br/>inspect-only fixture run"]
  EMIT["live_emit.py<br/>projects the run's two files<br/>into one JSON block, decides nothing"]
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
  ENG --> CLK
  ENG --> LAT
  BUS -->|"EventPump drains ticks, books, updates, fills"| ENG
  ENG -->|"INTENT, so a session can be recorded"| BUS
  EVT --> BUS
  REP -->|"drives the same engine through the same bus"| ENG
  REC -->|"writes gzip JSONL sessions"| REP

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

One path reaches the paper account: the cloud runner, on a 10-minute weekday cadence. The
`Reference runtime` block decides the same way, through the same modules, but it holds no broker
connection, so it cannot place an order even by accident. It is kept for two reasons the cloud path
cannot serve:

- `engine.py` is the second, independent implementation of the decision core. Schema 2 moved the
  identical `UniverseSelectorV1` plus `strategy.evaluate` call into `run_gate`, so the two paths
  can be diffed against each other rather than one path being the only definition of correct.
- `recorder.py` and `replay.py` reproduce a session byte-for-byte from a gzip JSONL log. The cloud
  runner has no equivalent audit artifact.

The OpenD adapter that fed that block was removed on 2026-12-01, with `7c3cb91` the last commit
that carries it. That is what eliminated the dual-executor hazard instead of a rule about it: the
3-order-per-run budget, the no-same-day-rebuy check and the position cap are counted by exactly one
process now, so two concurrent executors doubling the intended daily activity is no longer
reachable. The tradeoff is that no sub-minute reaction path exists; the cloud cadence is a
schedule, not a subscription, and restoring that option means restoring the adapter and running a
machine that stays on.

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
- Re-pricing is gone, but the submit tool is still wider than the gate. `sim_trade_modify_order`
  and `sim_trade_cancel_order` are now `enabled: false` per tool on the runner, so an order
  reaching the broker was created by `sim_trade_input_order` and nothing can move it afterward.
  That closes the case where `gate.py` had no modify path and a re-priced limit was constrained
  by the prompt rather than by code. It does not close the wider one: `sim_trade_input_order` is
  still reachable with arguments the gate never approved, and the coordinator
  (`agent_00x17e7m3n474x9p552c` v4) carries the original 43 denials with no per-tool config for
  any `sim_trade_*`, so modify and cancel remain available there. Nothing in its prompt asks for
  a re-price, and it is not on a schedule.
- Share-class dedupe and the `sma20` value itself are computed by the runner, not by the gate. The
  snapshot has no issuer field and the feed exposes no SMA field. Both can narrow the entry list;
  neither can breach a numeric cap.
