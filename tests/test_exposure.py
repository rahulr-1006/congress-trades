import json
from argparse import Namespace
from datetime import date
from pathlib import Path

import pytest

from congress_trades import cli, llm
from congress_trades.market.tickers import Listing, MentionIndex, NameResolver
from congress_trades.models import Hearing, Statement
from congress_trades.signals.exposure import exposure_v0, topics, unresolved
from congress_trades.store import Store

LISTINGS = [Listing("KO", "Coca-Cola Company (The) Common Stock", "N"),
            Listing("PEP", "PepsiCo, Inc. - Common Stock", "Q"),
            Listing("TGT", "Target Corporation Common Stock", "N"),
            Listing("NVDA", "NVIDIA Corporation - Common Stock", "Q")]
H = Hearing("CHRG-1", "Food", "Health", "HOUSE", 118, date(2023, 6, 1), date(2023, 9, 1))
BAN = "We must ban this sweetener. PepsiCo has already said that it will comply. " * 4


def exposure(*companies, signal=True):
    return {"exposure": {"policy_signal": signal, "subject": "sweetener", "summary": "",
                         "exposures": [{"company": c, "direction": d, "link": "user",
                                        "mechanism": "m"} for c, d in companies]}}


def events(*outputs, text=BAN):
    items = [(H, Statement("CHRG-1", i, "Mr. X", text)) for i in range(len(outputs))]
    return [(e.ticker, e.direction) for e in exposure_v0(
        items, {("CHRG-1", i): o for i, o in enumerate(outputs)},
        MentionIndex(LISTINGS), NameResolver(LISTINGS), "published")]


@pytest.mark.parametrize("text, expected", [
    ("We should ban PFAS in food packaging.", ["chemicals"]),
    ("Lithium needs a tax credit.", ["batteries and minerals"]),
    ("Ban plastics. End EV mandates, because EVs are costly.",
     ["chemicals", "batteries and minerals"]),
    ("Plastics are everywhere. We should ban smoking.", []),  # different sentences
    ("I urge a ban on assault weapons.", []), ("Thank you for your testimony.", [])])
def test_topic_filter(text, expected):
    assert topics(text) == expected


def test_resolver_matches_whole_names_only():
    r = NameResolver(LISTINGS)
    assert r.find("The Coca-Cola Company") == r.find("Coca-Cola") == "KO"
    assert r.find("Target") == "TGT"  # an everyday word, but here it is known to be a name
    assert r.find("Coca-Cola Imaginary Foods") is None and r.find("") is None


def test_resolver_handles_spacing_suffixes_and_descriptors():
    r = NameResolver([
        Listing("MRK", "Merck & Company, Inc. Common Stock (new)", "N"),
        Listing("JPM", "JP Morgan Chase & Co. Common Stock", "N"),
        Listing("MDLZ", "Mondelez International, Inc. - Class A Common Stock", "Q"),
        Listing("AAA", "Acme Industries Inc. Common Stock", "N"),
        Listing("BBB", "Acme Brands Inc. Common Stock", "N")])
    assert r.find("Merck & Co., Inc.") == r.find("Merck") == "MRK"
    assert r.find("JPMorgan Chase & Co.") == "JPM"
    assert r.find("Mondelez") == "MDLZ"
    assert r.find("Acme") is None  # two listings fit, so don't guess


def test_unlisted_names_are_counted():
    items = [(H, Statement("CHRG-1", i, "Mr. X", BAN)) for i in range(2)]
    outputs = {("CHRG-1", i): {"exposure": {"unlisted": ["Mars"]}} for i in range(2)}
    assert unresolved(items, outputs) == {"Mars": 2}


def test_unnamed_company_becomes_an_event():
    assert events(exposure(("The Coca-Cola Company", "negative"))) == [("KO", -1)]


def test_named_unlisted_and_unsignalled_companies_are_dropped():
    assert events(exposure(("PepsiCo", "negative"), ("Made Up Sodas Inc", "negative"))) == []
    assert events(exposure(("Coca-Cola", "negative"), signal=False)) == []


def test_statements_are_netted_and_repeats_count_once():
    neg, pos = ("Coca-Cola", "negative"), ("Coca-Cola", "positive")
    assert events(exposure(neg), exposure(pos)) == []
    # Three listings in one statement are one vote, so two later statements outweigh them.
    assert events(exposure(neg, neg, neg), exposure(pos), exposure(pos)) == [("KO", 1)]


@pytest.mark.parametrize("name, symbol", [
    ("The Procter and Gamble Company", "PG"), ("Procter & Gamble", "PG"),
    ("Sandisk", "SNDK"), ("S Isk", None)])  # "and" is dropped only as a whole word
def test_resolver_treats_and_like_ampersand(name, symbol):
    resolver = NameResolver([Listing("PG", "Procter & Gamble Company (The) Common Stock", "N"),
                             Listing("SNDK", "Sandisk Corporation - Common Stock", "Q")])
    assert resolver.find(name) == symbol


class StepModel:
    """Answers each exposure question from a script and records what it was asked."""

    def __init__(self, action="restrict", subject="lithium", companies=(), links=None):
        self.answers = {"summary": "s", "subject": subject, "action": action}
        self.companies, self.links, self.asked = list(companies), links or {}, []
        self.last_usage = {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {}}

    def chat(self, system, user, *, max_tokens=1024, schema=None):
        keys = schema["required"]
        if "action" in keys:
            reply = self.answers
        elif "companies" in keys:
            reply = {"companies": self.companies}
        else:
            company = user.splitlines()[0].removeprefix("Company: ")
            self.asked.append(company)
            reply = {"reason": "r", "link": self.links.get(company, "none")}
        return json.dumps(reply)


def trace(model, listed=lambda name: True):
    return llm.trace_exposure(model, H, Statement("CHRG-1", 0, "Mr. X", BAN), listed)


@pytest.mark.parametrize("action, producer, user", [
    ("restrict", "negative", "negative"), ("support", "positive", "positive"),
    ("restrict_imports", "positive", "negative")])
def test_direction_follows_from_action_and_link(action, producer, user):
    out, _ = trace(StepModel(action, companies=["Maker", "Buyer"],
                             links={"Maker": "producer", "Buyer": "user"}))
    assert [(x["company"], x["direction"]) for x in out["exposures"]] == [
        ("Maker", producer), ("Buyer", user)]


@pytest.mark.parametrize("model", [StepModel("none"), StepModel(subject=" ")])
def test_no_specific_subject_or_action_stops_after_one_call(model):
    out, usage = trace(model)
    assert not out["policy_signal"] and out["exposures"] == []
    assert usage == {"prompt_tokens": 10, "completion_tokens": 2}


def test_unlisted_are_not_checked_and_unlinked_are_rejected():
    model = StepModel(companies=["Mars", "Maker", "Maker", "Bystander"],
                      links={"Maker": "producer"})
    out, usage = trace(model, listed=lambda name: name != "Mars")
    assert out["unlisted"] == ["Mars"] and model.asked == ["Maker", "Bystander"]
    assert [x["company"] for x in out["exposures"]] == ["Maker"]
    assert [x["company"] for x in out["rejected"]] == ["Bystander"]
    assert usage["prompt_tokens"] == 40  # two questions about the statement, two checks


def test_extract_sends_each_task_its_own_statements(monkeypatch):
    store = Store()
    store.save_listings(LISTINGS)
    texts = ["Nvidia makes chips.", "We should ban this pesticide.", "Thank you all."]
    store.save_hearing(H, [Statement("CHRG-1", i, "Mr. X", t) for i, t in enumerate(texts)], "")
    options = []

    class FakeEngine(StepModel):
        def __init__(self, path, **kw):
            super().__init__(companies=["Coca-Cola"], links={"Coca-Cola": "user"})
            options.append(kw)

    monkeypatch.setattr(llm, "LlamaCppEngine", FakeEngine)
    monkeypatch.setattr(llm, "run_task", lambda *a: {"signal": 1})
    cli._extract(Namespace(package_id="CHRG-1", model=Path("m.gguf"), prefilter=True,
                           tasks=["signal", "exposure"], min_chars=0, limit=25), store)
    outputs = store.outputs("m.gguf")
    assert {k[1]: list(v) for k, v in outputs.items()} == {0: ["signal"], 1: ["exposure"]}
    assert outputs[("CHRG-1", 1)]["exposure"]["exposures"][0]["direction"] == "negative"
    assert options == [{"grammar_prefilter_p": 0}]  # the shortcut can abort these runs


def test_event_records_its_source_and_needs_a_date():
    st = Statement("CHRG-1", 7, "Mr. X", BAN)
    out = {("CHRG-1", 7): exposure(("Coca-Cola", "negative"))}
    args = (out, MentionIndex(LISTINGS), NameResolver(LISTINGS), "published")
    [e] = exposure_v0([(H, st)], *args)
    assert (e.source, e.decision_date) == ("CHRG-1#7", date(2023, 9, 1))
    unpublished = Hearing("CHRG-1", "Food", "Health", "HOUSE", 118, date(2023, 6, 1))
    assert exposure_v0([(unpublished, st)], *args) == []


def test_company_named_under_another_share_class_is_dropped():
    # The index maps "Google" to GOOGL; the listings also hold GOOG under the same name.
    listings = [Listing("GOOG", "Alphabet Inc. - Class C Capital Stock", "Q"),
                Listing("GOOGL", "Alphabet Inc. - Class A Common Stock", "Q")]
    for text in ("We should regulate Google.", "We should regulate Alphabet."):
        assert exposure_v0([(H, Statement("CHRG-1", 0, "Mr. X", text))],
                           {("CHRG-1", 0): exposure(("Alphabet Inc.", "negative"))},
                           MentionIndex(listings), NameResolver(listings), "held") == []


def test_everyday_word_names_are_dropped_only_when_used_as_names():
    target = exposure(("Target Corporation", "negative"))
    assert events(target, text="We must ban this at Target stores.") == []
    assert events(target, text="We must ban this and target the sellers.") == [("TGT", -1)]


def test_conflicting_directions_in_one_statement_cancel():
    both = exposure(("Coca-Cola", "negative"), ("Coca-Cola", "positive"))
    assert events(both) == [] and events(both, exposure(("Coca-Cola", "negative"))) == [("KO", -1)]


def test_later_statements_can_outvote_the_first():
    neg, pos = exposure(("Coca-Cola", "negative")), exposure(("Coca-Cola", "positive"))
    assert events(pos, neg, neg) == [("KO", -1)] and events(neg, pos, pos) == [("KO", 1)]
