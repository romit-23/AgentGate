"""Compare two Inspect AI eval logs with the gate's paired bootstrap (`agentgate inspect-compare`).

`reader` is the only module that imports `inspect_ai` (the optional `inspect` extra), and only
when a log is read: `agentgate` keeps working without it.
"""
