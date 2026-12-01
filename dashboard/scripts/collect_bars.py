"""Publish completed daily sessions to data/bars.json so the cloud gate can read them.

Reads only: the Moomoo daily history kline for each symbol the panel currently shows.
Never places, modifies, or cancels anything.

The point of this file is the data path. Today a cycle computes ``sma20`` by reading
kline JSON through the agent's own turn, so every indicator number crosses the
transcript. The runner already clones this repository anonymously in step 0, so
bars fetched here reach the gate as bytes that no model transcribed.

The newest session is dropped while it is still forming: an unfinished bar has a
partial volume, and a partial volume reads as a volume collapse to any rule that
compares it to a baseline.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
REPO_BARS = ROOT / "data" / "bars.json"
SNAPSHOT = ROOT / "dashboard" / "data" / "snapshot.json"
ET = ZoneInfo("America/New_York")
MARKET_CLOSE_ET = 16
SESSIONS = 60
MOOMOO = shutil.which("moomoo.cmd") or shutil.which("moomoo")
if not MOOMOO:
    raise RuntimeError("Moomoo CLI is not installed or is not on PATH")
sys.path.insert(0, str(ROOT))
from moomoo_pilot.bars import Bar, BarError  # noqa: E402


def run_json(*args: str) -> dict:
    command = [MOOMOO, *args, "--format", "json"]
    for attempt in range(4):
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", timeout=90
        )
        if result.returncode:
            message = result.stderr.strip()
            if attempt == 3:
                raise RuntimeError(message[:200] or "cli failed")
            retry = re.search(r"retry after (\d+)s", message)
            time.sleep(int(retry.group(1)) + 1 if retry else 5 * (attempt + 1))
            continue
        payload = json.loads(result.stdout)
        if payload.get("code") not in (None, 0) or payload.get("error"):
            raise RuntimeError("history-kline returned an API error")
        return payload
    raise RuntimeError("history-kline failed")


def bare(symbol: str) -> str:
    return symbol.split(".")[-1].upper()


def universe() -> list[str]:
    """Symbols the panel currently shows: held positions plus screened candidates."""
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    names = {bare(row["symbol"]) for row in snapshot.get("positions", [])}
    names |= {bare(row["symbol"]) for row in snapshot.get("candidates", [])}
    return sorted(names)


def daily_bars(symbol: str, sessions: int) -> tuple[list[Bar], bool]:
    """Ascending completed daily bars for ``symbol``, plus whether a partial was dropped."""
    payload = run_json(
        "history-kline",
        f"US.{symbol}",
        "--ktype",
        "2",
        "--num",
        str(sessions),
        "--extended-time",
        "0",
    )
    rows = sorted(payload["data"]["kline_list"], key=lambda row: int(row["date"]))
    bars = [
        Bar(
            date=int(row["date"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        for row in rows
    ]
    today = int(datetime.now(ET).strftime("%Y%m%d"))
    forming = datetime.now(ET).hour < MARKET_CLOSE_ET
    if bars and bars[-1].date == today and forming:
        return bars[:-1], True
    return bars, False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbols", default=None, help="Comma-separated override for the panel universe."
    )
    parser.add_argument(
        "--sessions", type=int, default=SESSIONS, help="Daily bars per symbol to request (max 370)."
    )
    parser.add_argument("--output", default=str(REPO_BARS), help="Where to write the bars file.")
    args = parser.parse_args()

    symbols = (
        sorted({bare(part.strip()) for part in args.symbols.split(",") if part.strip()})
        if args.symbols
        else universe()
    )
    if not symbols:
        raise SystemExit("no symbols to collect: pass --symbols or build the panel snapshot first")

    bars: dict[str, list[list[float | int]]] = {}
    missing: dict[str, str] = {}
    dropped: list[str] = []
    for symbol in symbols:
        try:
            rows, partial = daily_bars(symbol, args.sessions)
        except (RuntimeError, KeyError, ValueError, BarError) as error:
            missing[symbol] = str(error)[:160]
            print(f"  {symbol}: unavailable ({str(error)[:80]})", flush=True)
            continue
        if partial:
            dropped.append(symbol)
        bars[symbol] = [
            [row.date, row.open, row.high, row.low, row.close, row.volume] for row in rows
        ]
        print(f"  {symbol}: {len(rows)} sessions", flush=True)

    document = {
        "schema": 1,
        "as_of": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "ktype": "day",
        "requested_sessions": args.sessions,
        "dropped_partial": dropped,
        "missing": missing,
        "bars": bars,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(document, indent=1, ensure_ascii=False, sort_keys=True)
    output.write_text(rendered + "\n", encoding="utf-8")
    print(
        f"Collected {len(bars)} symbols ({len(missing)} unavailable), "
        f"dropped the forming session for {len(dropped)}, wrote {output.relative_to(ROOT)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
