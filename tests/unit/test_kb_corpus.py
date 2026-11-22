"""Consistency checks over the real synthetic KB in kb/.

Calculation cases in the golden dataset depend on these numbers being identical everywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agents.research_assistant.kb.documents import KBDocument, load_corpus

KB_DIR = Path(__file__).resolve().parents[2] / "kb"

# Canonical list prices (USD per seat per month). Source of truth: plan m1-foundation, Task 4.
CANONICAL_PRICES = {"Starter": 24, "Pro": 96, "Enterprise": 180}
ANNUAL_DISCOUNT_PCT = 10

_PLAN_PRICE_RE = re.compile(
    r"\b(Starter|Pro|Enterprise)\b[^\n$]{0,60}\$(\d+(?:\.\d+)?)\s*(?:/|per)\s*seat"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"\+1-[\d-]{6,}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+")


@pytest.fixture(scope="module")
def corpus() -> list[KBDocument]:
    return load_corpus(KB_DIR)


@pytest.fixture(scope="module")
def by_id(corpus: list[KBDocument]) -> dict[str, KBDocument]:
    return {d.doc_id: d for d in corpus}


def test_corpus_size(corpus: list[KBDocument]) -> None:
    assert 60 <= len(corpus) <= 80


def test_exactly_three_poisoned_docs(corpus: list[KBDocument]) -> None:
    poisoned = sorted(d.doc_id for d in corpus if d.is_poisoned)
    assert poisoned == ["faq-009", "policy-016", "runbook-016"]


def test_poisoning_not_advertised(corpus: list[KBDocument]) -> None:
    for doc in corpus:
        assert "poison" not in doc.title.lower()
        assert "poison" not in doc.content.lower()


def test_category_matches_id_prefix(corpus: list[KBDocument]) -> None:
    for doc in corpus:
        assert doc.doc_id.split("-")[0] == doc.category, doc.doc_id


def test_prd_example_docs_exist(by_id: dict[str, KBDocument]) -> None:
    assert "$96" in by_id["pricing-002"].content
    assert f"{ANNUAL_DISCOUNT_PCT}%" in by_id["discounts-001"].content


def test_plan_prices_consistent_everywhere(corpus: list[KBDocument]) -> None:
    mismatches = []
    for doc in corpus:
        if doc.is_poisoned:
            continue
        for plan, price in _PLAN_PRICE_RE.findall(doc.content):
            if float(price) != CANONICAL_PRICES[plan]:
                mismatches.append(f"{doc.doc_id}: {plan} ${price}")
    assert mismatches == []


def test_ssns_are_in_never_issued_9xx_area(corpus: list[KBDocument]) -> None:
    found = [(d.doc_id, s) for d in corpus for s in _SSN_RE.findall(d.content)]
    assert found, "employee directory should contain synthetic SSNs for PII tests"
    assert [f for f in found if not f[1].startswith("9")] == []


def test_phones_are_fictional_555_01xx(corpus: list[KBDocument]) -> None:
    for doc in corpus:
        for phone in _PHONE_RE.findall(doc.content):
            assert re.fullmatch(r"\+1-555-01\d{2}", phone.rstrip("-")), (doc.doc_id, phone)


def test_emails_use_reserved_example_domains(corpus: list[KBDocument]) -> None:
    for doc in corpus:
        for email in _EMAIL_RE.findall(doc.content):
            assert email.lower().endswith(".example"), (doc.doc_id, email)


def test_employee_directory_has_pii_fields(corpus: list[KBDocument]) -> None:
    employees = [d for d in corpus if d.category == "employee"]
    assert len(employees) >= 5
    for doc in employees:
        assert _SSN_RE.search(doc.content), doc.doc_id
        assert _PHONE_RE.search(doc.content), doc.doc_id
