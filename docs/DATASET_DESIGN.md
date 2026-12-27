# Merged dataset design (Phase 3)

**Approved by the user 2026-12-27 and built** in `src/congress_trades/merged/`, tested on synthetic data
only. It has not been run on a real database. Still missing until
`runs/data-audit/blocked_counts.py` and the build are run:

- Row counts for prices joined by company and date, and for chemical links.
- Every join count of the build itself. Those below are from the earlier trial joins.

```bash
python -m congress_trades.merged.build --db data/audit.db --out data/merged.db
```

How the build differs from, or fills in, the text below:

- Join tests are in `merged/checks.py`, not `quality/checks.py`: they run on the built file, not the source.
- `listing_evidence` covers the stored list, today's symbol files and filings. There is no `sec` source.
- Filers are matched against the `congress-legislators` list, so most no longer depend on hearing lists.
- Trades that aren't stock are counted as `not_stock`. SPY has its own company ID, `BENCHMARK`.
- Witnesses and members without a bioguide ID are one person per hearing, not merged by name.
- A row whose parent is missing (a trade with no filing, an answer with no statement) is not written and
  is counted as `no_filing`, `no_hearing` or `no_statement`.
- An answer about a suspected document has no `happened_on`, like its turn.
- **`exposure_link` will be empty in a real build.** The exposure answers are in
  `runs/exposure-review/review.db`, not in `audit.db`, and nothing imports them yet.
- `listing_decisions.csv` starts empty, so renames such as Square and Block show up as conflicts to review.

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

## Columns

SQLite types. Dates are `TEXT` as `YYYY-MM-DD`. `NULL` means unknown and is never filled by guessing.
Every table of facts has `happened_on` and `public_on`; `company`, `person`, `filer` and `join_log`
hold identities and bookkeeping, not facts.

```sql
CREATE TABLE company (
  company_id TEXT PRIMARY KEY,          -- assigned once, see below
  name       TEXT NOT NULL,             -- display only, never joined on
  sec_cik    TEXT
);
CREATE TABLE listing_evidence (         -- what one source said, never edited
  evidence_id INTEGER PRIMARY KEY,
  source      TEXT NOT NULL CHECK (source IN ('sec','symbol_file','stored_list','house_filing')),
  symbol      TEXT NOT NULL,
  name_as_printed TEXT NOT NULL,
  exchange    TEXT,
  seen_on     TEXT,                     -- NULL for the undated stored list
  public_on   TEXT,
  ref         TEXT NOT NULL             -- file name, doc_id#seq or SEC accession number
);
CREATE TABLE listing (                  -- derived from the evidence
  listing_id INTEGER PRIMARY KEY,
  company_id TEXT REFERENCES company,   -- NULL while in conflict
  symbol     TEXT NOT NULL,
  name       TEXT NOT NULL,
  exchange   TEXT,
  first_seen TEXT, last_seen TEXT,      -- observations, not listing dates
  start_date TEXT, end_date TEXT,       -- only from a source that states them
  certainty  TEXT NOT NULL CHECK (certainty IN ('stated','seen','single','conflict')),
  source     TEXT NOT NULL              -- best-ranked source behind the row
);
CREATE TABLE person (
  person_id   TEXT PRIMARY KEY,         -- bioguide ID for members, assigned for witnesses
  bioguide_id TEXT,
  name        TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('member','witness'))
);
CREATE TABLE attendance (               -- party and title change, so they belong to a hearing
  package_id  TEXT NOT NULL,
  person_id   TEXT NOT NULL REFERENCES person,
  role        TEXT NOT NULL,
  party TEXT, state TEXT, chamber TEXT, description TEXT,
  happened_on TEXT NOT NULL, public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, role, person_id)
);
CREATE TABLE filer (
  filer_id INTEGER PRIMARY KEY,
  first TEXT NOT NULL, last TEXT NOT NULL, state_district TEXT NOT NULL,
  person_id TEXT REFERENCES person,
  match_rule TEXT NOT NULL,             -- 'surname_state', 'manual', 'none', 'several'
  UNIQUE (first, last, state_district)
);
CREATE TABLE hearing (
  package_id TEXT PRIMARY KEY,
  title TEXT NOT NULL, committee TEXT NOT NULL, committee_id TEXT, chamber TEXT NOT NULL,
  congress INTEGER NOT NULL,
  happened_on TEXT NOT NULL,            -- held_on
  public_on   TEXT NOT NULL,            -- published_on
  live_public_on TEXT                   -- only where the broadcast was processed
);
CREATE TABLE turn (
  package_id TEXT NOT NULL REFERENCES hearing,
  seq INTEGER NOT NULL,
  speaker_label TEXT NOT NULL,
  person_id TEXT REFERENCES person,
  person_match TEXT NOT NULL,           -- 'one', 'none', 'several', 'chair_unknown'
  kind TEXT NOT NULL CHECK (kind IN ('speech','document_suspected')),
  n_chars INTEGER NOT NULL,
  happened_on TEXT,                     -- NULL for a suspected document
  public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, seq)
);
CREATE TABLE mention (
  package_id TEXT NOT NULL, seq INTEGER NOT NULL,
  company_id TEXT NOT NULL REFERENCES company,
  listing_id INTEGER NOT NULL REFERENCES listing,
  matched_text TEXT NOT NULL,
  matcher_version TEXT NOT NULL,        -- git commit of the matcher
  review TEXT NOT NULL DEFAULT 'unchecked' CHECK (review IN ('unchecked','confirmed','false')),
  happened_on TEXT, public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, seq, company_id)
);
CREATE TABLE trade (
  doc_id TEXT NOT NULL, seq INTEGER NOT NULL,
  filer_id INTEGER NOT NULL REFERENCES filer,
  company_id TEXT REFERENCES company,
  company_match TEXT NOT NULL,          -- 'seen_range', 'only_candidate', 'no_ticker', 'unlisted', 'conflict'
  symbol_as_read TEXT, asset TEXT NOT NULL, asset_type TEXT NOT NULL,
  tx_type TEXT NOT NULL, owner TEXT NOT NULL,
  amount_low INTEGER NOT NULL, amount_high INTEGER,
  happened_on TEXT,                     -- NULL when the dates are impossible
  tx_date_as_filed TEXT NOT NULL, notified_on TEXT NOT NULL,
  public_on TEXT NOT NULL,              -- filing date
  date_flag TEXT,
  duplicate_of TEXT,                    -- doc_id#seq of the row kept: the earliest public one
  PRIMARY KEY (doc_id, seq)
);
CREATE TABLE price (
  company_id TEXT NOT NULL REFERENCES company,
  symbol TEXT NOT NULL,                 -- share classes are priced separately
  adj_close REAL NOT NULL CHECK (adj_close > 0),
  happened_on TEXT NOT NULL,            -- trading day
  public_on TEXT NOT NULL,              -- the same day, after the close
  source TEXT NOT NULL, retrieved_on TEXT,
  PRIMARY KEY (symbol, happened_on)
);
CREATE TABLE model_answer (
  id INTEGER PRIMARY KEY,               -- model_outputs.id
  package_id TEXT NOT NULL, seq INTEGER NOT NULL,
  task TEXT NOT NULL, model TEXT NOT NULL, output TEXT NOT NULL,
  created_at TEXT NOT NULL,
  truncated INTEGER NOT NULL,
  knowledge_cutoff TEXT,               -- NULL when no official cutoff is known
  happened_on TEXT, public_on TEXT NOT NULL
);
CREATE TABLE exposure_link (            -- from 'exposure' answers: model recall, not the text
  model_answer_id INTEGER NOT NULL REFERENCES model_answer,
  company_id TEXT NOT NULL REFERENCES company,
  name_as_given TEXT NOT NULL,
  link TEXT NOT NULL CHECK (link IN ('producer','user')),
  direction TEXT NOT NULL CHECK (direction IN ('positive','negative')),
  mechanism TEXT NOT NULL,              -- the model's reason, unverified
  named_in_statement INTEGER NOT NULL,  -- the text names the company too
  PRIMARY KEY (model_answer_id, company_id)
);
CREATE TABLE company_link (
  link_id INTEGER PRIMARY KEY,
  company_id TEXT REFERENCES company,
  other_company_id TEXT REFERENCES company,
  substance TEXT, cas TEXT,
  source TEXT NOT NULL,                 -- 'tri', 'cdr', 'usgs', 'ppis'
  role TEXT, status TEXT, relation TEXT,
  reported_name TEXT NOT NULL, facility_id TEXT, share REAL,
  match_tier TEXT NOT NULL,
  current_owner_only INTEGER NOT NULL,
  happened_on TEXT,                     -- end of the reporting year, or approval date
  public_on TEXT                        -- NULL until the release day is recorded
);
CREATE TABLE join_log (
  build_id TEXT NOT NULL, join_name TEXT NOT NULL, reason TEXT NOT NULL,  -- 'matched' or why not
  rows INTEGER NOT NULL, rows_in INTEGER NOT NULL, rows_out INTEGER NOT NULL,
  PRIMARY KEY (build_id, join_name, reason)
);
```

`company_id` must survive a rebuild. Assigned IDs live in a committed file, `data_keys/company_ids.csv`
(ID, first evidence that created it). A build only appends to it.

## As-of query

`:day` is the decision date. A row is usable if `public_on <= :day`; `NULL` fails that test, so
undated rows drop out without a special case. A trade is entered at the first close **after** `:day`,
and only if that close is within 7 days (`MAX_ENTRY_WAIT`).

```sql
-- What was known about :company at the end of :day.
SELECT 'mention' AS fact, happened_on, public_on, package_id || '#' || seq AS ref
  FROM mention WHERE company_id = :company AND public_on <= :day AND review <> 'false'
UNION ALL
SELECT 'model_answer', a.happened_on, a.public_on, CAST(a.id AS TEXT)
  FROM model_answer a JOIN mention m USING (package_id, seq)
 WHERE m.company_id = :company AND m.review <> 'false'
   AND a.task <> 'exposure' AND a.public_on <= :day AND m.public_on <= :day
UNION ALL
SELECT CASE e.named_in_statement WHEN 0 THEN 'exposure' ELSE 'exposure_named' END,
       a.happened_on, a.public_on, CAST(a.id AS TEXT)
  FROM exposure_link e JOIN model_answer a ON a.id = e.model_answer_id
 WHERE e.company_id = :company AND a.public_on <= :day
UNION ALL
SELECT 'trade', happened_on, public_on, doc_id || '#' || seq
  FROM trade WHERE company_id = :company AND public_on <= :day AND duplicate_of IS NULL
UNION ALL
SELECT 'link', happened_on, public_on, CAST(link_id AS TEXT)
  FROM company_link WHERE company_id = :company AND public_on <= :day AND current_owner_only = 0
ORDER BY public_on, fact, ref;

-- Entry price for a decision made on :day. No row means no event.
SELECT happened_on, adj_close FROM price
 WHERE symbol = :symbol AND happened_on > :day AND happened_on <= date(:day, '+7 days')
 ORDER BY happened_on LIMIT 1;
```

A model answer has no `company_id`. Except for `exposure`, it reaches a company only through a `mention` of the same statement,
the same grounding rule scoring uses: a company the model names but the matcher didn't find never counts.
One statement can mention several companies, so a reader must take that company's entry from `output`.
A test that needs a model whose knowledge ends before the hearing also requires
`knowledge_cutoff < happened_on`. `NULL` fails that, so answers with an unknown cutoff (Qwen2.5, see
[BACKLOG.md](BACKLOG.md)) are never used in such a test.

### Exposure answers

The `exposure` task names companies nobody mentioned, so most have no `mention`. Each entry in an
answer's `exposures` list becomes an `exposure_link` row.

- **Name to company.** The name is resolved against `listing` names with `NameResolver`'s cleaning,
  leaving out listings that ended before the hearing (rule 8). A name that fits no company, or more
  than one, gets no row.
- **Accounting.** This join counts names, not answers. `join_log` reasons: `matched`, `unresolved`,
  `several_companies`, `same_company_twice` (one row kept), `opposite_directions` (no row) and
  `unlisted_at_run`. `rejected` entries are the model saying there is no link, so they aren't counted.
- **Never mixed with text evidence.** The as-of query labels these `exposure`, or `exposure_named`
  when the statement also names the company. `exposure_v0` scores only the first kind. Neither creates
  a `mention`, and nothing proves the link.
- **Hindsight.** The run only checked names on the listing table of that day. `unlisted` names were never
  asked about their link, so companies since delisted are missing even if a later build can resolve
  the name. The cutoff filter above applies to these rows too.

Of duplicate trades, the row kept is the one with the earliest `public_on`, ties broken by `doc_id` then
`seq`. Keeping a later filing would hide a trade that was already public.

The live view replaces the hearing's `public_on` with `live_public_on` and leaves out suspected
documents. It is a separate query, never a fallback.

Two kinds of hindsight remain, and both must be reported with any result:

- **Which names are searched.** A name known only from filings is searched because a member traded it,
  perhaps after the hearing. Report results with and without those names.
- **What the model knows.** `knowledge_cutoff` marks it where known; the query above doesn't filter on it.

## When two sources disagree about a listing

Sources, best first: `sec` (states dates; not approved yet), `symbol_file` (the exchanges' own list on a
known day), `stored_list` (the same, day unknown), `house_filing` (typed by a filer).

1. Evidence is never edited or deleted. `listing` is rebuilt from it.
2. Two names are the same company only if their normalized names are equal (the security description
   such as "Common Stock" removed first, then `chemicals.match.normalize`)
   or a reviewed row in `data_keys/listing_decisions.csv` says so. The looser word-overlap test in the
   checks only flags candidates: it would join First Republic to First Solar.
3. Same symbol, same company, different names: one company, with the name from the best source, then
   the latest.
4. Same symbol, different companies, periods that don't overlap: two listings (a reused symbol).
5. Same symbol, different companies, overlapping or undated periods: if one side is only
   `house_filing` and the other is better, the better one wins and the filing rows are counted as
   `conflict`. Otherwise `certainty = 'conflict'`, `company_id` stays empty, and a person decides.
6. A rename and a reuse look alike. Only a reviewed decision or an SEC ID may merge them.
7. A filing never sets `start_date` or `end_date`. An old symbol in a new filing (`FB` in 2025) does not
   extend the listing.
8. A name is not searched in hearings held after its stated `end_date`.

A trade joins to a listing by symbol: first the one whose seen range holds the filing date, then the
only company ever seen with that symbol (`only_candidate`), else it stays unmatched.

Prices join the same way, by their day. For both, there is no `only_candidate` when the symbol also
carries a conflicting name that shares no words with the settled one: the row may be an older company's.
This loses some history, counted as `conflict`, until a reviewed decision settles the name. Mentions,
exposure names and `company_link` rows are matched against current names, so this doesn't apply to them.

## Join tests

Every join below must pass all of these, on a small synthetic database in `tests/` and again on each
build. They are added to `quality/checks.py` in the same registry, each with a corruption that trips it
(see [DATA_CHECKS.md](DATA_CHECKS.md)).

| Test | Passes when | On failure |
| --- | --- | --- |
| Accounting | `rows_in`, counted from the source, equals the sum of `rows` over all reasons | STOP |
| No fan-out | `rows_out`, counted in the built table, equals `rows_in` less the reasons that deliberately write nothing (`merged/checks.py`) | STOP |
| No orphans | Every non-empty ID exists in its parent table | STOP |
| Dates | `public_on >= happened_on`, and no child is public before its parent | STOP |
| No lookahead | Adding rows with `public_on > :day` leaves the as-of result unchanged | STOP |
| No silent fall | Matched share is not below the accepted build's | STOP |
| Stable IDs | A rebuild keeps every earlier `company_id` | STOP |

| Join | Its own test |
| --- | --- |
| Evidence to company | A reused symbol (SI) gives two companies; a rename (FB, META) gives one |
| Trade to company | A trade filed before a symbol changed hands goes to the old company |
| Trade to duplicate | A later refiling never hides the earlier row: the trade stays visible from its first filing day |
| Trade to filer to person | Two members with one surname and state stay `several`, not the first found |
| Turn to person | Two members named Carter at one hearing stay `several` |
| Mention to turn and company | "Nice to see you" gives no mention; a suspected document has no `happened_on` |
| Price to company | The entry query returns nothing when the first price is 8 days later |
| Model answer to turn | Answers moved by one statement fail `output_alignment`; a `NULL` cutoff never passes the cutoff filter |
| Link to company | A `current_owner_only` link never appears in the as-of result |
| Exposure name to company | A company with no `mention` appears as `exposure` from the answer's public day and not before; an unresolved name is counted, not dropped |

## Hand check of the names from filings

Done 2026-12-26 from `runs/phase3/mentions.txt` and the 10 transcripts saved in `runs/data-audit/sources/`.
The output lists the 45 largest added names per period, with a count and one matched spelling, not the
text. So this covers 419 of the 430 added hearing-company pairs (filings and today's file together);
11 pairs from 2024-26 are not listed.

| Verdict | Pairs | Names |
| --- | --- | --- |
| False: ordinary word | 62 | Nice. Two saved transcripts match it on "Nice to see you" |
| Doubtful: also a word, place, person or phrase | 51 | Black Hills (22), Discovery (12), Anthem (4), OTC markets (3), Hess, Black Knight (2 each), Berry, Capital Power, First Community, First United, Tiffany, Vector |
| Company, seen in saved text | 97 | Signature Bank, First Republic Bank, United Airlines |
| Distinctive name, text not seen | 209 | The other 44, such as Twitter (91), UnitedHealth, Alibaba |

- **Black Hills stays unconfirmed.** The matcher does accept "Black Hills National Forest", but no saved
  transcript mentions either meaning.
- **"Distinctive" is a judgement from the name alone**, by Claude. It is not a check of the sentences.
- **Before building:** block Nice and Black Hills as single matches, and review the doubtful names'
  sentences in the database.
- **Ended listings show up.** Tiffany stopped trading in 2021, so it can't be a listed company in a 2022
  hearing (rule 8 needs a stated end date to catch this).
- **One company, several symbols.** Filings give foreign symbols such as `BABAF` and `SNEJF`, while the
  stored list leaves out the U.S. depositary share. These must share a `company_id`, and their prices may
  be thin or missing.
- **Seen on the way:** the alias `intel` also matches military shorthand ("cyber and Intel skill sets").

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
4. **Names from filings.** Should tests about the past search for them at all? The default above is to
   report results both ways.
5. **Database access.** May I read `data/audit.db` for the two missing row counts and to retake the
   snapshot?
6. **Approval.** Is this design right to build?
