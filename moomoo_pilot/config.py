"""Frozen paper-mode configuration and fail-closed guards.

Network access, moomoo MCP calls, and live order execution are prohibited for
this package. Paper trading is the only permitted mode and the guard below
fails closed if live mode is ever requested.
"""

PAPER_TRADING_ONLY: bool = True

UNIVERSE_TOP_N_TURNOVER = 25
UNIVERSE_MIN_PRICE_USD = 5.0
UNIVERSE_MAX_SPREAD_BPS = 10.0
UNIVERSE_MAX_QUOTE_AGE_SECONDS = 30.0
UNIVERSE_MAX_CANDIDATES = 10
ALLOWED_SECURITY_TYPE = "STOCK"

MAX_CONCURRENT_POSITIONS = 10
MAX_ORDER_NOTIONAL_USD = 1000.0
MIN_TOTAL_ASSETS_USD = 999500.0
MAX_TOTAL_ORDERS_PER_RUN = 3

EXIT_STOP_LOSS_PCT = 5.0
EXIT_TAKE_PROFIT_PCT = 10.0
MAX_SELL_ORDERS_PER_RUN = 3
EXIT_MAX_SLIPPAGE_PCT = 2.0
EXIT_MAX_SPREAD_BPS = 50.0
EXIT_MAX_QUOTE_AGE_SECONDS = 30.0
NO_REBUY_AFTER_SELL_SAME_DAY = True

# Daily-bar indicators. The collector publishes completed sessions into the
# repository and moomoo_pilot.bars reads them, so these windows are what a cycle can
# actually compute: a symbol with fewer than BARS_MIN_SESSIONS rows is rejected at
# parse time rather than scored on a short history.
BARS_MIN_SESSIONS = 20
ATR_WINDOW = 14
RVOL_WINDOW = 20
OB_LOOKBACK = 30
OB_IMPULSE_CANDLES = 2
OB_IMPULSE_VOLUME_MULTIPLE = 1.5
# A zone only trades while it is recent. Without this bound the scan reaches back
# through a whole quarter and reports a block price has since broken down through.
OB_MAX_AGE_SESSIONS = 10

# How long a pulled market state may be reused before the engine asks again.
# Ticks arrive far faster than this, so one pull covers many decisions; a shorter
# window would flood the OpenD thread bridge on a busy universe.
MAX_SESSION_STATE_AGE_SECONDS = 5.0

# Observed 2026-11-30 from the live feed: US regular trading hours report
# AFTERNOON (14:47Z and 20:50Z), pre-market reports PRE_MARKET_BEGIN, and the
# period after the close reports AFTER_HOURS_END. The literal string TRADING is
# never emitted for US, so any guard written against it blocks every order.
US_REGULAR_SESSION_STATES = frozenset({"AFTERNOON"})

PAPER_ACCOUNT_ID = "5829703"
PAPER_MARKET_ID = 100


def assert_paper_only() -> None:
    """Fail closed unless paper-only mode is enabled.

    Raises:
        RuntimeError: if :data:`PAPER_TRADING_ONLY` is not ``True``.
    """
    if not PAPER_TRADING_ONLY:
        raise RuntimeError("live trading is prohibited; PAPER_TRADING_ONLY must be True")
