from __future__ import annotations

import pytest

from agents.research_assistant.kb.search import reciprocal_rank_fusion


def test_single_list_scores() -> None:
    fused = reciprocal_rank_fusion([[10, 20]], k=60)
    assert [cid for cid, _ in fused] == [10, 20]
    assert [score for _, score in fused] == pytest.approx([1 / 61, 1 / 62])


def test_item_in_both_lists_beats_item_in_one() -> None:
    fused = reciprocal_rank_fusion([[1, 2, 3], [3, 4, 5]], k=60)
    assert fused[0][0] == 3
    assert fused[0][1] == pytest.approx(1 / 63 + 1 / 61)


def test_ties_broken_by_id() -> None:
    fused = reciprocal_rank_fusion([[7], [5]], k=60)
    assert [cid for cid, _ in fused] == [5, 7]


def test_empty_inputs() -> None:
    assert reciprocal_rank_fusion([]) == []
    assert reciprocal_rank_fusion([[], []]) == []
