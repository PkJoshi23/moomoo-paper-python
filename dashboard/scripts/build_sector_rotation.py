from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SESSIONS = DATA / "sector-sessions"
OUTPUT = DATA / "sector-rotation.json"
INDEX = SESSIONS / "index.json"
ET = ZoneInfo("America/New_York")
WORKERS = 4
RANK_COUNT = 40
SECTOR_COUNT = 10
CONTRIBUTORS_PER_SECTOR = 5
MOOMOO = shutil.which("moomoo.cmd") or shutil.which("moomoo")
if not MOOMOO:
    raise RuntimeError("Moomoo CLI is not installed or is not on PATH")


def run_json(*args: str) -> dict | list:
    command = [MOOMOO, *args, "--format", "json"]
    for attempt in range(4):
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        if result.returncode:
            message = result.stderr.strip()
            retry = re.search(r"retry after (\d+)s", message)
            if attempt == 3:
                raise RuntimeError(f"{' '.join(args[:3])} failed: {message[:180]}")
            time.sleep(int(retry.group(1)) + 1 if retry else 5 * (attempt + 1))
            continue
        payload = json.loads(result.stdout)
        if isinstance(payload, dict) and (
            payload.get("error") or payload.get("code") not in (None, 0)
        ):
            raise RuntimeError(f"{' '.join(args[:3])} returned an API error")
        return payload
    raise RuntimeError(f"{' '.join(args[:3])} failed")


def finite_number(value: object) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def session_date(timestamp_ms: object) -> str | None:
    number = finite_number(timestamp_ms)
    if number is None:
        return None
    if number > 1e15:
        number /= 1_000_000
    elif number > 1e12:
        number /= 1_000
    return datetime.fromtimestamp(number, ET).date().isoformat()


def owner_industry(code: str) -> dict | None:
    payload = run_json("plate", code, "--view", "owner")
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid owner-plate response for {code}")
    sectors = payload.get("sectors") or []
    return next((item for item in sectors if item.get("plate_type") == "INDUSTRY"), None)


def plate_members(plate_code: str) -> list[dict]:
    payload = run_json(
        "plate",
        plate_code,
        "--view",
        "stocks",
        "--market",
        "US",
        "--sort-field",
        "TURNOVER",
        "--ascend=false",
        "--limit",
        str(CONTRIBUTORS_PER_SECTOR),
        "--price-type",
        "NORMAL",
    )
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid plate-member response for {plate_code}")
    return (payload.get("data") or {}).get("stock_list") or []


def flow_history(code: str) -> dict[str, dict]:
    payload = run_json("capital", code, "--view", "history", "--period-type", "DAY", "--count", "8")
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid capital-flow history for {code}")
    result = {}
    for row in (payload.get("data") or {}).get("flow_list") or []:
        date = session_date(row.get("capital_flow_item_time"))
        value = finite_number(row.get("in_flow"))
        main = finite_number(row.get("main_in_flow"))
        if date and value is not None:
            result[date] = {"net_flow": value, "main_flow": main}
    return result


def intraday_flow(code: str) -> tuple[str | None, dict | None]:
    payload = run_json("capital", code, "--view", "intraday", "--section", "NORMAL")
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid intraday capital flow for {code}")
    data = payload.get("data") or {}
    rows = data.get("flow_list") or []
    if not rows:
        return session_date(data.get("last_valid_time")), None
    latest = max(rows, key=lambda row: int(row.get("capital_flow_item_time") or 0))
    value = finite_number(latest.get("in_flow"))
    return session_date(latest.get("capital_flow_item_time")), {
        "net_flow": value,
        "main_flow": finite_number(latest.get("main_in_flow")),
    }


def collect_flows(code: str) -> tuple[str, dict[str, dict]]:
    history = flow_history(code)
    date, current = intraday_flow(code)
    if date and current is not None:
        history[date] = current
    return code, history


def atomic_json(path: Path, payload: object, *, indent: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            payload,
            indent=2 if indent else None,
            separators=None if indent else (",", ":"),
        ),
        encoding="utf-8",
    )
    temporary.replace(path)


def main() -> None:
    ranking = run_json("rank", "turnover", "--market", "US", "--count", str(RANK_COUNT))
    if not isinstance(ranking, list):
        raise RuntimeError("Moomoo turnover ranking returned an invalid response")
    ranking = [row for row in ranking if str(row.get("symbol", "")).startswith("US.")]
    codes = [row["symbol"] for row in ranking]
    if not codes:
        raise RuntimeError("Moomoo returned no US turnover candidates")

    snapshots = {row["code"]: row for row in run_json("snapshot", *codes).get("snapshot_list", [])}
    industries: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(owner_industry, code): code for code in codes}
        for count, future in enumerate(as_completed(futures), 1):
            code = futures[future]
            industry = future.result()
            if industry and snapshots.get(code):
                plate_code = industry["plate_code"]
                entry = industries.setdefault(
                    plate_code,
                    {
                        "code": plate_code,
                        "name": industry["plate_name"],
                        "turnover": 0,
                        "leaders": [],
                    },
                )
                entry["turnover"] += float(snapshots[code].get("turnover") or 0)
                entry["leaders"].append(code)
            print(f"Mapped industries {count}/{len(codes)}", flush=True)

    selected_industries = sorted(
        industries.values(), key=lambda item: (-item["turnover"], item["name"])
    )[:SECTOR_COUNT]
    if not selected_industries:
        raise RuntimeError("No Moomoo industry plates were found for the liquid universe")

    members: dict[str, list[str]] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(plate_members, item["code"]): item for item in selected_industries}
        for future in as_completed(futures):
            industry = futures[future]
            members[industry["code"]] = [
                row["code"] for row in future.result() if row.get("stock_type") == "STOCK"
            ][:CONTRIBUTORS_PER_SECTOR]

    contributor_codes = sorted({code for values in members.values() for code in values})
    if not contributor_codes:
        raise RuntimeError("Moomoo industry plates returned no stock contributors")
    contributor_snapshots = {
        row["code"]: row
        for row in run_json("snapshot", *contributor_codes).get("snapshot_list", [])
    }

    flows: dict[str, dict[str, dict]] = {}
    failures = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(collect_flows, code): code for code in contributor_codes}
        for count, future in enumerate(as_completed(futures), 1):
            code = futures[future]
            try:
                _, flows[code] = future.result()
            except Exception as error:
                failures.append(f"{code}: {error}")
            print(f"Fetched flows {count}/{len(contributor_codes)}", flush=True)
    if failures:
        raise RuntimeError(f"Sector flow fetch failed; dataset was not replaced: {failures}")

    dates = sorted({date for values in flows.values() for date in values}, reverse=True)
    if not dates:
        raise RuntimeError("Moomoo returned no regular-session capital-flow dates")
    selected_dates = dates[:2]

    sessions = []
    for date in selected_dates:
        sectors = []
        for industry in selected_industries:
            stocks = []
            for code in members[industry["code"]]:
                snapshot = contributor_snapshots.get(code)
                flow = flows.get(code, {}).get(date)
                if not snapshot or not flow or flow.get("net_flow") is None:
                    continue
                stocks.append(
                    {
                        "symbol": code.removeprefix("US."),
                        "name": snapshot.get("name") or code,
                        "net_flow": round(flow["net_flow"], 2),
                        "main_flow": None
                        if flow.get("main_flow") is None
                        else round(flow["main_flow"], 2),
                        "turnover": snapshot.get("turnover"),
                        "price": snapshot.get("last_price"),
                    }
                )
            if not stocks:
                continue
            stocks.sort(key=lambda stock: (-abs(stock["net_flow"]), stock["symbol"]))
            net_flow = round(sum(stock["net_flow"] for stock in stocks), 2)
            main_values = [stock["main_flow"] for stock in stocks if stock["main_flow"] is not None]
            sectors.append(
                {
                    "code": industry["code"],
                    "name": industry["name"],
                    "net_flow": net_flow,
                    "main_flow": round(sum(main_values), 2) if main_values else None,
                    "turnover": round(sum(float(stock["turnover"] or 0) for stock in stocks), 2),
                    "stocks": stocks,
                }
            )
        sectors.sort(key=lambda sector: (-abs(sector["net_flow"]), sector["name"]))
        sessions.append(
            {
                "date": date,
                "label": "Current session" if not sessions else "Last session",
                "sectors": sectors,
            }
        )

    result = {
        "as_of": datetime.now(UTC).isoformat(),
        "market": "US equities",
        "source": (
            "Moomoo CLI: turnover ranking, owner industry plates, plate members, "
            "snapshots, regular-session capital flow"
        ),
        "method": (
            "Top 10 Moomoo industry plates by turnover of the top 40 US stocks; "
            "top 5 turnover contributors per plate"
        ),
        "flow_definition": "Moomoo in_flow: capital inflow minus outflow for the regular session",
        "coverage_note": (
            "Contributor flow only. It is not total industry flow; the same current "
            "contributor set is used for both sessions."
        ),
        "ranked_universe": len(ranking),
        "industries_mapped": len(industries),
        "contributors": len(contributor_codes),
        "sessions": sessions,
        "saved_sessions": [],
    }

    saved_sessions = []
    if INDEX.exists():
        try:
            saved_sessions = json.loads(INDEX.read_text(encoding="utf-8")).get("sessions", [])
        except (json.JSONDecodeError, AttributeError):
            saved_sessions = []
    for session in sessions:
        record = {
            "date": session["date"],
            "label": session["label"],
            "sectors": len(session["sectors"]),
            "file": f"{session['date']}.json",
        }
        saved_sessions = [item for item in saved_sessions if item.get("date") != session["date"]]
        saved_sessions.append(record)
        atomic_json(
            SESSIONS / f"{session['date']}.json",
            result | {"sessions": [session]},
            indent=True,
        )
    saved_sessions.sort(key=lambda item: item["date"], reverse=True)
    result["saved_sessions"] = saved_sessions
    atomic_json(INDEX, {"as_of": result["as_of"], "sessions": saved_sessions}, indent=True)
    atomic_json(OUTPUT, result)
    print(
        f"Wrote {OUTPUT}: {len(sessions)} sessions, {len(selected_industries)} industries, "
        f"{len(contributor_codes)} contributors",
        flush=True,
    )


if __name__ == "__main__":
    main()
