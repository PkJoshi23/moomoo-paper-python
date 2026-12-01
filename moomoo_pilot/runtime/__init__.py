"""Event-driven runtime: async local paper trading against Moomoo OpenD.

This package holds the in-process pipeline that replaces the 10-minute
Cloud-Agent execution loop. The deterministic core (selector, strategy, exit
evaluator, risk checks) is reused unchanged; the runtime supplies clocks,
events, an asyncio bus, an OpenD gateway, a session recorder, and a replay
driver so live and replayed sessions run identical code.
"""
