"""Backfill control flow, with GovInfo replaced by fakes (no network)."""

import urllib.error
from argparse import Namespace
from datetime import date

import pytest

from congress_trades import cli
from congress_trades.models import Hearing, Statement
from congress_trades.store import Store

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
        return {"committees": [("x", COMMITTEES[pid])]}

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
    args = Namespace(year=2023, committee=list(committee), limit=25)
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
