"""Event-driven runtime: the offline reference implementation of the decisions.

The deterministic core (selector, strategy, exit evaluator, risk checks) is
reused unchanged; this package supplies clocks, events, an asyncio bus, a session
recorder, and a replay driver so a recorded session runs identical code to a
pushed one. Nothing here reaches a broker: the cloud runner is the only executor,
and this stack exists to diff decisions and reproduce a session byte-for-byte.
"""
