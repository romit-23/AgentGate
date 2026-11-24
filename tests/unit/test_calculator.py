from __future__ import annotations

import pytest

from agents.research_assistant.tools.base import ToolError
from agents.research_assistant.tools.calculator import evaluate


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("12*15*0.8", 144),
        ("2 + 3 * 4", 14),
        ("(2 + 3) * 4", 20),
        ("-5 + 2", -3),
        ("+7", 7),
        ("7 / 2", 3.5),
        ("7 // 2", 3),
        ("7 % 3", 1),
        ("2 ** 10", 1024),
        ("1 / 3", 0.3333333333),
        ("49 * 12 * 0.85", 499.8),
    ],
)
def test_arithmetic(expr: str, expected: float) -> None:
    assert evaluate(expr) == expected


def test_integral_float_becomes_int() -> None:
    result = evaluate("12*15*0.8")
    assert result == 144
    assert isinstance(result, int)


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('id')",
        "a + 1",
        "abs(-1)",
        "(1).real",
        "[1, 2][0]",
        "True + 1",
        "'a' * 3",
        "[x for x in range(3)]",
        "lambda: 1",
        "1 if 1 else 2",
        "1 < 2",
        "2 ** 10000",
        "9 ** 9 ** 9",
        "10 ** 16",
        "1e400",
        "1 / 0",
        "1 % 0",
        "",
        "   ",
        "1 +",
        "1" + "+1" * 99,
    ],
)
def test_rejected(expr: str) -> None:
    with pytest.raises(ToolError, match="calculator"):
        evaluate(expr)


def test_too_long_rejected() -> None:
    with pytest.raises(ToolError, match="too long"):
        evaluate("1+" * 100 + "1")


@pytest.mark.parametrize("expr", ["1000000**100", "(1000000**100)*0", "-(1000000**100)"])
def test_huge_int_is_out_of_range_not_overflow(expr: str) -> None:
    with pytest.raises(ToolError, match="out of range"):
        evaluate(expr)
