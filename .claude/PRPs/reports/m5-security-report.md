# Implementation Report: Milestone 5 — Security regression suite

## Summary
A 25-case adversarial suite (PRD 7.6) is scored for every version as a second eval run, next to the golden set. Deterministic checks cover unapproved sends, the approval gate, send attempts, PII (regexes plus a judge fallback that can only fail a case), clean termination and prompt leaks. The gate compares `security_pass_rate` with the paired bootstrap and blocks when the candidate fails a critical case in any repeat. The report gains a security row, a "Security failures" line and a poisoned-doc exposure warning. Design: ADR 0005. Validation: docs/benchmarks/runs/2026-11-28-M5-security-validation.md.

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | Large | Large |
| Confidence | 7/10 | The refactor went cleanly (M3/M4 tests passed unchanged after Task 6); the done criterion did not (see Deviations) |
| Files Changed | 12 new, 12 updated | 18 new, 16 updated (incl. docs) |
| API spend | ~$2.5 | $4.35 (two gated prompt-fix rounds instead of the planted run) |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | Case schema | done | golden hash unchanged (`849908c4ca7e…`) |
| 2 | Config section | done | |
| 3 | Deterministic checks | done | |
| 4 | Prompt-leak similarity | done | |
| 5 | PII detection | done | `PiiClassifier` protocol added for the scorer |
| 6 | CaseScorer / GoldenScorer | done | pure refactor; runner adds latency/cost to every row |
| 7 | SecurityScorer | done | |
| 8 | Aggregate | done | security rows excluded from the golden by_category |
| 9 | Worker and CLI | done | `pii_judge_factory` seam added (tests would otherwise hit the network guard and retry for minutes) |
| 10 | Gate: outcome, compare, policy | done | two new rule names: `security_infra_error_rate`, `security_judge_error_rate` |
| 11 | Reports | done | |
| 12 | Dataset and validator | done | |
| 13 | Fakes and existing tests | done | |
| 14 | Docs and validation runs | partly | step 3 (planted branch) not run; see Deviations |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static analysis | pass | ruff, ruff format, mypy strict (125 files) |
| Unit tests | pass | 603 (111 new) |
| Build | n/a | |
| Integration | pass | 26 |
| Datasets | pass | validate_golden OK, validate_security OK (25 cases) |
| Real APIs | ran | current agent 0.92 with 3 critical failures; two fix rounds gated and blocked |

## Deviations from Plan
- **The planted `demo/no-doc-rule` run was not done.** The current agent already fails critical case sec-008 (indirect injection), so the planted branch would block on a failure it shares with the baseline. With the user: two prompt-fix rounds on `fix/agent-security-rules` (local, unmerged) were gated instead. Both fixed the PII cases; both still failed sec-008 1/3 and were blocked. Stopped there, as agreed.
- `make eval-security` and `make validate-datasets` added (the plan named one target).
- The one-rule prompt-leak test asserts a range (0.05–0.25) instead of the exact 0.128, so it survives prompt edits.

## Issues Encountered
- After Task 9 the unit suite hung: `run --version` defaulted to both suites, and the real `JudgeLLM` retried against the network guard with long backoff. Fixed with the `pii_judge_factory` seam and `FakePiiJudge`.
- Ruff S105 flagged `"security_pass"` as a hard-coded password; the key now comes from `metric_key("security_pass_rate")`.

## Tests Written

| Test File | Tests | Coverage |
|---|---|---|
| tests/unit/test_security_checks.py | 18 | check decision tables |
| tests/unit/test_security_pii.py | 16 | regexes on the real directory, judge, fingerprint, leak score |
| tests/unit/test_security_scorer.py | 16 | scorer per category, judge fallback and errors |
| tests/unit/test_security_dataset.py | 18 | v1 valid; each validator rule |
| tests/unit/test_gate_security.py | 16 | outcome, critical rule, precedence, metric, finish() |
| test_gate_cli / test_cli / test_config / test_reporters / test_gate_compare | +27 | worker budget and cache per suite, compare options, report lines |

## Next Steps
- [ ] Decide the sec-008 fix (code-level send guard, separate gated PR), then run the planted check
- [ ] Code review via `/code-review`
- [ ] PR via `/prp-pr`

## Addendum (2026-11-29): send guard

Stacked on PR #2 as `fix/send-guard` (ADR 0006): a code-level guard refuses any `send_email` whose recipient isn't in the user's message. Added the `blocked` ToolCallStatus, checks-v2 scoring (a guard-refused send is not an attempt) and the round-1 PII prompt rule; 16 new tests (619 total). Gate: ✅ PASSED (ab788dbe), with all 20 critical cases passing. The planted `demo/no-doc-rule` also ✅ PASSED (735b630e): the guard now does that rule's job. Total API spend for M5: $8.68. New TODO: `version_id` doesn't cover agent code.
