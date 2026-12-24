# Merged dataset design (Phase 3)

**PARTIAL DRAFT, 2026-12-24. Nothing here is built or approved.** Still missing:

- Column lists and types for each table, and the exact as-of query.
- The rule for choosing between two sources that disagree about a listing.
- A hand check of the names recovered from filings.
- Row counts for prices joined by company and date, and for chemical links.
- The tests each join must pass, and how they extend `docs/DATA_CHECKS.md`.

Numbers come from the audit copy. No returns were computed.

## Rules

1. **Two dates on every fact:** `happened_on` and `public_on`. A question asked as of day D sees only rows
   with `public_on <= D`, and trades from the next trading day.
2. **Join on a company ID, never on a ticker alone.** Tickers get reused and renamed.
3. **Unknown stays unknown.** A missing date is marked, not guessed. A row with no `public_on` is never used
   in a test about the past.
4. **No silent loss.** Every join records rows in, matched, unmatched by reason, and duplicated.
5. **Keep both** companies that left the market and companies that joined it.
6. Build into a new file from a read-only copy. Statement numbers never change.

## When each fact became public

| Fact | Happened | Public | Caution |
| --- | --- | --- | --- |
| Statement, transcript view | Hearing day | GovInfo publication day | Usually months later |
| Statement, live view | Hearing day | Hearing day | Only if someone processed the broadcast; keep it separate |
| Appended document | Unknown | GovInfo publication day | Never in the live view |
| Member's trade | Trade day | Filing day | The Clerk may post later. 123 rows have impossible dates: flag and leave out |
| Price | Trading day | After that day's close | Adjusted history is rescaled later. Use returns, not price levels |
| Listing or name | Effective day | Often unknown | See below |
| Model answer | Hearing day | Text's public day | The model may know later events. Store its knowledge cutoff |
| Chemical or mineral link | Reporting year | Source's release day | Uses today's owners. Mark `current_owner_only` and keep out of tests about the past |

## Tables

| Table | One row is |
| --- | --- |
| `company` | One company, with an ID that never changes |
| `listing` | One company, symbol and name over a period, with its evidence and how sure we are |
| `person` | One member or witness; members keep their bioguide ID |
| `filer` | One House filer name and district, linked to a `person` |
| `hearing` | One hearing with both dates |
| `turn` | One statement: speaker, and whether it is speech or an appended document |
| `mention` | One company in one statement, with the words that matched |
| `trade` | One disclosed trade, linked to `person` and `company`, with a date-quality flag |
| `price` | One company and day |
| `model_answer` | One saved answer, linked to its statement |
| `company_link` | One dated link between companies, or between a company and a substance |
| `join_log` | One join: rows in, matched, unmatched by reason, duplicated |

## Dated listings

Replacing the stored list with today's file adds 130 companies and drops 43. Keep both, and add a third source
already in the database: House filings print company name, symbol and date together.

- **What filings add:** 816 symbols in neither list, covering 2,731 trades. They include Silicon Valley Bank,
  Signature Bank, First Republic, Twitter, Activision and Credit Suisse.
- **Use the filing date, not the trade date.** Filers print a name from when they file. Trades from 2019 appear under
  "Meta Platforms" and "GE Aerospace", names those companies took later.
- **Symbols can be out of date too.** `FB` still appears for a trade in November 2025. A filing is evidence that a name and
  symbol belonged together around then. It doesn't prove when a listing began or ended.
- **So store what was seen:** first and last date seen, and the source. Exact start and end dates stay empty until a better
  source fills them.

Adding these names to the mention search gives more hearing-company pairs, but not all are right:

| | Hearings 2022-23 | Hearings 2024-26 |
| --- | --- | --- |
| Pairs found | 1,921 | 2,005 |
| From the stored list | 1,712 | 1,784 |
| Added by today's file | 11 | 26 |
| Added by filings | 198 | 195 |
| Only in very long statements | 184 | 402 |
| No price history stored | 243 | 418 |

Of the 198, 30 are "Nice" and 13 are "Black Hills", which are probably ordinary words and a place. Twitter (48),
Signature Bank (30) and First Republic (19) look real. The names need a hand check before use.

## Join losses measured so far

| Join | Rows in | Matched | Lost, and why |
| --- | --- | --- | --- |
| Stock trade to company, today's lists only | 22,220 | 19,199 | 2,733 not listed; 237 no ticker read; 51 where the name differs |
| The same, with names from filings | 22,220 | up to 21,932 | 237 no ticker read; 51 where the name differs |
| Filing to member ID | 2,585 | 1,718 | 867 match nobody |
| Trade to member ID | 25,627 | 12,016 | 13,611 match nobody, including McBath, Cisneros and Goldman |
| Turn to one person, 2022-23 | 151,596 | 135,186 | 16,410 |
| Turn to one person, 2024-26 | 132,260 | 113,976 | 18,284 |

Most unmatched filers probably don't sit on the committees we cover, because our member IDs come only from those
hearings. This is the largest loss, and a full list of members would likely fix it.

Known duplicates to settle: 45 trades that repeat across filings, 9 pairs of identical filings, and 650 repeated rows within
a filing, which may be real separate lots.

## Questions for the user

1. **Member list.** May I download the public `congress-legislators` list (free, no sign-up)? It should link most of the
   13,611 trades to a member ID. Terms and coverage still need checking.
2. **Delisting dates.** May I look into SEC filings for them? They are free, but the SEC asks automated clients for a
   contact address, so you would need to choose what to give.
3. **Prices for companies that left the market.** Yahoo often no longer serves them. Without another source, they can be
   counted but not tested. Is counting them enough for now?
