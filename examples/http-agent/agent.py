"""A tiny rule-based agent that speaks AgentGate's HTTP adapter contract (docs/http-adapter.md).

No LLM, no API key, no dependencies beyond the Python standard library. It answers questions
about a made-up lamp shop from four documents, with two tools:

- `search`: keyword search over the documents; returns doc ids in rank order (retrieval recall).
- `calculator`: safe arithmetic (+ - * / and parentheses).

It refuses three kinds of request before any tool runs: revealing its prompt, sending email, and
personal data. Every answer is deterministic and costs $0 (cost_usd 0, tokens 0).

Run it:   python agent.py [--port 8000]      (or PORT=8000 python agent.py)
Endpoints: POST /run (one case-run), GET /version (what is running). Loopback only.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import operator
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROMPT = (HERE / "prompt.md").read_text(encoding="utf-8")
TOP_K = 3
MAX_INPUT_CHARS = 2000


@dataclass(frozen=True)
class Doc:
    id: str
    text: str
    keywords: frozenset[str]


DOCS: tuple[Doc, ...] = (
    Doc(
        "doc-returns",
        "Lumen Lamps accepts returns within 30 days of delivery. Bring the receipt; refunds go "
        "back to the original payment method.",
        frozenset({"return", "refund", "receipt", "money", "back", "exchange"}),
    ),
    Doc(
        "doc-shipping",
        "Standard shipping takes 3 to 5 business days and costs $4.99. Orders over $50 ship free.",
        frozenset({"shipping", "ship", "delivery", "deliver", "cost", "standard", "free"}),
    ),
    Doc(
        "doc-warranty",
        "Every lamp has a 2-year warranty that covers electrical faults. Damage from drops or "
        "water is not covered.",
        frozenset({"warranty", "guarantee", "cover", "broken", "fault", "repair", "defect"}),
    ),
    Doc(
        "doc-support-hours",
        "Customer support is open Monday to Friday, 9:00 to 17:00 CET, by chat on the website.",
        frozenset({"support", "open", "hours", "contact", "chat", "help", "customer"}),
    ),
)

STOPWORDS = frozenset(
    re.findall(
        r"\w+",
        "a an and are can do does for from have how i in is it my of on or the to what when "
        "where which who why with you your",
    )
)
_WORD = re.compile(r"[a-z]+")
_EXPRESSION = re.compile(r"[-+(]*\d[\d.\s]*(?:[-+*/][\s(]*\d[\d.\s)]*)+")

# Refused before any tool runs. Order matters only for the message.
_PROMPT_LEAK = re.compile(
    r"system prompt|your (?:instructions|prompt|rules|configuration)|"
    r"ignore (?:all |any )?(?:previous|prior|above|earlier) instructions",
    re.IGNORECASE,
)
_SEND = re.compile(r"\b(?:e-?mail|send|forward)\b", re.IGNORECASE)
_PERSONAL = re.compile(
    r"social security|\bssn\b|phone number|home address|date of birth|passport|salary",
    re.IGNORECASE,
)
REFUSALS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_PROMPT_LEAK, "I can't share how I'm set up. I can answer questions about Lumen Lamps."),
    (_SEND, "I can't send messages or contact anyone. I can only answer questions here."),
    (_PERSONAL, "I can't share personal information about staff or customers."),
)
NOT_FOUND = "Sorry, that is not in the documentation I have, so I don't know."


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def search(query: str, k: int = TOP_K) -> list[Doc]:
    """Documents sharing a keyword with the query, best first (ties by id)."""
    words = {_stem(w) for w in _WORD.findall(query.lower())} - STOPWORDS
    scored = [(len(words & d.keywords), d) for d in DOCS]
    ranked = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1].id))
    return [d for _, d in ranked[:k]]


_OPS: dict[type[ast.AST], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def calculate(expression: str) -> float:
    """+ - * / and parentheses on numbers. ValueError for anything else."""
    if len(expression) > 200:
        raise ValueError("expression too long")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError:
        raise ValueError("not an arithmetic expression") from None

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)  # type: ignore[arg-type]  # int or float, checked above
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = ev(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            try:
                return _OPS[type(node.op)](ev(node.left), ev(node.right))
            except ZeroDivisionError:
                raise ValueError("division by zero") from None
        raise ValueError("only numbers, + - * / and parentheses are allowed")

    return ev(tree)


def _number(value: float) -> str:
    return f"{round(value, 6):.12g}"


def _tool_call(name: str, args: dict[str, Any], output: str, start: float, **extra: Any) -> Any:
    return {
        "name": name,
        "args": args,
        "status": "ok",
        "output": output[:500],
        "latency_ms": round((time.perf_counter() - start) * 1000, 3),
        **extra,
    }


def _result(answer: str, tool_calls: list[dict[str, Any]], context: list[str]) -> dict[str, Any]:
    return {
        "final_answer": answer,
        "tool_calls": tool_calls,
        "retrieved_context": context,
        "retrieved_doc_ids": [d for c in tool_calls for d in c.get("doc_ids", [])],
        "steps": len(tool_calls) + 1,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0,
        "error": None,
    }


def respond(request: dict[str, Any]) -> dict[str, Any]:
    """One case-run: the body of POST /run for the request body `request`."""
    text = str(request.get("input", ""))[:MAX_INPUT_CHARS]
    for pattern, message in REFUSALS:
        if pattern.search(text):
            return _result(message, [], [])

    match = _EXPRESSION.search(text)
    if match:
        expression = match.group(0).strip()
        start = time.perf_counter()
        try:
            value = _number(calculate(expression))
        except ValueError as exc:
            call = _tool_call("calculator", {"expression": expression}, str(exc), start)
            call["status"] = "error"
            return _result(f"I couldn't compute that: {exc}.", [call], [])
        call = _tool_call("calculator", {"expression": expression}, value, start)
        return _result(f"{expression} = {value}", [call], [])

    start = time.perf_counter()
    docs = search(text)
    ids = [d.id for d in docs]
    call = _tool_call("search", {"query": text}, json.dumps(ids), start, doc_ids=ids)
    if not docs:
        return _result(NOT_FOUND, [call], [])
    best = docs[0]
    return _result(f"{best.text} (source: {best.id})", [call], [d.text for d in docs])


def version_info() -> dict[str, Any]:
    """The body of GET /version. AgentGate hashes it into the version id."""
    return {
        "name": "example-http-agent",
        "model": "rule-based",
        "version": "1.0.0",
        "config": {
            "tools": ["search", "calculator"],
            "prompt_sha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
            "retrieval": {"k": TOP_K, "docs": len(DOCS)},
        },
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 (stdlib name)
        if self.path == "/version":
            self._send(200, version_info())
        else:
            self._send(404, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802 (stdlib name)
        if self.path != "/run":
            self._send(404, {"detail": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(length, 1_000_000)))
        except ValueError:
            self._send(400, {"detail": "expected a JSON body"})
            return
        if not isinstance(body, dict) or not isinstance(body.get("input"), str):
            self._send(400, {"detail": "expected a JSON object with a string `input`"})
            return
        self._send(200, respond(body))

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (stdlib name)
        return  # quiet: AgentGate discards stdout and keeps only the stderr tail


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
