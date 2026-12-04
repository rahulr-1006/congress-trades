"""Backfill control flow, with GovInfo replaced by fakes (no network)."""

import urllib.error
from argparse import Namespace
from datetime import date

import pytest

from congress_trades import cli
from congress_trades.ingest.people import Participant
from congress_trades.models import Hearing, Statement
from congress_trades.store import Store

PAT = Participant("Pat A", "member", "A000001", "D", "CA", "H")
COMMITTEES = {
    "CHRG-ok": "Financial Services",
    "CHRG-gone": "Financial Services",
    "CHRG-flaky": "Financial Services",
    "CHRG-ok2": "Financial Services",
    "CHRG-judiciary": "Judiciary",
}


@pytest.fixture
def govinfo(monkeypatch):
    """Fake GovInfo: CHRG-gone 404s, CHRG-flaky times out, the rest succeed."""
    def fetch_meta(pid):
        return {"committees": [("x", COMMITTEES[pid])], "participants": [PAT]}

    def fetch_hearing(pid, meta=None):
        if pid == "CHRG-gone":
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        if pid == "CHRG-flaky":
            raise urllib.error.URLError(TimeoutError("timed out"))
        h = Hearing(pid, "t", COMMITTEES[pid], "HOUSE", 118, date(2023, 6, 14))
        return h, [Statement(pid, 0, "Mr. A", "text")], "raw"

    monkeypatch.setattr(cli.src, "list_packages", lambda year: sorted(COMMITTEES))
    monkeypatch.setattr(cli.src, "fetch_meta", fetch_meta)
    monkeypatch.setattr(cli.src, "fetch_hearing", fetch_hearing)


def backfill(store, committee=("Financial Services",)):
    args = Namespace(year=[2023], committee=list(committee), limit=25)
    return cli._hearings_backfill(args, store)


def test_one_bad_package_does_not_stop_the_backfill(govinfo, capsys):
    store = Store()
    assert backfill(store) == 1  # errors are reported in the exit code
    saved = {h.package_id for h in store.hearings()}
    assert saved == {"CHRG-ok", "CHRG-ok2"}
    assert "Saved 2 hearings, 1 errors." in capsys.readouterr().out


def test_404_is_permanent_but_transient_errors_retry(govinfo):
    store = Store()
    backfill(store)
    assert store.has_hearing("CHRG-gone")  # recorded skip: never fetched again
    assert not store.has_hearing("CHRG-flaky")  # not recorded: next run retries it


def test_committee_skips_are_reconsidered_under_a_new_filter(govinfo, monkeypatch):
    store = Store()
    backfill(store)
    assert store.skip_reason("CHRG-judiciary") == "committee: judiciary"

    # Same filter again: the cached committee names decide, with no MODS request.
    calls = []
    real = cli.src.fetch_meta
    monkeypatch.setattr(cli.src, "fetch_meta", lambda pid: calls.append(pid) or real(pid))
    backfill(store)
    assert "CHRG-judiciary" not in calls

    # A wider filter picks it up, and saving it clears the stale skip.
    backfill(store, committee=("Judiciary",))
    assert store.hearing("CHRG-judiciary") is not None
    assert store.skip_reason("CHRG-judiciary") is None


def test_permanent_skips_stay_skipped_under_any_filter(govinfo, monkeypatch):
    store = Store()
    store.skip_package("CHRG-ok", "no transcript text")
    calls = []
    real = cli.src.fetch_meta
    monkeypatch.setattr(cli.src, "fetch_meta", lambda pid: calls.append(pid) or real(pid))
    backfill(store, committee=())  # empty filter = every committee
    assert "CHRG-ok" not in calls


def test_saved_hearings_keep_their_participants(govinfo):
    store = Store()
    backfill(store)
    assert store.participants("CHRG-ok") == [PAT]


def test_backfill_spans_years_and_limit_is_global(govinfo, monkeypatch):
    by_year = {2022: ["CHRG-ok"], 2023: ["CHRG-ok2", "CHRG-judiciary"]}
    monkeypatch.setattr(cli.src, "list_packages", lambda year: by_year[year])
    store = Store()
    args = Namespace(year=[2022, 2023], committee=[], limit=2)
    assert cli._hearings_backfill(args, store) == 0
    assert {h.package_id for h in store.hearings()} == {"CHRG-ok", "CHRG-ok2"}


def test_sync_rescans_recent_years_without_limit(govinfo, monkeypatch, capsys):
    years = []

    def list_packages(year):
        years.append(year)
        if year == date.today().year:  # current-year sitemap missing: reported, not fatal
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        return sorted(COMMITTEES)

    monkeypatch.setattr(cli.src, "list_packages", list_packages)
    store = Store()
    args = Namespace(years_back=2, committee=[])
    assert cli._hearings_sync(args, store) == 1
    this = date.today().year
    assert years == [this - 2, this - 1, this]
    assert len(store.hearings()) == 3  # every fetchable package, no default limit
    assert f"error {this} sitemap" in capsys.readouterr().out


def test_enrich_adds_participants_to_stored_hearings(govinfo, capsys):
    store = Store()
    h = Hearing("CHRG-ok", "t", "c", "HOUSE", 118, date(2023, 6, 14))
    store.save_hearing(h, [Statement("CHRG-ok", 0, "Mr. A", "x"),
                           Statement("CHRG-ok", 1, "Mr. B", "y")], "raw")
    assert cli._hearings_enrich(Namespace(package_ids=[]), store) == 0
    assert store.participants("CHRG-ok") == [PAT]
    assert "1/2 speakers identified" in capsys.readouterr().out
    assert store.hearings_without_participants() == []
