import csv
import importlib.util
import json
import urllib.parse
from datetime import date
from pathlib import Path

import pytest

from congress_trades import http
from congress_trades.ingest import lobbying as lda
from congress_trades.market.tickers import Listing, NameResolver
from congress_trades.signals import lobbying
from congress_trades.store import Store

SCRIPT = Path(__file__).parents[1] / "scripts" / "lobbying_test.py"

HELD = date(2023, 6, 1)


def row(uuid, client="Acme Inc.", posted="2023-04-20T10:00:00-04:00",
        issue="Issues related to PFAS in water.", country="US"):
    return {"filing_uuid": uuid, "client": {"name": client, "country": country},
            "dt_posted": posted, "lobbying_activities": [{"description": issue}]}


def page(*rows, nxt=None):
    return json.dumps({"count": len(rows), "next": nxt, "results": list(rows)}).encode()


@pytest.mark.parametrize("term, expected", [
    ("PFAS", ["PFAS", "PFASs"]), ("lithium battery", ["lithium battery", "lithium batteries"]),
    ("batteries", ["batteries", "battery"]), ("pesticides", ["pesticides", "pesticide"]),
    ("lithium", ["lithium", "lithiums"]), ("asbestos glass", ["asbestos glass", "asbestos glasss"]),
    ('  "alloy"  ', ["alloy", "alloys"]), ("", [])])
def test_forms(term, expected):
    assert lda.forms(term) == expected


@pytest.mark.parametrize("text, expected", [
    ("A ban on Ethylene  Oxide emissions", True), ("ethylene-oxide rules", True),
    ("ethylene and oxide", False), ("polyethylene oxide", False), ("ethylene oxides", True)])
def test_names_product_needs_the_whole_phrase(text, expected):
    assert lda.names_product(text, ["ethylene oxide"]) is expected


def test_query_quotes_phrases_and_sets_the_date():
    url = lda.build_query(["critical minerals"], HELD)
    assert url.startswith("https://lda.gov/api/v1/filings/?")
    assert dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)) == {
        "filing_specific_lobbying_issues": '"critical minerals" OR "critical mineral"',
        "filing_dt_posted_before": "2023-06-01", "page_size": "25"}
    with pytest.raises(ValueError):
        lda.build_query([' " '], HELD)


def test_parse_page():
    bare = {"filing_uuid": "b", "client": None, "dt_posted": "2023-01-02T00:00:00Z",
            "lobbying_activities": [{"description": None}]}
    filings, nxt = lda.parse_page(page(row("a", client=" Acme   Inc. "), bare))
    assert nxt is None
    assert filings[0] == lda.LobbyingFiling(
        "a", "Acme Inc.", "US", date(2023, 4, 20), ("Issues related to PFAS in water.",))
    assert filings[1] == lda.LobbyingFiling("b", "", "", date(2023, 1, 2), ())


@pytest.mark.parametrize("posted, kept", [
    ("2023-05-31T23:59:59Z", True), ("2023-06-01T00:00:00Z", False),
    ("2023-06-01T09:00:00-04:00", False),
    ("2023-05-31T21:00:00-04:00", False),  # already June 1 in UTC: left out, to be safe
    ("2024-01-01T00:00:00Z", False)])
def test_only_filings_posted_before_the_hearing_date_count(posted, kept):
    found = lda.search(["PFAS"], HELD, lambda url: page(row("a", posted=posted)))
    assert bool(found) is kept


def test_search_follows_pages_and_checks_the_issue_text():
    second = lda.API_URL + "?page=2"
    pages = {second: page(row("a"), row("c", issue="Tax matters"))}
    urls = []

    def get(url):
        urls.append(url)
        return pages.get(url) or page(row("a"), row("b"), nxt=second)

    assert [f.uuid for f in lda.search(["PFAS"], HELD, get)] == ["a", "b"]
    assert urls[1:] == [second]


@pytest.mark.parametrize("nxt", ["https://elsewhere.example/?page=2", lda.API_URL + "?page=2"])
def test_search_stops_on_a_foreign_or_repeated_next_page(nxt):
    with pytest.raises(ValueError):
        lda.search(["PFAS"], HELD, lambda url: page(nxt=nxt))


def test_requests_keep_under_the_limit(monkeypatch):
    seen = {}
    monkeypatch.setattr(http, "get", lambda url, **kw: seen.update(kw) or b"")
    lda.fetch(lda.API_URL)
    assert 60 / seen["min_interval"] <= 15


def items(n=32, subject=lambda i: f"chemical{i:02d}"):
    return [{"id": f"CHRG-{i:02d}#1", "date": "2023-06-01", "policy_signal": True,
             "subject": subject(i), "exposures": [{"ticker": "AAA"}, {"ticker": None},
                                                  {"ticker": "BBB"}]} for i in range(n)]


def answered(its, **override):
    return {i["id"]: {"action": "yes", "link0": "yes", "link1": "yes", "link2": "no"} | override
            for i in its}


def test_draw_actions_is_seeded_and_uses_only_right_actions():
    its = items() + [{"id": "CHRG-none#1", "policy_signal": False, "exposures": []}]
    answers = answered(its[:-1])
    answers["CHRG-00#1"]["action"] = "no"
    drawn = lobbying.draw_actions(its, answers, seed=7)
    assert drawn == lobbying.draw_actions(list(reversed(its)), answers, seed=7)
    assert drawn != lobbying.draw_actions(its, answers, seed=8)
    ids = [a["id"] for a in drawn]
    assert len(set(ids)) == 30 and "CHRG-00#1" not in ids
    assert drawn[0]["companies"] == {"AAA": "yes", "BBB": "no"}
    assert drawn[0]["terms"] == [drawn[0]["subject"]] and drawn[0]["held_on"] == "2023-06-01"
    assert all(a["control"] != a["id"] and a["control"] in ids for a in drawn)


def test_control_product_is_different():
    its = items(30, subject=lambda i: ["lithium", "lithium batteries", "PFAS"][i % 3])
    drawn = lobbying.draw_actions(its, answered(its), seed=1)
    subject = {a["id"]: a["subject"] for a in drawn}
    for a in drawn:
        assert ("PFAS" in a["subject"]) != ("PFAS" in subject[a["control"]])
    one = items(30, subject=lambda i: "PFAS")
    with pytest.raises(ValueError, match="different product"):
        lobbying.draw_actions(one, answered(one), seed=1)


def test_draw_refuses_a_partial_review_or_too_few_actions():
    its = items()
    answers = answered(its)
    del answers["CHRG-05#1"]["link2"]
    with pytest.raises(ValueError, match="1 statements"):
        lobbying.draw_actions(its, answers, seed=1)
    with pytest.raises(ValueError, match="only 29"):
        lobbying.draw_actions(its[:29], answered(its), seed=1)


def test_match_clients_counts_what_it_drops():
    resolver = NameResolver([Listing("ALB", "Albemarle Corporation Common Stock", "N")])
    f = [lda.LobbyingFiling(str(i), c, country, HELD, ()) for i, (c, country) in enumerate([
        ("Albemarle Corp", "US"), ("ALBEMARLE CORPORATION", "US"), ("Lithium Association", "CA"),
        ("Bayer AG", "DE"), ("Family Dairy LLC", ""), ("", "US")])]
    assert lobbying.match_clients(f, resolver) == (
        {"ALB": ["ALBEMARLE CORPORATION", "Albemarle Corp"]},
        {"Bayer AG": "foreign", "Family Dairy LLC": "private or unmatched",
         "Lithium Association": "trade group"})


def test_suggestions_are_capped_per_action():
    matched = {f"a{i:02d}": [f"T{j}" for j in range(8)] for i in range(12)}
    drawn = lobbying.draw_suggestions(matched, seed=3)
    assert len(drawn) == len(set(drawn)) == 50
    assert max(sum(a == k for a, _ in drawn) for k in matched) == 5
    assert drawn == lobbying.draw_suggestions(matched, seed=3)
    assert drawn != lobbying.draw_suggestions(matched, seed=4)
    assert len(lobbying.draw_suggestions({"a": ["T"] * 1, "b": list("ABCDEFG")}, seed=1)) == 6


def test_wilson_matches_the_plan():
    low, high = lobbying.wilson(40, 50)
    assert (round(low, 2), round(high, 2)) == (0.67, 0.89)
    assert lobbying.wilson(0, 0) == (0.0, 1.0)


def scored(right=40, missed=10, real_hits=4, control_hits=2, judged=50):
    """One action per suggestion block; the model named M0..M9, correct then wrong."""
    model = {f"M{i}": "yes" if i < 6 else "no" for i in range(10)}
    actions = [{"id": "a", "companies": model}]
    tickers = [f"N{i}" for i in range(missed)] + list(model)
    tickers += [f"Z{i}" for i in range(judged - len(tickers))]
    suggestions = [("a", t) for t in tickers]
    # The first `right` suggestions are right.
    judgments = {s: "yes" if i < right else "no" for i, s in enumerate(suggestions)}
    real = {"a": [f"M{i}" for i in range(real_hits)]}
    control = {"a": [f"M{i}" for i in range(control_hits)]}
    return lobbying.score(actions, real, control, suggestions, judgments)


@pytest.mark.parametrize("change, decision", [
    ({}, "keep"), ({"right": 39}, "drop"), ({"control_hits": 3}, "drop"),
    ({"judged": 49}, "inconclusive"), ({"judged": 49, "right": 0}, "inconclusive"),
    ({"real_hits": 0, "control_hits": 0}, "keep")])
def test_decision(change, decision):
    assert scored(**change)["decision"] == decision


def test_ten_missed_companies_are_needed():
    # 40 right, but only 9 of them outside the model's list: Z-tickers judged wrong.
    model = {f"M{i}": "yes" for i in range(31)}
    suggestions = [("a", t) for t in [*model, *(f"N{i}" for i in range(19))]]
    for n, decision in ((9, "drop"), (10, "keep")):
        judgments = {s: "yes" if i < 31 + n else "unsure" for i, s in enumerate(suggestions)}
        out = lobbying.score([{"id": "a", "companies": model}], {"a": ["M0"]}, {"a": []},
                             suggestions, judgments)
        assert (out["right"], out["missed_companies"], out["decision"]) == (31 + n, n, decision)


def test_score_reports_the_measures():
    out = scored(real_hits=8, control_hits=2)
    assert (out["right"], out["judged"], out["missed_companies"]) == (40, 50, 30)
    assert (out["model_companies"], out["real_matches"], out["control_matches"]) == (10, 8, 2)
    assert out["matched_correct"] == (6, 6) and out["matched_wrong"] == (2, 4)


def test_a_company_counts_once_and_unjudged_is_refused():
    actions = [{"id": "a", "companies": {}}, {"id": "b", "companies": {}}]
    sugg = [("a", "X"), ("b", "X")]
    none = {"a": [], "b": []}
    out = lobbying.score(actions, none, none, sugg, dict.fromkeys(sugg, "yes"))
    assert (out["right"], out["missed_companies"]) == (2, 1)
    with pytest.raises(ValueError, match="not judged"):
        lobbying.score(actions, none, none, sugg, {sugg[0]: "yes", sugg[1]: ""})


def load_script():
    if not SCRIPT.exists():  # scripts/mutation_test.py copies only src/ and tests/
        pytest.skip("scripts/ is not here")
    spec = importlib.util.spec_from_file_location("lobbying_test_script", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_script_runs_every_step_offline(tmp_path):
    script = load_script()
    review, out = tmp_path / "review", tmp_path / "out"
    review.mkdir()
    its = items()
    data = json.dumps(its).replace("<", "\\u003c")
    (review / "review.html").write_text(f"<script>\nconst ITEMS = {data};\n</script>\n")
    (tmp_path / "answers.json").write_text(json.dumps(answered(its)))
    store = Store(review / "review.db")
    store.save_listings([Listing("ALB", "Albemarle Corporation Common Stock", "N")])
    common = ["--out", str(out)]
    reviewed = [*common, "--review", str(review)]
    draw = ["draw", *reviewed, "--answers", str(tmp_path / "answers.json")]
    script.main(draw)
    with pytest.raises(FileExistsError):  # the draw can't be repeated
        script.main(draw)

    calls = []

    def get(url):
        calls.append(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        term = query["filing_specific_lobbying_issues"].split('"')[1]
        return page(row(term, client="Albemarle Corp", issue=f"About {term}."),
                    row(term + "x", client="Some Council", issue=f"About {term}."))

    args = script.argparse.Namespace(out=out)
    script.search(args, get)
    assert len(calls) == 60
    script.search(args, get)  # already saved: no new requests
    assert len(calls) == 60

    script.main(["suggest", *reviewed])
    path = out / "suggestions.csv"
    with path.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 30 and rows[0]["ticker"] == "ALB" and rows[0]["right"] == ""
    with pytest.raises(ValueError, match="not judged"):
        script.main(["score", *reviewed])
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(r | {"right": " Yes "} for r in rows)
    script.main(["score", *reviewed])
    result = json.loads((out / "result.json").read_text())
    assert result["decision"] == "inconclusive" and result["right"] == 30
    assert result["dropped_clients"] == {"trade group": 1}
    assert result["notice"] == lda.NOTICE and len(result["accessed"]) == 1

    drawn = json.loads((out / "actions.json").read_text())
    drawn["actions"][0]["terms"] = ["changed"]
    (out / "actions.json").write_text(json.dumps(drawn))
    with pytest.raises(ValueError, match="was searched with"):
        script.search(args, get)


def test_vowel_y_and_any_issue_or_term():
    assert lda.forms("alloy") == ["alloy", "alloys"]
    two = lda.LobbyingFiling("a", "c", "US", date(2023, 1, 1), ("Taxes", "PFAS rules"))
    assert lda.keep(two, ["PFAS"], HELD)
    assert lobbying.same_product(["cobalt", "lithium"], ["lithium"])


def test_missing_client_name_is_blank():
    filing = lda.parse_page(page(row("a") | {"client": {"name": None, "country": None}}))[0][0]
    assert (filing.client, filing.client_country) == ("", "")


def test_a_foreign_next_page_is_never_requested():
    urls = []
    with pytest.raises(ValueError):
        lda.search(["PFAS"], HELD,
                   lambda url: urls.append(url) or page(nxt="https://elsewhere.example/"))
    assert len(urls) == 1


def test_an_action_without_a_product_is_not_drawn():
    its = items(31, subject=lambda i: "  " if i == 0 else f"chemical{i:02d}")
    assert "CHRG-00#1" not in [a["id"] for a in lobbying.draw_actions(its, answered(its), seed=1)]


def test_outputs_do_not_depend_on_input_order():
    names = ["Zed Council", "Yak LLC", "Abe LLC"]
    resolver = NameResolver([Listing("ZZ", "Zulu Inc. Common Stock", "N"),
                             Listing("AA", "Alpha Inc. Common Stock", "N")])
    f = [lda.LobbyingFiling(c, c, "US", HELD, ()) for c in [*names, "Zulu", "Alpha"]]
    matched, dropped = lobbying.match_clients(f, resolver)
    assert list(matched) == ["AA", "ZZ"] and list(dropped) == sorted(names)
    assert dropped["Yak LLC"] == "private or unmatched"
    one = {"a": ["X", "Y"], "b": ["Z", "W"]}
    other = {"b": ["W", "Z"], "a": ["Y", "X"]}
    assert lobbying.draw_suggestions(one, seed=5) == lobbying.draw_suggestions(other, seed=5)


def test_interval_values():
    assert lobbying.wilson(1, 2) == pytest.approx((0.0945, 0.9055), abs=1e-4)
    assert scored()["interval"] == lobbying.wilson(40, 50)


def test_no_model_companies_means_no_keep():
    suggestions = [("a", f"N{i}") for i in range(50)]
    out = lobbying.score([{"id": "a", "companies": {}}], {"a": []}, {"a": []},
                         suggestions, dict.fromkeys(suggestions, "yes"))
    assert out["decision"] == "drop"


def test_null_activities_mean_no_issue_text():
    [f], _ = lda.parse_page(page(row("a") | {"lobbying_activities": None}))
    assert f.issues == ()
