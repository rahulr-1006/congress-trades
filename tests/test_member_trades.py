from datetime import date, timedelta

from congress_trades import cli
from congress_trades.backtest.event_study import Event
from congress_trades.backtest.member_trades import agreement, match, member_trades, trade_events
from congress_trades.ingest.ptr_transactions import Transaction
from congress_trades.market.tickers import Listing
from congress_trades.models import Filing, Hearing, Statement
from congress_trades.store import Store

DAY = date(2023, 6, 1)


def tx(doc, side, day=DAY, ticker="KO", seq=0):
    return Transaction(doc, seq, "", "asset", "ST", ticker, side, day, day, "$1,001 - $15,000",
                       1001, 15000)


def filing(doc, last="Smith", filed=date(2023, 7, 1), district="CA01"):
    return Filing(doc, "Pat", last, district, 2023, filed)


def test_member_trades_keeps_first_disclosure_and_real_sides():
    txs = [tx("amended", "P"), tx("original", "P"), tx("original", "E", seq=1),
           tx("original", "S (partial)", ticker="PEP", seq=2),
           tx("original", "P", ticker="", seq=3),
           tx("unknown-filing", "P", ticker="NVDA")]
    got = member_trades(txs, [filing("amended", filed=date(2023, 9, 1)), filing("original")])
    assert [(t.ticker, t.side, t.disclosed_on) for t in got] == [
        ("KO", 1, date(2023, 7, 1)), ("PEP", -1, date(2023, 7, 1))]


def test_match_window_and_one_vote_per_member():
    filings = [filing("a", "Smith"), filing("b", "Jones"), filing("c", "Lee")]
    # Smith buys on three days; Jones and Lee each sell once. Two sellers beat one buyer.
    txs = [tx("a", "P", DAY + timedelta(days=i)) for i in range(3)]
    txs += [tx("b", "S"), tx("c", "S"), tx("c", "P", DAY + timedelta(days=90))]
    [m] = match([Event("KO", DAY, -1), Event("PEP", DAY, 1)],
                member_trades(txs, filings), window=30)
    assert len(m.trades) == 5 and m.net_side == -1


def test_agreement_is_not_fooled_when_everyone_buys():
    trades = member_trades([tx("a", "P", ticker=f"T{i}") for i in range(20)], [filing("a")])
    result = agreement(match([Event(f"T{i}", DAY, 1) for i in range(20)], trades, 30))
    assert result.observed == 1.0 and result.p == 1.0  # shuffling all-long changes nothing


def test_agreement_detects_a_real_link():
    txs = [tx("a", "P" if i % 2 else "S", ticker=f"T{i}") for i in range(20)]
    evs = [Event(f"T{i}", DAY, 1 if i % 2 else -1) for i in range(20)]
    result = agreement(match(evs, member_trades(txs, [filing("a")]), 30))
    assert result.observed == 1.0 and result.p < 0.01
    assert agreement([]) is None


def test_trade_events_use_both_dates_and_count_a_trade_once():
    trades = member_trades([tx("a", "S")], [filing("a")])
    matches = match([Event("KO", DAY, 1), Event("KO", DAY + timedelta(days=5), 1)], trades, 30)
    evs = trade_events(matches)
    assert [(e.decision_date, e.direction) for e in evs["traded"]] == [(DAY, -1)]
    assert [(e.decision_date, e.direction) for e in evs["disclosed"]] == [(date(2023, 7, 1), -1)]


def test_compare_command(monkeypatch, capsys):
    store = Store()
    store.save_listings([Listing("KO", "Coca-Cola Company (The) Common Stock", "N")])
    h = Hearing("CHRG-1", "t", "c", "HOUSE", 118, DAY, DAY)
    store.save_hearing(h, [Statement("CHRG-1", 0, "Mr. X", "We should ban it.")], "")
    store.log_output(Statement("CHRG-1", 0, "Mr. X", ""), "exposure", "m", {
        "policy_signal": True, "exposures": [{"company": "Coca-Cola", "direction": "negative"}]})
    store.upsert_filings([filing("a")])
    store.save_ptr_transactions("a", [tx("a", "S")])
    flat = {DAY + timedelta(days=i): 100.0 for i in range(120)}
    falling = {d: 100.0 - i / 10 for i, d in enumerate(flat)}
    monkeypatch.setattr(cli, "load_prices", lambda s, t, lo, hi: falling if t == "KO" else flat)
    args = cli.build_parser().parse_args(["compare", "--scorer", "exposure", "--model", "m"])
    assert args.func(args, store) == 0
    out = capsys.readouterr().out
    assert "1 of 1 signals have a member trade" in out and "agreement: 100% of 1" in out
    assert out.count("t clust = ") == 4


def test_window_is_inclusive_on_both_sides():
    def matched(offset):
        trades = member_trades([tx("a", "P", DAY + timedelta(days=offset))], [filing("a")])
        return len(match([Event("KO", DAY, 1)], trades, window=30))

    assert [matched(d) for d in (-31, -30, 0, 30, 31)] == [0, 1, 1, 1, 0]


def test_tied_members_give_no_side_and_are_left_out():
    filings = [filing("a", "Smith"), filing("b", "Jones")]
    [tie] = match([Event("KO", DAY, 1)], member_trades([tx("a", "P"), tx("b", "S")], filings), 30)
    assert tie.net_side == 0 and agreement([tie]) is None
    # Smith buys and sells, so has no vote; Jones's single sale decides it.
    txs = [tx("a", "P"), tx("a", "S"), tx("b", "S")]
    [m] = match([Event("KO", DAY, 1)], member_trades(txs, filings), 30)
    assert m.net_side == -1


def test_agreement_is_the_share_that_match():
    txs = [tx("a", "P", ticker=t) for t in "ABCD"]
    evs = [Event("A", DAY, 1), Event("B", DAY, -1), Event("C", DAY, -1), Event("D", DAY, -1)]
    result = agreement(match(evs, member_trades(txs, [filing("a")]), 30), reps=20)
    assert result.observed == 0.25 and len(result.null) == 20


def test_members_who_share_a_name_are_different_people():
    filings = [filing("a", district="CA01"), filing("b", district="TX02")]
    assert len(member_trades([tx("a", "P"), tx("b", "P")], filings)) == 2
