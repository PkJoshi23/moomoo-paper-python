from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
DATA = ROOT / "data"
OUTPUT = DATA / "market-breadth.json"
ET = ZoneInfo("America/New_York")
WORKERS = 4
MOOMOO = shutil.which("moomoo.cmd") or shutil.which("moomoo")
if not MOOMOO:
    raise RuntimeError("Moomoo CLI is not installed or is not on PATH")
sys.path.insert(0, str(REPO))
from moomoo_pilot import config


def run_json(*args: str) -> dict | list:
    command = [MOOMOO, *args, "--format", "json"]
    for attempt in range(4):
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        if result.returncode:
            message = result.stderr.strip()
            if "no quota for a new historical target" in message:
                raise RuntimeError(f"{' '.join(args[:2])} failed: {message[:180]}")
            retry = re.search(r"retry after (\d+)s", message)
            if attempt == 3:
                raise RuntimeError(f"{' '.join(args[:2])} failed: {message[:180]}")
            time.sleep(int(retry.group(1)) + 1 if retry else 5 * (attempt + 1))
            continue
        payload = json.loads(result.stdout)
        if isinstance(payload, dict) and (
            payload.get("error") or payload.get("code") not in (None, 0)
        ):
            raise RuntimeError(f"{' '.join(args[:2])} returned an API error")
        return payload
    raise RuntimeError(f"{' '.join(args[:2])} failed")


def et_time(timestamp_ms: int) -> datetime:
    return datetime.fromtimestamp(timestamp_ms / 1000, ET)


def rth_paths(code: str) -> dict[str, list[dict]]:
    payload = run_json(
        "history-kline",
        code,
        "--end",
        datetime.now(ET).date().isoformat(),
        "--ktype",
        "6",
        "--num",
        "370",
        "--extended-time",
        "0",
    )
    by_date: dict[str, list[tuple[int, dict]]] = {}
    for row in payload["data"]["kline_list"]:
        local = et_time(int(row["time_key"]))
        minutes = local.hour * 60 + local.minute
        value = row.get("change_rate")
        if not (570 <= minutes <= 960) or value is None or not math.isfinite(float(value)):
            continue
        date = local.date().isoformat()
        by_date.setdefault(date, []).append(
            (minutes, {"t": local.strftime("%H:%M"), "v": round(float(value), 4)})
        )
    paths = {}
    for date, selected in by_date.items():
        selected.sort(key=lambda item: item[0])
        sampled = [point for minute, point in selected if minute % 15 == 0]
        if selected and (not sampled or sampled[0] != selected[0][1]):
            sampled.insert(0, selected[0][1])
        if selected and (not sampled or sampled[-1] != selected[-1][1]):
            sampled.append(selected[-1][1])
        paths[date] = sampled
    return paths


def spread_bps(snapshot: dict) -> float | None:
    bid = float(snapshot.get("bid_price") or 0)
    ask = float(snapshot.get("ask_price") or 0)
    mid = (bid + ask) / 2
    if bid <= 0 or ask < bid or mid <= 0:
        return None
    return round((ask - bid) / mid * 10000, 2)


def issuer_key(name: str) -> str:
    """Group listings that differ only by a share-class suffix (Alphabet-A vs Alphabet-C)."""
    return re.sub(r"\s*-\s*[A-Z]$", "", name.strip()).casefold()


def exclusion_reason(base: dict, snapshot: dict) -> str | None:
    if base.get("stock_type") != config.ALLOWED_SECURITY_TYPE:
        return "Not a common stock"
    if base.get("suspension") or snapshot.get("suspension"):
        return "Suspended"
    price = float(snapshot.get("last_price") or 0)
    if price < config.UNIVERSE_MIN_PRICE_USD:
        return "Price below $5"
    spread = spread_bps(snapshot)
    if spread is None:
        return "No valid two-sided quote"
    if spread > config.UNIVERSE_MAX_SPREAD_BPS:
        return "Spread above 10 bps"
    if float(snapshot.get("turnover") or 0) <= 0:
        return "No dollar turnover"
    return None


def main() -> None:
    ranking = run_json("rank", "turnover", "--market", "US", "--count", "100")
    if not isinstance(ranking, list):
        raise RuntimeError("Moomoo turnover ranking returned an invalid response")
    ranking = [row for row in ranking if str(row.get("symbol", "")).startswith("US.")]
    codes = [row["symbol"] for row in ranking]
    if not codes:
        raise RuntimeError("Moomoo returned no US turnover candidates")

    bases = {
        row["code"]: row
        for row in run_json("basicinfo", *codes).get("basic_list", [])
    }
    snapshots = {
        row["code"]: row
        for row in run_json("snapshot", *codes).get("snapshot_list", [])
    }
    eligible = []
    excluded = {}
    for row in ranking:
        code = row["symbol"]
        base = bases.get(code)
        snapshot = snapshots.get(code)
        if not base or not snapshot:
            excluded[code] = "Metadata or snapshot unavailable"
            continue
        reason = exclusion_reason(base, snapshot)
        if reason:
            excluded[code] = reason
            continue
        eligible.append(
            {
                "code": code,
                "symbol": code.removeprefix("US."),
                "name": base.get("name") or row.get("name") or code,
                "base": base,
                "snapshot": snapshot,
            }
        )
    eligible_checked = len(eligible)
    by_issuer: dict[str, dict] = {}
    for item in eligible:
        key = issuer_key(item["name"])
        current = by_issuer.get(key)
        if current is None:
            by_issuer[key] = item
            continue
        keep, drop = (
            (item, current)
            if float(item["snapshot"]["turnover"]) > float(current["snapshot"]["turnover"])
            or (
                float(item["snapshot"]["turnover"]) == float(current["snapshot"]["turnover"])
                and item["symbol"] < current["symbol"]
            )
            else (current, item)
        )
        by_issuer[key] = keep
        excluded[drop["code"]] = f"Lower-turnover share class of {keep['symbol']}"
    eligible = list(by_issuer.values())
    eligible.sort(
        key=lambda item: (
            -float(item["snapshot"]["turnover"]),
            item["symbol"],
        )
    )
    selected = eligible[: config.UNIVERSE_MAX_CANDIDATES]
    if not selected:
        raise RuntimeError("No eligible US common stocks passed the liquidity filters")

    fetched = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(rth_paths, item["code"]): item for item in selected}
        for count, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            try:
                fetched[item["symbol"]] = future.result()
            except Exception as error:
                if "no quota for a new historical target" in str(error):
                    excluded[item["code"]] = "Moomoo historical-data quota unavailable"
                else:
                    failures[item["symbol"]] = str(error)
            print(f"Fetched RTH paths {count}/{len(selected)}", flush=True)
    if failures:
        raise RuntimeError(f"RTH path fetch failed; existing dataset was not replaced: {failures}")

    session_date = max(
        (date for paths in fetched.values() for date in paths),
        default=None,
    )
    if not session_date:
        raise RuntimeError("Moomoo returned no regular-session K-line data")

    stocks = []
    for item in selected:
        symbol = item["symbol"]
        path = fetched.get(symbol, {}).get(session_date)
        if not path:
            excluded[item["code"]] = f"No RTH data for {session_date}"
            continue
        snapshot = item["snapshot"]
        updated_ms = int(snapshot["update_time"])
        stocks.append(
            {
                "symbol": symbol,
                "name": item["name"],
                "rank": len(stocks) + 1,
                "market_cap": snapshot.get("total_market_val"),
                "turnover": snapshot["turnover"],
                "price": snapshot["last_price"],
                "rvol": snapshot.get("volume_ratio"),
                "spread_bps": spread_bps(snapshot),
                "bid": snapshot.get("bid_price"),
                "ask": snapshot.get("ask_price"),
                "quote_as_of": et_time(updated_ms).isoformat(),
                "quote_age_seconds": round(time.time() - updated_ms / 1000, 3),
                "paths": {"RTH": path},
            }
        )

    result = {
        "as_of": datetime.now(UTC).isoformat(),
        "market": "US equities",
        "session_date": session_date,
        "sessions": {
            "RTH": {"label": "RTH", "window": "09:30–16:00 ET"},
        },
        "universe": {
            "name": "Dynamic US liquid top 10",
            "source": "Moomoo CLI: US turnover ranking, basicinfo, snapshot, regular-hours K-line",
            "ranked": len(ranking),
            "eligible": eligible_checked,
            "unique_issuers": len(eligible),
            "requested": config.UNIVERSE_MAX_CANDIDATES,
            "available": len(stocks),
            "excluded": excluded,
        },
        "definitions": {
            "ranking": "Dollar turnover descending, then symbol ascending",
            "share_class_dedup": "One listing per company; the higher-turnover share class is kept",
            "min_price_usd": config.UNIVERSE_MIN_PRICE_USD,
            "max_spread_bps": config.UNIVERSE_MAX_SPREAD_BPS,
            "liquid_count": config.UNIVERSE_MAX_CANDIDATES,
            "path_interval": "15-minute RTH samples plus the latest bar",
        },
        "stocks": stocks,
    }
    temporary = OUTPUT.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(
        f"Wrote {OUTPUT} with {len(stocks)} stocks for RTH {session_date}; "
        f"{eligible_checked} of {len(ranking)} ranked names passed filters "
        f"({len(eligible)} unique companies)",
        flush=True,
    )


if __name__ == "__main__":
    main()
