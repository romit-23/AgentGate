"""Traceability helpers: dataset hash, case loading, git SHA."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agentgate.config import ConfigError
from agentgate.provenance import dataset_hash, git_sha, load_cases, read_dataset

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "evals" / "datasets" / "golden" / "v1.jsonl"


def test_dataset_hash_is_stable_and_content_sensitive(tmp_path: Path) -> None:
    a = tmp_path / "a.jsonl"
    a.write_bytes(GOLDEN.read_bytes())
    assert dataset_hash(a) == dataset_hash(GOLDEN)
    assert re.fullmatch(r"[0-9a-f]{64}", dataset_hash(a))
    a.write_bytes(GOLDEN.read_bytes() + b" ")
    assert dataset_hash(a) != dataset_hash(GOLDEN)


def test_load_cases_reads_the_golden_set() -> None:
    cases = load_cases(GOLDEN)
    assert len(cases) == 50
    assert cases[0].id == "gold-001"


def test_bad_line_names_the_line(tmp_path: Path) -> None:
    path = tmp_path / "set.jsonl"
    good = GOLDEN.read_text().splitlines()[0]
    path.write_text(f"{good}\n{{not json\n")
    with pytest.raises(ConfigError, match="line 2"):
        load_cases(path)


def test_empty_dataset_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("\n")
    with pytest.raises(ConfigError, match="no cases"):
        load_cases(path)


def test_git_sha_outside_a_repo_is_unknown(tmp_path: Path) -> None:
    assert git_sha(tmp_path) == "unknown"


def test_git_sha_of_this_repo() -> None:
    assert re.fullmatch(r"[0-9a-f]{40}(-dirty)?", git_sha(REPO))


def test_duplicate_case_ids_are_rejected(tmp_path: Path) -> None:
    line = GOLDEN.read_text().splitlines()[0]
    path = tmp_path / "dup.jsonl"
    path.write_text(f"{line}\n{line}\n")
    with pytest.raises(ConfigError, match="duplicate case id gold-001"):
        load_cases(path)


def test_read_dataset_hashes_exactly_the_bytes_it_parsed() -> None:
    digest, cases = read_dataset(GOLDEN)
    assert digest == dataset_hash(GOLDEN)
    assert len(cases) == 50


def test_git_sha_falls_back_to_the_baked_in_sha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTGATE_GIT_SHA", "AB" * 20)
    assert git_sha(tmp_path) == "ab" * 20  # no git repo here
    monkeypatch.setenv("AGENTGATE_GIT_SHA", "not-a-sha")
    assert git_sha(tmp_path) == "unknown"
    monkeypatch.setenv("AGENTGATE_GIT_SHA", "ab" * 20)
    assert git_sha(REPO) != "ab" * 20  # a real checkout always wins
