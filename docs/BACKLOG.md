# Research backlog

Ideas that are researched but not started. Nothing here is built, scheduled or pre-registered.
Written 2026-12-24.

**How to read claims:** a link means the page was opened, and "(abstract)" or "(summary)" means only
that part was read. "Assumed" means nobody has checked. Thresholds and review times are proposals.

| Item | Status | Can start when |
| --- | --- | --- |
| [1. Lobbying filings as a link source](#1-lobbying-filings-as-a-link-source) | Next small test | The hand review of hearing policy actions is done |
| [2. Earnings calls: effects on other companies](#2-earnings-calls-effects-on-other-companies) | Backlogged, larger separate project | Someone decides to take it up |
| [3. Smaller ideas](#3-smaller-ideas) | Parked or rejected | See each one |

## 1. Lobbying filings as a link source

**Question:** can public lobbying filings confirm or add companies affected by a policy action, using
only what was public before the hearing?

**Why:** the exposure task (`llm/exposure.py`) relies on model recall to name affected companies.
The chemical lookup on the `chemical-lookup` branch checks some of them, but covers only chemicals
and minerals and uses today's owners. Lobbying filings cover any topic and carry a posting date.
10-K text answers a different question: what a company makes or depends on.

**Source:** the [LDA.gov API](https://lda.gov/api/). It is free and works without a key at 15 requests
a minute ([terms](https://lda.gov/api/tos/)). Filings give the client, the issue text and the posting
date. The terms require a notice that the Senate Office of Public Records can't vouch for the data
or for analyses made from it.

**Seen so far:** four searches of 2023 filings, first page of results only.

| Search | Filings | Useful | Noise |
| --- | --- | --- | --- |
| "PFAS" | 1,291 | Enviri | Mostly utilities, dairies and trade groups |
| "lithium" | 223 | Piedmont Lithium, Enovix | Universities, airlines, a firefighters' union |
| "glyphosate" | 10 | Bayer (no U.S. exchange listing) | A lawyers' association |
| "export controls" semiconductor | 23 | ASML, Arm | A drug company |

**Limits:** a filing shows that a company cares about an issue. It doesn't show whether the policy
helps or hurts, or whether the company makes or uses the product. Large firms lobby on almost
everything, so a match alone may mean little.

### Test

No stock prices are used at any point.

1. **Pick actions first.** Draw 30 at random, with a recorded seed, from the hand-reviewed hearing
   actions that name a product. Do this before searching any filings.
2. **Search.** Count a filing only if its issue text names the product and it was posted before the
   hearing was held. Use the posting date, not the quarter the filing covers.
3. **Match** clients to U.S.-listed tickers. Count the trade groups, private and foreign clients dropped.
4. **Judge suggestions.** Draw 50 filing-suggested companies at random, at most 5 per action. A
   suggestion is right if evidence other than the filing shows the company makes, sells or relies on
   the product. Score the link only, never the direction.
5. **Run a control.** Search the companies the model named against the product from a different,
   randomly chosen action. Compare that match rate with the rate for the real product.
6. **Check for false comfort.** Report how often filings match the model's correct companies and how
   often they match its wrong ones.

| Result | Decision |
| --- | --- |
| At least 40 of 50 right, **and** at least 10 correct companies the model missed, **and** the real match rate is at least twice the control rate | Keep: plan an integration |
| Fewer than 50 suggestions available | Report the interval and call accuracy inconclusive |
| Anything else | Drop it |

- **What 40 of 50 shows:** true accuracy is roughly 67–89% (95% interval), so it rules out a poor
  source but doesn't prove 80%. The real range is wider, because suggestions from one action are related.
- **Review time:** about 2 hours (assumed: 50 suggestions at 2 minutes each, plus setup).
- **Before any code:** add the source to `docs/COMPLIANCE.md` and send requests through `http.get`.

## 2. Earnings calls: effects on other companies

**Question:** when a chipmaker or equipment maker changes its spending or demand outlook on a call,
can we name the affected U.S.-listed suppliers and the direction, using only links in filings dated
before the call?

**Verdict:** worth a cheap text-only pilot. There is no basis for a trading claim yet.

### What is known

- **Calls move related companies.** Industry peers move together more during calls than during the
  earnings release ([Brochet, Kolev and Lerman](https://www.iese.edu/media/upload/BKLDraftRASTConference.pdf)).
- **Speed is the main risk.** For the announcing company's own stock, after-hours profits vanished
  after spreads in 2016–2020 and turned negative with a 5–10 second delay
  ([study](https://arxiv.org/pdf/2601.08962)).
- **The classic supplier strategy faded.** It earned
  [1.55% a month](https://tevgeniou.github.io/EquityRiskFactors/bibliography/SuppyChainReturns.pdf),
  then [lost significance in 2005–2018](https://arxiv.org/pdf/2301.11394).
- **Politics on calls reaches competitors.** Peers react more when a politically active firm reports,
  especially if its call covers industry-wide policy
  ([abstract](https://ideas.repec.org/p/zbw/cbscwp/334.html)). This is a reaction around the
  announcement, not a profit available afterwards.
- **Firms act on the political risks they discuss.** Discussing a political topic is followed by more
  lobbying on that topic the next quarter
  ([Hassan et al.](https://www.bu.edu/econ/files/2019/05/Firm-levelPoliticalRisk.pdf)).
- **Tone on calls isn't neutral.** Firms adjust how they discuss tariffs to suit politicians
  ([working paper](https://aaahq.org/portals/0/documents/meetings/2026/ATA/2.01%20JATA%20Conf%20II%20%2C%20Disclosing%20to%20Politicians.pdf)).
- **Gap:** no study was found that directly compares hearing transcripts with earnings calls.

### Pilot

- **Calls:** Micron, TSMC, Intel, Lam and Applied Materials, all four 2024 quarters. Text only, $0,
  no prices.
- **Compare:** a keyword rule plus a filing link table, against small steps that check the table first.
- **Headline measure:** effect precision, meaning company, role, action and direction are all right.
- **Tag every link:** T (in a filing dated before the call), MC (model proposed it and such a filing
  was then found) or MU (model recall only). MU never counts as a success and is never traded.
- **Review:** 80 stepwise effects, 30 keyword-rule disagreements and 40 unflagged passages, about
  4 h 10 min (assumed). If time runs short, cut unflagged passages first and never the 80.

| Correct out of 80 | Decision |
| --- | --- |
| 65 or more | Continue |
| 57–64 | Pause: one prompt fix, then one retest on 80 new effects |
| 56 or fewer, or 25 or fewer of the first 40 | Stop |
| Fewer than 20 effects found in 20 calls | Stop |

### After the pilot

| Phase | Stop if |
| --- | --- |
| Audio, on [Earnings-21](https://github.com/revdotcom/speech-datasets) | Company names are under 90% correct with a name list, or processing would take over 5 minutes |
| Answer set: at least 150 locked effects and a second labeller | Precision doesn't rule out 75%, or labellers agree under 80% |
| Market check on 2024 calls | The average move is under 2× round-trip cost, or a baseline wins. A pass proves little |
| One pre-registered test, 2025 onward, run once | Any pass condition is missed, or there are under 120 independent events |

- Detecting a 0.5% move at 3% volatility takes about 283 independent events (own calculation, 80% power).
- Returns are never a label or training reward, and direction is never flipped after a result.
- The deciding runs need a model with a documented cutoff, such as
  [Llama 3.1, December 2023](https://raw.githubusercontent.com/meta-llama/llama-models/main/models/llama3_1/MODEL_CARD.md).
  No official Qwen2.5 cutoff was found.

### Transcript terms for personal use

A reading of the terms, not legal advice. Check them again before starting.

| Source | Fit |
| --- | --- |
| [Alpha Vantage](https://www.alphavantage.co/terms_of_service/) | Looks fine for personal research. Coverage of the five companies is unconfirmed, and it needs a free key |
| [EarningsCall](https://earningscall.biz/terms) | The individual plan bars copying and derivative works. Get written permission first |
| [Motley Fool](https://www.fool.com/legal/terms-and-conditions/fool-rules/), [Seeking Alpha](https://seekingalpha.com/page/terms-of-use) | Don't use: automated collection is banned |

### Open decisions

- Whether to get an Alpha Vantage key, pay for audio, and who the second labeller is.
- Whether it stays research-only if the final test passes.
- How to record it against the shelving rule in `docs/BACKTEST_PLAN.md`. The contrarian test (H2)
  failed on 2026-12-05, so this needs its own hypothesis, data and single final test, and nothing from
  the hearings holdout counts as evidence.

## 3. Smaller ideas

| Idea | Status | Reason |
| --- | --- | --- |
| Bill votes as a signal | Later | Votes by senators with a home-state interest predicted about 60 trading days of industry drift in 1989–2008 ([summary](https://rpc.cfainstitute.org/research/cfa-digest/2014/01/legislating-stock-prices-digest-summary)). The data is old and the effect may have shrunk (assumed). It needs its own pre-registered test and can't rescue the hearing signal |
| [CoCoHD](https://arxiv.org/pdf/2410.03099), 32,697 hearing records | Coverage check only | This project already collects hearings. Its market result is weak: one energy fund and heavily filtered hearings |
| [Firm-level political risk scores](https://sites.google.com/view/firmrisk/download) | Rejected | The free data stops in March 2021, and its eight topics are too broad to link a company to a product |
