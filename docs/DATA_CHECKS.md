# Data checks (Phase 2, 2026-12-24)

Automatic checks on the stored tables. They only read, need no network, and take about 10 seconds
(30 with `--events`).

```bash
python scripts/check_data.py --db data/audit.db                       # exits 1 if a run should stop
python scripts/check_data.py --db data/audit.db --events              # + backtest entry dates
python scripts/check_data.py --db data/audit.db --save-snapshot runs/snap.json
python scripts/check_data.py --db data/audit.db --snapshot runs/snap.json   # what changed since?
```

- **STOP**: results computed on this data could be wrong, so don't start a run.
- **WARN**: known or tolerable. The rows to leave out, or the coverage to report, are listed.

Code: `src/congress_trades/quality/`. Tests: `tests/test_data_checks.py`.

## Result on the audit copy

Two checks would stop a run today:

- **`expected_listings`**: UnitedHealth, UPS, United Airlines and United Rentals are missing. The code fix is on
  `matching-fixes`; the list still needs a new download.
- **`late_entries`**: 25 of 1,582 dev mention events. The backtest now skips these (`f41a8eb`, merged),
  so this can become a WARN that counts skipped events.

## The checks

| Check | On failure | Finds | Today |
| --- | --- | --- | --- |
| `schema` | STOP | Missing column. Nothing else runs | ok |
| `unique_keys` | STOP | Duplicate keys | ok |
| `required_values` | STOP | Empty text, "None", "nan" | ok |
| `allowed_values` | STOP | Unknown codes, text where a number belongs | ok |
| `date_format` | STOP | Dates not written YYYY-MM-DD, or that don't exist | ok |
| `joins` | STOP | Orphan rows; a filing's trade count that doesn't match | ok |
| `statement_numbering` | STOP | Gaps in a hearing's statements | ok |
| `publication_date` | STOP | Published before or on the hearing day; over 5% of hearings sharing one date | ok |
| `people_present` | STOP | Over 1% of hearings list nobody | ok |
| `hearings_without_people` | WARN | Each hearing that lists nobody | 1 |
| `speakers` | WARN | Hearings where most turns match no listed person | 58 |
| `long_statements` | WARN | Over 20,000 characters: probably an appended document | 606 |
| `output_alignment` | STOP | Model answers that fit a neighbouring statement better than their own | ok |
| `invented_companies` | WARN | Hearings where no company the model named appears | 10 |
| `truncated_outputs` | WARN | Answers based on the first 6,000 characters only | 774 |
| `expected_listings` | STOP | Any of 35 large companies missing from the listings | 4 |
| `former_listings` | WARN | Failed or merged companies missing from the listings | 8 of 8 |
| `reused_tickers` | WARN | Symbol now used by another company, or renamed | 11 |
| `unlisted_tickers` | WARN | Traded symbols missing from the listings | 839 |
| `trade_dates` | WARN | Not in the order traded, notified, filed | 123 rows |
| `trade_dates_share` | STOP | The same, for over 1% of trades | ok (0.5%) |
| `trade_amounts` | STOP | Stored range differs from the printed one | ok |
| `garbled_tickers` | WARN | Ticker printed in the filing but not read | 233 |
| `unread_filings` | WARN | Members with scanned filings | 41 |
| `duplicate_filings` | WARN | Two filings with identical trades | 9 pairs |
| `price_calendar` | STOP | Missing or impossible trading days, against the NYSE's own holiday rules | ok |
| `duplicate_hearings` | STOP | Two hearings with the same statements | not run on the audit copy |
| `price_spikes` | STOP | A large one-day move undone the next day | not run on the audit copy |
| `price_ends` | WARN | A price history that stops early | not run on the audit copy |
| `price_values` | STOP | Zero, negative or empty prices | ok |
| `price_identity` | STOP | One company's prices under two symbols | ok |
| `price_shift` | STOP | Prices stored a day early or late | ok |
| `price_jumps` | WARN | One-day moves close to a stock split | 103 |
| `golden_records` | STOP | Any difference from 30 facts typed in from source documents | ok |
| `late_entries` | STOP | First price over 7 days after the decision | 25 |
| `snapshot` | STOP | Rows changed or lost since the last accepted copy | ok |

`output_alignment` first flagged 7 hearings. All 7 turned out to be companies Llama invented, such as
Lockheed Martin in hearings that never mention it, so they moved to `invented_companies`. Scoring already
drops them, because the company must also be found in the text.

## Proof that they fail

The tests build a small clean database, confirm every check is quiet, then break one thing at a time.
All 53 corruptions are caught by the check named for them, and a test fails if a check has no
corruption. They include all 15 the testing session proposed.

Real data, broken everywhere at once in memory:

| Corruption | Caught |
| --- | --- |
| Every model answer moved to the next statement | 745 of 910 hearings one by one; the overall rate falls from 97-99% to 7-8%, so the run stops |
| Every stock's prices one day late | 310 of 358 stocks |
| Every stock with an unadjusted 2-for-1 split | 304 of 358 |
| Every stock with an unadjusted 3-for-2 split | 304 of 358 |
| Trade day and month swapped where possible | 5,489 of about 9,564 trades |

## What they can't see

- **A swapped buy and sell, or a lost page**, unless it is in one of the 6 filings read by hand or happened
  after a snapshot. The first snapshot was taken from today's data, so it can't show earlier errors.
- **A shifted price in a stock that ignores the market**, such as Coca-Cola or Con Edison.
- **Another company's prices**, unless that company is stored too. This needs a second price source.
- **Wrong speakers.** `speakers` finds labels that match nobody, not turns credited to the wrong person.

Probed on the synthetic test database on 2026-12-26. None of these trips a regular check. All but the
first are noticed by `--snapshot`, and only for rows that were in an earlier snapshot, so none is caught
when data first loads:

- **Misplaced answers of tasks other than `combined`.** `output_alignment` reads only `combined`. Extra
  rows are new, so the snapshot doesn't report them either.
- **A 5-for-4 split.** `price_jumps` looks for ratios from 3-for-2 upwards.
- **Part of one stock's history shifted a day** (tried with 40%). `price_shift` compares the whole series.
- **Prices frozen for weeks.** No check looks for a repeated close.
- **A trade date a year off**, when it still precedes the notice and filing dates.
- **Empty model answers.** An empty company list passes.

Also:

- **Two hearings' answers swapped.** `invented_companies` can notice it, but it only warns. The synthetic
  database stops on it only because its company names rotate, so don't count on that.
- **The limits in `price_shift` (0.2 and 0.15) and `price_jumps` (5%) have no edge tests on this
  branch.** Commit `20fb85e` on `matching-fixes` adds them.
- **Mentions that are the wrong meaning of a name**, such as "Intel" for intelligence. No check reads the
  matched text.

## Speaker details for 2022-23

Downloaded from GovInfo into the audit copy on 2026-12-24: 5 hearings as a trial, then 620. Every other
table is byte-for-byte the same as before.

| | Hearings 2022-23 | Hearings 2024-26 |
| --- | --- | --- |
| Hearings with people listed | 624 of 625 | 521 of 521 |
| Speaker labels matched to one person | 11,541 of 12,553 (92%) | 9,501 of 10,421 (91%) |
| Turns matched | 135,186 of 151,596 (89%) | 113,976 of 132,260 (86%) |
| Turns by a member with an ID | 79,180 (52%) | 67,908 (51%) |
| Turns by a witness | 54,595 (36%) | 44,896 (34%) |
| Turns by a member without an ID | 1,411 (1%) | 1,172 (1%) |

381 different members appear in the 2022-23 lists. The 16,410 unmatched turns there:

- **13,616: the surname isn't on GovInfo's list.** Often military and cabinet witnesses, and chairs.
- **2,017: several people share the surname**, such as two members named Carter.
- **777: "The Chairman", with no presiding member identified.**

Armed Services has 54 of the 58 hearings where most turns match nobody. `CHRG-117shrg59798` lists nobody at
GovInfo either. "Matched" means exactly one listed person fits the label; it wasn't checked by hand.
