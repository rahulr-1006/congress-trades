"""Data-access behaviour the docs promise: caching, politeness, retries, parsing, storage."""

import io
import json
import os
import time
import urllib.error
import urllib.parse
import zipfile
from datetime import date, datetime, timezone

import pytest

from congress_trades import http
from congress_trades.analysis import most_active
from congress_trades.ingest import hearings, house_ptr
from congress_trades.ingest.people import Participant, resolve_speakers, with_presiding
from congress_trades.market import factors, loader, prices
from congress_trades.market.tickers import Listing
from congress_trades.models import Filing, Hearing, Statement
from congress_trades.store import Store

D = date


# ---------------------------------------------------------------- http: throttle and backoff
@pytest.fixture
def clock(monkeypatch):
    """A fake clock that only sleep() advances, plus a scripted server."""
    state = {"now": 1000.0, "sleeps": [], "calls": [], "script": []}

    def sleep(s):
        state["sleeps"].append(s)
        state["now"] += s

    def urlopen(req, timeout):
        state["calls"].append((state["now"], req.full_url, timeout))
        out = state["script"].pop(0) if state["script"] else b"ok"
        if isinstance(out, Exception):
            raise out
        return io.BytesIO(out)

    monkeypatch.setattr(http.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(http.time, "sleep", sleep)
    monkeypatch.setattr(http.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(http, "_last_call", {})
    return state


def test_requests_to_one_host_are_spaced_but_hosts_are_independent(clock):
    http.get("https://a.test/1", min_interval=2)
    http.get("https://b.test/1", min_interval=2)
    assert clock["sleeps"] == []
    http.get("https://a.test/2", min_interval=2)
    at = [t for t, url, _ in clock["calls"] if "a.test" in url]
    assert at[1] - at[0] == pytest.approx(2)
    clock["now"] += 10
    http.get("https://a.test/3", min_interval=2)  # already waited long enough
    assert len(clock["sleeps"]) == 1


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
def test_transient_statuses_back_off_exponentially(clock, code):
    clock["script"] = [urllib.error.HTTPError("u", code, "", {}, None)] * 3 + [b"done"]
    assert http.get("https://a.test/", min_interval=0) == b"done"
    assert clock["sleeps"] == [1, 2, 4]


def test_default_is_three_retries_and_the_last_error_surfaces(clock):
    clock["script"] = [urllib.error.HTTPError("u", 503, "", {}, None)] * 9
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://a.test/")
    assert len(clock["calls"]) == 4
    clock["script"] = [TimeoutError()] * 9
    with pytest.raises(TimeoutError):
        http.get("https://a.test/", retries=1, timeout=7)
    assert len(clock["calls"]) == 6 and clock["calls"][-1][2] == 7


# ---------------------------------------------------------------- prices
def test_yahoo_request_covers_the_whole_end_day_and_maps_share_classes(monkeypatch):
    urls = []
    monkeypatch.setattr(http, "get", lambda url, **kw: urls.append(url) or b'{"chart": {}}')
    assert prices.fetch_prices("BRK.B", D(2024, 1, 2), D(2024, 1, 5)) == {}
    parsed = urllib.parse.urlparse(urls[0])
    q = urllib.parse.parse_qs(parsed.query)
    assert parsed.path.endswith("/BRK-B")  # Yahoo's spelling of BRK.B
    utc = timezone.utc
    assert int(q["period1"][0]) == datetime(2024, 1, 2, tzinfo=utc).timestamp()
    assert int(q["period2"][0]) == datetime(2024, 1, 6, tzinfo=utc).timestamp()  # exclusive
    assert q["interval"] == ["1d"]


@pytest.mark.parametrize("code, fatal", [(404, False), (400, False), (500, True)])
def test_unknown_symbols_are_empty_but_outages_raise(monkeypatch, code, fatal):
    def get(url, **kw):
        raise urllib.error.HTTPError(url, code, "", {}, None)
    monkeypatch.setattr(http, "get", get)
    if fatal:  # an outage must not be cached as "this company has no prices"
        with pytest.raises(urllib.error.HTTPError):
            prices.fetch_prices("X", D(2024, 1, 1), D(2024, 1, 2))
    else:
        assert prices.fetch_prices("X", D(2024, 1, 1), D(2024, 1, 2)) == {}


def _chart(stamps, **indicators):
    return json.dumps({"chart": {"error": None, "result": [{
        "meta": {"gmtoffset": 9 * 3600}, "timestamp": stamps, "indicators": indicators}]}}).encode()


def test_chart_dates_are_exchange_local_and_fall_back_to_raw_close():
    # 23:30 UTC on Jan 2 is already Jan 3 in Tokyo.
    ts = int(datetime(2024, 1, 2, 23, 30, tzinfo=timezone.utc).timestamp())
    assert prices.parse_chart(_chart([ts], quote=[{"close": [5]}])) == {D(2024, 1, 3): 5.0}


def test_a_listing_whose_history_yahoo_has_withdrawn_has_no_prices():
    # Yahoo's reply for Organon (OGN) in December 2026: known symbol, no timestamps, no closes.
    reply = {"chart": {"error": None, "result": [{
        "meta": {"symbol": "OGN", "gmtoffset": -18000},
        "indicators": {"quote": [{}], "adjclose": [{}]}}]}}
    assert prices.parse_chart(json.dumps(reply).encode()) == {}


def test_price_loader_only_downloads_what_it_lacks(monkeypatch):
    calls = []

    def fetch(symbol, lo, hi):
        calls.append((lo, hi))
        return {d: 1.0 for d in (D(2024, 1, 15), D(2024, 2, 15), D(2024, 3, 15)) if lo <= d <= hi}

    monkeypatch.setattr(loader, "fetch_prices", fetch)
    store = Store()
    jan, feb, mar = (D(2024, 1, 1), D(2024, 1, 31)), D(2024, 2, 28), D(2024, 3, 31)
    assert loader.load_prices(store, "X", *jan) == {D(2024, 1, 15): 1.0}
    loader.load_prices(store, "X", *jan)
    loader.load_prices(store, "X", D(2024, 1, 5), D(2024, 1, 20))
    assert calls == [jan]  # covered ranges never hit the network again
    # Extending re-downloads the union: adjusted closes are only comparable within one download.
    loader.load_prices(store, "X", D(2024, 1, 20), feb)
    loader.load_prices(store, "X", D(2023, 12, 1), D(2024, 1, 10))
    assert calls[1:] == [(D(2024, 1, 1), feb), (D(2023, 12, 1), feb)]
    assert loader.load_prices(store, "X", D(2024, 2, 15), D(2024, 2, 15)) == {D(2024, 2, 15): 1.0}
    assert loader.load_prices(store, "X", D(2024, 2, 1), mar).keys() == {D(2024, 2, 15),
                                                                         D(2024, 3, 15)}
    assert calls[-1] == (D(2023, 12, 1), mar)


# ---------------------------------------------------------------- factors
def test_factor_files_refresh_after_thirty_days(tmp_path, monkeypatch):
    def zipped(text):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("x.csv", text)
        return buf.getvalue()

    urls = []

    def get(url, **kw):
        urls.append(url)
        return zipped(",Mom\n20240102,1.5\n20240103,-999\n" if "Momentum" in url
                      else ",Mkt-RF,SMB,HML,RF\n20240102,1,2,3,0.02\n20240103,1,2,3,0.02\n")

    monkeypatch.setattr(http, "get", get)
    cache = tmp_path / "a" / "b"  # created on demand
    f = factors.load_factors(cache)
    assert f == {D(2024, 1, 2): factors.Factors(0.01, 0.02, 0.03, 0.015, 0.0002)}
    assert all(u.startswith("https://mba.tuck.dartmouth.edu/") for u in urls) and len(urls) == 2
    for age_days, downloads in ((29, 2), (31, 4)):
        old = time.time() - age_days * 86400
        for p in cache.iterdir():
            os.utime(p, (old, old))
        factors.load_factors(cache)
        assert len(urls) == downloads


# ---------------------------------------------------------------- transcripts
def test_fetch_hearing_joins_metadata_and_transcript(monkeypatch):
    mods = (b'<mods xmlns="http://www.loc.gov/mods/v3"><titleInfo><title>T</title></titleInfo>'
            b"<extension><heldDate>2023-05-01</heldDate><dateIngested>2023-09-02</dateIngested>"
            b"<chamber>SENATE</chamber><congress>118</congress></extension></mods>")
    page = b"<pre>\nCOMMITTEE ON FINANCE\n    Senator Wyden. Order.\n[Whereupon, at noon]\nx</pre>"
    urls = []
    monkeypatch.setattr(http, "get", lambda u, **k: urls.append(u) or (
        mods if "mods.xml" in u else page))
    h, stmts, raw = hearings.fetch_hearing("CHRG-118shrg1")
    assert h == Hearing("CHRG-118shrg1", "T", "Committee On Finance", "SENATE", 118,
                        D(2023, 5, 1), D(2023, 9, 2))
    assert stmts == [Statement("CHRG-118shrg1", 0, "Senator Wyden", "Order.")]
    assert "Senator Wyden. Order." in raw and "<pre>" not in raw
    assert urls == ["https://www.govinfo.gov/metadata/pkg/CHRG-118shrg1/mods.xml",
                    "https://www.govinfo.gov/content/pkg/CHRG-118shrg1/html/CHRG-118shrg1.htm"]


def test_committee_header_variants():
    assert hearings.parse_committee("no committee here") == ""
    assert hearings.parse_committee("  COMMITTEE ON WAYS AND MEANS\n  HOUSE") == \
        "Committee On Ways And Means"
    late = "\n" * 200 + "COMMITTEE ON FINANCE"  # deep in the body, not the title page
    assert hearings.parse_committee(late) == ""


@pytest.mark.parametrize("label", ["Ms. Ocasio-Cortez", "Senator Cortez Masto", "Chair Rodgers",
                                   "Secretary Yellen", "The Chairwoman", "Mrs. Kim of California"])
def test_speaker_labels_seen_in_real_transcripts(label):
    text = f"    Mr. Hill. Before.\n    {label}. Hello there.\n"
    assert [(s.speaker, s.text) for s in hearings.parse_statements("P", text)] == [
        ("Mr. Hill", "Before."), (label, "Hello there.")]


def test_three_word_surname():
    # Rep. Monica De La Cruz (R-TX) sits on House Financial Services.
    text = "    Mr. Hill. Before.\n    Ms. De La Cruz. Hello there.\n"
    assert [s.speaker for s in hearings.parse_statements("P", text)] == [
        "Mr. Hill", "Ms. De La Cruz"]
    cruz = Participant("Monica De La Cruz", "member", state="TX")
    people = [cruz, Participant("Ted Cruz", "member", state="TX")]
    assert resolve_speakers(["Ms. De La Cruz"], people) == {"Ms. De La Cruz": cruz}


def test_presiding_member_matched_by_surname_when_given_names_differ():
    people = [Participant("Michael Rogers", "member", state="AL"),
              Participant("Adam Smith", "member"), Participant("Rogers Brown", "witness")]
    marked = with_presiding(people, "Mike Rogers")
    assert len(marked) == 3
    assert resolve_speakers(["The Chairman"], marked)["The Chairman"].name == "Michael Rogers"


# ---------------------------------------------------------------- storage
def test_everything_saved_survives_reopening_the_database(tmp_path):
    db = tmp_path / "sub" / "x.db"  # parent folder is created
    store = Store(db)
    old = Hearing("A", "t1", "c1", "HOUSE", 117, D(2022, 1, 1), None, "hsba00")
    new = Hearing("B", "t2", "c2", "SENATE", 118, D(2023, 1, 1), D(2023, 5, 1), "ssfi00")
    a = [Statement("A", 0, "Mr. X", "short"), Statement("A", 1, "Mr. Y", "exactly ten")]
    store.save_hearing(old, a, "raw A")
    store.save_hearing(new, [], "raw B")
    people = [Participant("Al B", "member", "B1", "D", "CA", "H", "presiding")]
    store.save_participants("A", people)
    listings = [Listing("ZZ", "Z", "Q"), Listing("AA", "A", "N")]
    assert store.save_listings(listings) == 2
    f = Filing("9", "Jo", "Doe", "TX02", 2024, D(2024, 2, 3))
    store.upsert_filings([f])
    store.log_output(a[0], "t", "m", {"v": 1})
    store.log_output(a[0], "t", "m", {"v": 2}, 5.0, {"prompt_tokens": 7, "completion_tokens": 3})
    store.log_output(a[0], "t", "other", {"v": 3})

    again = Store(db)
    assert again.hearings() == [new, old]  # newest first
    assert (again.hearing("A"), again.hearing("nope")) == (old, None)
    assert (again.raw_text("A"), again.raw_text("nope")) == ("raw A", None)
    assert again.statements("A") == a
    assert again.statements("A", min_chars=11) == a[1:] and again.statements("A", 12) == []
    assert again.participants("A") == people
    assert again.listings() == listings  # order kept: first share class wins in the index
    assert again.filings() == [f]
    assert again.outputs("m") == {("A", 0): {"t": {"v": 2}}}  # latest answer wins
    assert again.outputs() == {("A", 0): {"t": {"v": 3}}}
    [row] = again.latency_rows()  # only timed calls
    assert tuple(row) == ("m", "t", 5.0, 7, 3)
    assert not again.has_output(a[1], "t", "m") and not again.has_output(a[0], "u", "m")


def test_resaving_replaces_statements_prices_and_listings():
    store = Store()
    h = Hearing("A", "t", "c", "HOUSE", 118, D(2023, 1, 1))
    store.save_hearing(h, [Statement("A", 0, "x", "1"), Statement("A", 1, "x", "2")], "")
    store.save_hearing(h, [Statement("A", 0, "x", "new")], "")
    assert [s.text for s in store.statements("A")] == ["new"]
    span = (D(2024, 1, 1), D(2024, 1, 31))
    store.save_prices("X", {D(2024, 1, 2): 1.0}, *span)
    store.save_prices("X", {D(2024, 1, 2): 0.5}, *span)  # readjusted after a split
    assert store.prices("X") == {D(2024, 1, 2): 0.5}
    store.save_listings([Listing("A", "a", "Q")])
    store.save_listings([Listing("B", "b", "Q"), Listing("B", "dup", "Q")])
    assert store.listings() == [Listing("B", "b", "Q")]


def test_filings_rank_by_count_then_recency():
    def f(i, last, day):
        return Filing(str(i), "A", last, "CA01", 2024, day)
    fs = [f(1, "Old", D(2024, 1, 1)), f(2, "New", D(2024, 5, 1)), f(3, "Busy", D(2024, 3, 1)),
          f(4, "Busy", D(2024, 2, 1))]
    top = most_active(fs)
    assert [s.name for s in top] == ["A Busy", "A New", "A Old"]
    assert (top[0].filings, top[0].last_filed, top[0].state_district) == (2, D(2024, 3, 1), "CA01")
    assert len(most_active(fs, limit=2)) == 2 and len(most_active(
        [f(i, f"N{i:02}", D(2024, 1, 1)) for i in range(15)])) == 10


def test_ptr_index_fetch_end_to_end(sample_xml, monkeypatch):
    monkeypatch.setattr(house_ptr, "download_index", lambda year: sample_xml)
    assert [f.doc_id for f in house_ptr.fetch_ptrs(2025)] == ["20026001", "20026002", "20026003"]
