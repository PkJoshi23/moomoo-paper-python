"""Command-line entry point for the paper-only pilot.

Usage::

    python -m moomoo_pilot.cli --fixture main --output out.json
    python -m moomoo_pilot.cli --fixture empty            # JSON to stdout

The CLI is inspect-only: it never places, modifies, cancels, or confirms an
order. It produces a deterministic JSON payload (``sort_keys=True``) from the
local fixture pipeline.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from moomoo_pilot.pipeline import run_pilot

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the pilot for a fixture and emit deterministic JSON."""
    parser = argparse.ArgumentParser(
        prog="moomoo_pilot.cli",
        description="Paper-only pilot: select a universe, then emit intents (never executed).",
    )
    parser.add_argument("--fixture", default="main", help="Fixture name (default: main).")
    parser.add_argument(
        "--output",
        default=None,
        help="Write JSON to this path; omit to print to stdout.",
    )
    args = parser.parse_args(argv)

    payload = run_pilot(args.fixture)
    text = json.dumps(payload, sort_keys=True, indent=2) + "\n"

    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
