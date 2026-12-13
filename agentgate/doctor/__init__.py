"""`agentgate doctor`: checks that a repository's AgentGate setup can't be bypassed quietly.

See docs/doctor.md. Exit codes: 0 no gap, 1 at least one gap, 2 usage error.
"""

from agentgate.doctor.checks import run_doctor
from agentgate.doctor.commands import register
from agentgate.doctor.model import CheckResult, Report
from agentgate.doctor.proc import CommandResult, Runner, run_command

__all__ = [
    "CheckResult",
    "CommandResult",
    "Report",
    "Runner",
    "register",
    "run_command",
    "run_doctor",
]
