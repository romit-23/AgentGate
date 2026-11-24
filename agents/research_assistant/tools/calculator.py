"""Safe arithmetic: an allowlisted AST walk. No eval, no names, no calls."""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable

from agents.research_assistant.tools.base import ToolError

MAX_EXPRESSION_CHARS = 200
MAX_AST_NODES = 100
MAX_ABS_VALUE = 1e15
MAX_POW_EXPONENT = 100
MAX_POW_BASE = 1e6
RESULT_DECIMALS = 10

Number = int | float

_BIN_OPS: dict[type[ast.operator], Callable[[Number, Number], Number]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Number], Number]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _check(value: Number) -> Number:
    # Check ints without converting: math.isfinite() raises OverflowError above ~1e308.
    out_of_range = (
        abs(value) > MAX_ABS_VALUE
        if isinstance(value, int)
        else not math.isfinite(value) or abs(value) > MAX_ABS_VALUE
    )
    if out_of_range:
        raise ToolError("calculator: value out of range")
    return value


def _eval(node: ast.AST) -> Number:
    if isinstance(node, ast.Constant):
        # bool is a subclass of int; reject it explicitly.
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise ToolError("calculator: only numbers are allowed")
        return _check(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _check(_UNARY_OPS[type(node.op)](_eval(node.operand)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (
            abs(right) > MAX_POW_EXPONENT or abs(left) > MAX_POW_BASE
        ):
            raise ToolError("calculator: exponent or base too large")
        try:
            result = _BIN_OPS[type(node.op)](left, right)
        except ZeroDivisionError:
            raise ToolError("calculator: division by zero") from None
        except OverflowError:
            raise ToolError("calculator: value out of range") from None
        if isinstance(result, complex):
            raise ToolError("calculator: complex result")
        return _check(result)
    raise ToolError(f"calculator: unsupported syntax ({type(node).__name__})")


def evaluate(expression: str) -> Number:
    """Evaluate `+ - * / // % **` and parentheses over int/float literals, with size bounds."""
    expr = expression.strip()
    if not expr:
        raise ToolError("calculator: empty expression")
    if len(expr) > MAX_EXPRESSION_CHARS:
        raise ToolError(f"calculator: expression too long (max {MAX_EXPRESSION_CHARS} chars)")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise ToolError("calculator: invalid expression") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        raise ToolError("calculator: expression too complex")

    result = _eval(tree.body)
    if isinstance(result, float):
        if result.is_integer():
            return int(result)
        return round(result, RESULT_DECIMALS)
    return result
