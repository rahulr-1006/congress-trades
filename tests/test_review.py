import json
from pathlib import Path

import pytest

from congress_trades.training.review import page_items, report, score, tally

TEMPLATE = Path(__file__).parent.parent / "scripts" / "exposure_review.html"


def item(id, *companies, signal=True, **over):
    return {"id": id, "policy_signal": signal, "subject": "PFAS" if signal else "",
            "action": "restrict" if signal else "none", "topics": ["chemicals"],
            "exposures": [{"company": c, "link": "producer", "direction": "negative"}
                          for c in companies], "rejected": [], "unlisted": [], **over}


def counts(result, name):
    t = result["tallies"][name]
    return t["right"], t["wrong"], t["unsure"]


def test_items_are_read_back_from_the_real_template():
    items = [item("A#1", "3M", subject="</script> x];")]
    data = json.dumps(items).replace("<", "\\u003c")
    assert page_items(TEMPLATE.read_text().replace("/*DATA*/[]", data)) == items
    with pytest.raises(ValueError, match="not a review page"):
        page_items("<html></html>")


def test_wilson_interval_leaves_out_unsure():
    t = tally(["yes"] * 8 + ["no"] * 2 + ["unsure"] * 5)
    assert (t["right"], t["wrong"], t["unsure"], t["share"]) == (8, 2, 5, 0.8)
    assert t["low"] == pytest.approx(0.4902, abs=1e-4)
    assert t["high"] == pytest.approx(0.9433, abs=1e-4)
    assert tally(["unsure"])["share"] is None


def test_each_wrong_chain_is_blamed_on_its_first_wrong_step():
    items = [item("A#1", "3M", "Tesla", "Dow", "Chemours"), item("B#1", "3M")]
    result = score(items, {
        "A#1": {"action": "yes", "link0": "yes", "dir0": "yes", "link1": "no",
                "link2": "yes", "dir2": "no", "link3": "unsure"},
        "B#1": {"action": "no", "link0": "yes", "dir0": "no"}})
    assert counts(result, "action") == (1, 1, 0)
    assert counts(result, "link") == (3, 1, 1)
    assert counts(result, "link: chemicals") == (3, 1, 1)
    assert counts(result, "direction") == (1, 2, 0)
    assert counts(result, "direction, action right") == (1, 1, 0)
    assert counts(result, "whole chain") == (1, 3, 1)
    assert result["first_error"] == {"action": 1, "link": 1, "direction": 1}
    assert [(e["id"], e["step"]) for e in result["errors"]] == [
        ("A#1", "link"), ("A#1", "direction"), ("B#1", "action"), ("B#1", "direction")]


def test_old_direction_mark_is_ignored_once_the_link_is_wrong():
    result = score([item("A#1", "3M")], {"A#1": {"action": "yes", "link0": "no", "dir0": "yes"}})
    assert result["finished"] == 1
    assert "direction" not in result["tallies"]


def test_a_wrong_nobody_is_a_missed_action():
    result = score([item("A#1", signal=False), item("B#1", signal=False)],
                   {"A#1": {"none": "no"}, "B#1": {"none": "yes"}})
    assert counts(result, "nobody affected") == (1, 1, 0)
    assert "action" not in result["tallies"]
    assert [e["id"] for e in result["errors"]] == ["A#1"]


def test_unfinished_statements_are_not_scored_and_gaps_are_flagged():
    items = [item("A#1", "3M"), item("B#1"), item("C#1"), item("D#1")]
    result = score(items, {
        "A#1": {"action": "no", "link0": "yes"},  # up/down still missing
        "B#1": {"missed": ""}, "C#1": {"action": "yes"}, "Z#9": {"action": "yes"}})
    assert (result["finished"], result["started"], result["skipped"]) == (1, 1, 2)
    assert counts(result, "action") == (1, 0, 0)
    assert result["unknown_ids"] == ["Z#9"]
    text = report(result)
    assert "1 of 4 statements finished (1 partly done" in text
    assert "2 skipped" in text and "1 answers are not on this page" in text


def test_notes_show_what_the_model_had_left_out():
    items = [item("A#1", rejected=[{"company": "Dow"}], unlisted=["Solvay"])]
    result = score(items, {"A#1": {"action": "yes", "missed": " Chemours "}})
    assert result["notes"] == [{"id": "A#1", "note": "Chemours", "subject": "PFAS",
                                "left_out": ["Dow", "Solvay"]}]
    assert "PFAS: Chemours  [left out: Dow, Solvay]" in report(result)


def test_unknown_mark_is_an_error():
    with pytest.raises(ValueError, match="A#1 action: unknown mark 'maybe'"):
        score([item("A#1")], {"A#1": {"action": "maybe"}})


def test_no_answers_yet():
    result = score([item("A#1")], {})
    assert result["finished"] == 0 and result["skipped"] == 0
    assert "0 of 1" in report(result)


def test_a_statement_with_a_link_unmarked_is_not_finished():
    result = score([item("A#1", "3M")], {"A#1": {"action": "yes"}})
    assert (result["finished"], result["started"]) == (0, 1)


def test_right_and_unsure_chains_are_not_swapped():
    items = [item("A#1", "3M"), item("B#1", "3M"), item("C#1", "3M")]
    yes = {"action": "yes", "link0": "yes", "dir0": "yes"}
    result = score(items, {"A#1": yes, "B#1": yes, "C#1": yes | {"dir0": "unsure"}})
    assert counts(result, "whole chain") == (2, 0, 1)


def test_report_prints_counts_share_and_interval():
    items = [item(f"{i}#1", signal=False) for i in range(3)]
    text = report(score(items, {"0#1": {"none": "yes"}, "1#1": {"none": "no"},
                                "2#1": {"none": "unsure"}}))
    row = next(line for line in text.splitlines() if line.startswith("nobody affected"))
    assert row.split() == ["nobody", "affected", "1", "1", "1", "50%", "(9%-91%)"]
    only_unsure = report(score(items[:1], {"0#1": {"none": "unsure"}}))
    rows = [x.split() for x in only_unsure.splitlines()]
    assert ["nobody", "affected", "0", "0", "1", "-"] in rows
