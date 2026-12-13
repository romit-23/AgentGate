"""Dataset files: the generic validator and `agentgate dataset validate`."""

from agentgate.datasets.commands import register
from agentgate.datasets.validate import (
    DatasetError,
    DatasetReport,
    Kind,
    KindOption,
    ParsedCase,
    Rules,
    check_file,
    validate_file,
)

__all__ = [
    "DatasetError",
    "DatasetReport",
    "Kind",
    "KindOption",
    "ParsedCase",
    "Rules",
    "check_file",
    "register",
    "validate_file",
]
