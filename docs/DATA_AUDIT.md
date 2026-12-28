# Data audit (Phase 1, 2026-12-24)

Read-only audit of a copy of `data/congress.db`, taken with SQLite's backup command on 2026-12-24.
No returns were computed, no backtest was rerun, and nothing was fixed. Hearings held up to
2023-12-31 are "dev"; the rest are "later".

**Bottom line:** the rows that exist are faithful to their sources. The main problem is what is
missing, and the pattern isn't random: failed and renamed companies, members who file on paper,
the Senate, and hearings not yet published.

The rebuilt event counts match the published ones exactly (baseline 1,582; Llama dev 743; Qwen dev
565; Llama later 683), so the shares below describe the events the project reported on.

## Problems, ranked by how much they could change a result

| # | Problem | Evidence | Status |
| --- | --- | --- | --- |
| 1 | **Companies missing from the listing table** | See "Missing companies" | Filter fix pending in `matching-fixes`; history needs a new source |
| 2 | **Missing member trades** | 387 of 2,585 filings (15%) are scans with no trades read. 25 of 251 filers have only scans, including Khanna (60), Rogers of KY (60) and McCaul (56). No Senate | Open |
| 3 | **Appended documents stored as speech** | 606 statements exceed 20,000 characters (longest 564,609). They are the only support for 139 of 1,582 dev baseline events (9%) and 328 of 1,646 later ones (20%) | Open |
| 4 | **Publication delay hides recent hearings** | 227 of 300 hearings from 2022 took over a year to publish. The 70 from 2026 are only the quickly published ones, so they aren't a fair sample | Inherent; must be modelled |
| 5 | **Mentions that aren't about the company** | NYT is the most-mentioned "company" (105 dev events, 6.6%); 8 of 8 sampled were newspaper citations. "Ford" includes Gerald Ford and the Ford Foundation | Open |
| 6 | **Trades entered years late** | If a stock wasn't listed yet, the backtest buys it on its first day of prices. 25 of 1,582 baseline events (`published`) enter over 7 days late. X-energy: 8 events from 2022-23 hearings, first price 2026-04-24. Model events: 0 of 743, 1 of 565, 1 of 683 | Fixed on `matching-fixes` (`f41a8eb`), not merged yet. No holdout rerun |
| 7 | **No people data for any dev hearing** | All 625 hearings from 2022-23 have no participants, so no party, role or member ID. Phases 4 and 5 need this | Fixed in the audit copy only, 624 of 625. See [DATA_CHECKS.md](DATA_CHECKS.md) |
| 8 | **Wrong speaker** | De La Cruz: 185 dev turns in 33 hearings (425 in 79 overall), none stored under that name. Titles such as "Lieutenant General" and "Commissioner" are missed too: about 1,100 dev turns | Open; don't re-parse |
| 9 | **Impossible trade dates** | 123 rows in 64 filings. 16 traded after filing, 80 notified before trading, 43 notified after filing (some overlap) | Flag, don't guess |
| 10 | **Tickers now owned by another company** | SI (Silvergate), PARA (Paramount), BBT (BB&T), GOLD (Barrick), EXE (Crexendo), RPT | Few rows, but silent |
| 11 | **Lost tickers** | 236 stock trades filed in 2022 have garbled letters, such as `AAPl` and `TSlA` | Recoverable |
| 12 | **Suspicious price** | EMBJ falls 76% on 2026-11-17 after a missing day. Yahoo still returns the same numbers. Probably an unadjusted split or ratio change; unconfirmed | Check with a second source |

### Missing companies

- **Failed, merged or renamed companies.** Hearings whose text names a company that can't produce an
  event (dev / later): Twitter 64 / 49, Silicon Valley Bank 42 / 48, Signature Bank 32 / 22,
  First Republic 23 / 16, Silvergate 14 / 6, Credit Suisse 10 / 6.
  - Counting rule: hearings whose full transcript (`raw_text`, including appended documents) contains
    the name at least once, with exact capitals and on one line. "SVB" also counts as Silicon Valley
    Bank.
  - Other rules move the dev counts slightly: 66 for Twitter ignoring case, 40 for Silicon Valley Bank
    without "SVB". Counting only parsed statements gives 52 and 43.
- **Filter bug.** "unit" matched "United" and "Community". Against today's source file, 107 ordinary
  listings were dropped this way, including UnitedHealth, UPS and United Airlines. UnitedHealth
  is still matched in hearings through an alias.
- **Left out on purpose.** 295 American depositary listings (Alibaba, Shell, GSK) and 26 partnerships.
- **Effect on trades.** 3,085 of 22,220 stock trades (14%) have a ticker that isn't in the table. This
  mixes all three causes, so it overstates delisting.
- **Effect on the exposure task.** `NameResolver` reads the same table, so the same companies are missing
  there too.

## Table by table

"Clean" means no missing required values, duplicate keys or orphans.

| Table | One row is | Rows | Range | Findings |
| --- | --- | --- | --- | --- |
| `hearings` | A GovInfo transcript | 1,146 | Held 2022-01-05 to 2026-07-30 | Clean. None published before it was held. 5 rows have inconsistent committee text or ID |
| `skipped_packages` | A transcript not kept | 3,122 | – | 3,084 by committee, 38 without text. Judiciary, Environment and Public Works, and health committees are out of scope |
| `statements` | One speaker turn | 283,856 | – | Keys clean, no gaps in numbering. Problems 3 and 8 |
| `participants` | A person listed for a hearing | 19,988 | Later hearings only | Problem 7. 239 members have no ID or party. Witnesses never have a party |
| `model_outputs` | One model answer | 7,316 | Run 2026-12-04 to 12-05 | Clean, all valid JSON. 774 (11%) cover statements over 6,000 characters, where the model saw only the start. Nothing records which text was sent |
| `tickers` | A current listing | 5,501 | Undated snapshot | Problems 1 and 10. No dates or history |
| `prices` | A daily adjusted close | 394,617 | 2021-12-29 to 2026-12-04 | 359 symbols. No weekend or non-positive prices. AIRI and EMBJ each miss one day |
| `price_coverage` | The date range requested | 359 | – | 20 symbols start well after the requested date, so it isn't a listing date |
| `filings` | A House trade report | 2,585 | Filed 2022-01-01 to 2026-12-22 | Clean. Some members appear under several name spellings or districts, so join on neither alone |
| `ptr_documents` | A processed report | 2,585 | – | Matches `filings` one to one. 387 have no text |
| `ptr_transactions` | A disclosed trade | 25,627 | Mostly 2019 to 2026 | Problems 9 to 11. 650 rows repeat another row in the same filing; these may be real separate lots. 45 more repeat across filings |

**One filing dominates.** McBath's filing of 2026-12-22 holds 3,013 trades (12% of the table) dated from
2019 on. Any count by month or member needs to handle it.

**Disclosure is often late.** 6,299 of 25,627 trades (25%) were filed more than 45 days after the trade;
2,956 of those are in the McBath filing.

## Coverage by year

No hearings at all are stored for 2023-08, 2024-10, or after 2026-07.

| Year | Hearings held | Published within 90 days | Published after more than a year | Trades by trade date |
| --- | --- | --- | --- | --- |
| 2022 | 300 | 29 | 227 | 3,505 |
| 2023 | 325 | 3 | 197 | 4,734 |
| 2024 | 209 | 2 | 144 | 3,151 |
| 2025 | 242 | 33 | 41 | 8,627 |
| 2026 | 70 | 11 | 0 | 4,537 |

Monthly counts:

| Month | Hearings | Statements | Filings | Trades |
| --- | --- | --- | --- | --- |
| 2022-01 | 12 | 2,654 | 58 | 301 |
| 2022-02 | 37 | 11,118 | 53 | 358 |
| 2022-03 | 58 | 15,675 | 54 | 527 |
| 2022-04 | 40 | 9,974 | 49 | 213 |
| 2022-05 | 47 | 9,240 | 46 | 202 |
| 2022-06 | 27 | 4,733 | 73 | 281 |
| 2022-07 | 25 | 4,161 | 43 | 376 |
| 2022-08 | 4 | 635 | 57 | 307 |
| 2022-09 | 26 | 4,711 | 46 | 232 |
| 2022-10 | 1 | 193 | 44 | 218 |
| 2022-11 | 7 | 1,149 | 42 | 284 |
| 2022-12 | 16 | 2,896 | 48 | 206 |
| 2023-01 | 1 | 434 | 47 | 433 |
| 2023-02 | 39 | 10,604 | 35 | 536 |
| 2023-03 | 64 | 18,421 | 48 | 522 |
| 2023-04 | 44 | 12,356 | 39 | 420 |
| 2023-05 | 41 | 10,075 | 50 | 319 |
| 2023-06 | 39 | 10,598 | 47 | 254 |
| 2023-07 | 23 | 5,622 | 37 | 712 |
| 2023-08 | 0 | 0 | 38 | 218 |
| 2023-09 | 26 | 6,579 | 32 | 550 |
| 2023-10 | 15 | 2,690 | 30 | 252 |
| 2023-11 | 18 | 4,276 | 33 | 250 |
| 2023-12 | 15 | 2,802 | 32 | 268 |
| 2024-01 | 15 | 3,052 | 38 | 296 |
| 2024-02 | 19 | 9,241 | 33 | 193 |
| 2024-03 | 37 | 7,971 | 36 | 119 |
| 2024-04 | 31 | 7,008 | 27 | 236 |
| 2024-05 | 33 | 6,747 | 48 | 180 |
| 2024-06 | 24 | 5,215 | 41 | 248 |
| 2024-07 | 22 | 4,374 | 33 | 350 |
| 2024-08 | 1 | 144 | 45 | 211 |
| 2024-09 | 22 | 4,336 | 43 | 391 |
| 2024-10 | 0 | 0 | 28 | 405 |
| 2024-11 | 2 | 202 | 41 | 266 |
| 2024-12 | 3 | 512 | 32 | 256 |
| 2025-01 | 14 | 5,004 | 35 | 655 |
| 2025-02 | 30 | 8,969 | 44 | 626 |
| 2025-03 | 28 | 8,375 | 46 | 909 |
| 2025-04 | 33 | 10,220 | 55 | 1,169 |
| 2025-05 | 27 | 6,079 | 43 | 757 |
| 2025-06 | 32 | 10,788 | 38 | 837 |
| 2025-07 | 23 | 5,004 | 45 | 610 |
| 2025-08 | 1 | 181 | 53 | 598 |
| 2025-09 | 18 | 4,711 | 33 | 557 |
| 2025-10 | 7 | 1,240 | 47 | 918 |
| 2025-11 | 10 | 2,390 | 40 | 454 |
| 2025-12 | 19 | 5,345 | 39 | 537 |
| 2026-01 | 12 | 3,715 | 53 | 362 |
| 2026-02 | 15 | 3,839 | 39 | 439 |
| 2026-03 | 20 | 3,792 | 46 | 492 |
| 2026-04 | 5 | 625 | 41 | 406 |
| 2026-05 | 4 | 817 | 52 | 536 |
| 2026-06 | 10 | 1,813 | 43 | 386 |
| 2026-07 | 4 | 551 | 56 | 398 |
| 2026-08 | 0 | 0 | 44 | 401 |
| 2026-09 | 0 | 0 | 36 | 354 |
| 2026-10 | 0 | 0 | 45 | 308 |
| 2026-11 | 0 | 0 | 41 | 382 |
| 2026-12 | 0 | 0 | 45 | 73 |

## Tracing records to their source

20 random records (seed 20261224): 6 statements, 3 hearings, 1 participant, 6 trades, 2 prices and
2 listings. **All 20 match their source.**

- All 10 transcripts are identical to what GovInfo serves today.
- The 6 trade PDFs were read with a different tool (Ghostscript). All 3,950 rows match the database
  on owner, side, both dates and the low end of the amount. The high end was readable in 3,948.
- UNH's price differs from Yahoo's current one by a constant 0.6% on every day compared, which fits a
  later dividend adjustment. Returns are unaffected.
- With no errors in 20, the true error rate could still be about 14%. This rules out widespread
  corruption, not rare errors.

## Checked and found fine

- **Model answers sit on the right statements.** 97-99% of company names in the answers appear in
  their own statement, against 7-8% in the next one.
- **The 2028 trade date is the filer's typo.** The PDF really says 02/23/2028. The other impossible dates
  haven't been checked against their PDFs.

## Assumed, not verified

- `published_on` is when the public could first read the transcript. It equals GovInfo's record
  creation date in all 10 records checked, but a committee may have posted a version earlier.
- The filing date is when a trade became public. The Clerk may post it later.
- Yahoo prices are right. The trace used Yahoo again, so it only shows they were copied correctly.
- Every wanted transcript on GovInfo was fetched. The site lists weren't downloaded again.
