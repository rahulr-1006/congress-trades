# Backtest plan (pre-registered)

Written before running the calendar-time backtest, so the primary test can't be picked after
seeing results. Change the primary spec only by adding a dated note below explaining why,
never silently.

## Method

The methods come from the congressional-trading literature: Ziobrowski et al. 2004/2011,
Eggers & Hainmueller 2013, Belmont et al. 2022. Those papers measure abnormal returns with
**calendar-time portfolios** and factor-model alphas rather than pooled event-level t-tests.
Calendar-time portfolios handle two problems that pooled event t-tests ignore:

- Events on the same day share one market shock (cross-sectional correlation).
- Holding windows overlap.

The construction:

1. **Entry.** Each signal enters at the close of the first trading day strictly after its
   decision date, then is held for `hold` trading days.
2. **Daily portfolio return.** The equal-weighted mean return of all open positions, computed
   separately for the long leg and the short leg. Days with no open positions are dropped.
3. **Legs.**
   - `long − rf` and `short − rf` are regressed on the Carhart 4 factors: Mkt−RF, SMB, HML
     and MOM, from the Ken French Data Library.
   - The `long − short` portfolio is regressed on the same factors.
4. **Statistics.**
   - Alpha is the regression intercept, annualized ×252.
   - Standard errors are Newey-West with lag = `hold`.
5. **Costs.** `cost_bps` per side, default 10, charged on entry and exit. Results are
   reported both gross and net.
6. **Placebos.** 200 reps each, with empirical p = the share of placebo alphas ≥ the observed
   alpha.
   - *Random-date:* same tickers and directions, with dates moved to random trading days in
     the same year.
   - *Direction-shuffle:* same tickers and dates, with directions permuted.

The event-level CAR table from `--method event` stays as a secondary view. Its t-stat is
clustered by decision date.

## Primary hypothesis

| Setting | Value |
| --- | --- |
| Scorer | `llm_v0` (one event per hearing × ticker) |
| Timing | `published` (what a transcript-only system can trade) |
| Split | dev (hearings held on or before 2023-12-31) |
| Portfolio | long − short, 20-trading-day hold, net of 10 bps per side |
| Pass | Carhart alpha > 0 with NW t > 2 **and** direction-shuffle p < 0.05 |

The direction-shuffle test matters most. It asks whether the LLM's *stance* adds anything
beyond *which* companies get mentioned. If alpha is positive but the shuffle p is large, the
edge comes from ticker selection, and the mention baseline would capture it equally well.

## Secondary tests (Holm-corrected, reported but not used to claim success)

- Hold 1, 5 and 20 days × timing `held` and `published`.
- The long and short legs separately.
- The `mention_baseline` scorer under the same specs.

## Holdout

The holdout covers hearings held after 2023-12-31. It runs **once**, on the primary spec
only, after every dev-side decision is final. That result is the one to report.

## Prior

The literature finds congressional informational edge weak or absent after the STOCK Act
(Eggers & Hainmueller 2013; Belmont et al. 2022). Transcripts post 1.5–18 months after the
hearing, which makes `published` timing hard to win with. A null result is the expected
outcome and still gets reported.

## Known limitations

- **Survivorship.** The ticker universe is current listings, so delisted names drop out.
  The skip share is reported per run.
- **Short legs.** A short earns the negated stock return; there is no borrow cost.
- **Factor-data lag.** The factor library trails by 1–2 months, so the sample ends at the
  factor coverage date.

## Amendments

**2026-12-04: data cleaning and a minimum-positions rule.** Both were added after seeing
the first baseline run on dev. No LLM run had happened yet, and the holdout was not touched.

1. **Mention-index false positives.** The baseline's most-mentioned "companies" included:
   - The Joint Corp ("joint hearing")
   - Public Policy Holding ("public policy")
   - Waters ("Waters of the United States")
   - Cato Institute
   - Celsius (the crypto lender)
   - and others

   These are matching errors, not signal, and they added illiquid small caps to the
   portfolio. Fixed in `market/tickers.py`, which cut baseline events from 2,044 to 1,589.
2. **`--min-positions 10`.** Some 2022–23 hearings were published as late as 2025–26, which
   left long stretches where the long leg held 1–6 stocks. One stock (MGN) caused a −34%
   portfolio day, and the leg's max drawdown was 63% at a market beta near 1. Days with
   fewer than 10 open positions in a leg are now dropped.
   - Applies to the primary spec and to the grid.
   - Results with `--min-positions 1` are reported alongside, so the effect of the rule is
     visible.

## Results log

_Append dated entries here: spec, sample, alpha, t, placebo p._

### 2026-12-04: `mention_baseline`, dev split (secondary test, not the primary)

**Sample:**
- 625 hearings: 300 from 2022 and 325 from 2023, market committees only, from GovInfo.
- 1,582 events, one long per hearing × mentioned company.
- Benchmark SPY; factor data through 2026-09-30.
- 0% of events lost to missing prices. This does **not** mean there is no survivorship bias:
  delisted companies never enter the ticker universe, so they are missing before the
  price step.

**Calendar-time, `published`, 20-day hold, 10 bps/side:**

| Setting | Days | Avg pos | α/yr gross | α/yr net | NW t | Mkt β | Sharpe | Max DD | Random-date p |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ≥ 10 positions/day | 809 | 36.4 | +10.4% | +7.8% | 1.15 | 1.04 | 0.79 | 18% | 0.080 |
| ≥ 1 position/day | 1092 | 28.1 | +2.2% | −0.5% | −0.04 | 1.10 | 0.30 | 43% | 0.672 |

_Corrected 2026-12-24: the Sharpe ratios were published as 1.01 and 0.46, which ignored the
risk-free rate. Nothing else in the table changed._

**Secondary grid** (≥ 10 positions, net): 6 tests over held/published × 1/5/20 days.
- Net alphas range from −41%/yr to +9%/yr.
- Every Holm-adjusted p is ≥ 0.89.
- The 1-day cells have only 37–58 qualifying days, so they are too thin to read.

**Event table, `published`:**

| Horizon | Mean CAR | t clustered |
| --- | --- | --- |
| 1 day | +0.41% | 2.28 |
| 5 days | +0.03% | 0.18 |
| 20 days | +0.66% | 1.45 |

The 1-day number is the only one past 2, and it doesn't survive scrutiny:
- It is one of 6 event-table cells, with no multiple-testing correction.
- The event table weights big-news days by their event count.
- The calendar-time version, which fixes both problems, has too few days at a 1-day hold to
  confirm it.

**Reading:**
- Being mentioned in a hearing carries **no significant abnormal return** after Carhart
  factors and costs.
- This matches the literature's prior and the README's first 96-event run. This is the bar
  `llm_v0` must clear.
- The minimum-positions rule moved the point estimate from −0.5% to +7.8%. Neither is
  significant, but the rule was chosen after seeing data, so treat the +7.8% as an upper
  bound rather than an estimate.
- The random-date p of 0.08 is the closest thing to a signal. It would mean mentioned
  companies did somewhat better in the weeks after publication than at random dates in the
  same year. It is not significant, and it is a secondary test.

**Not run yet:**
- **The primary test** (`llm_v0`) needs `extract` outputs from a GGUF model; none exist in
  this database yet.
- **The holdout**: untouched.

### 2026-12-05: primary test, `llm_v0`, dev split. **Fails.**

**Sample:**
- The same 625 dev hearings as the baseline entry above. Both models saw the same
  2,390 candidate statements: dev, ≥ 200 characters, mentioning a listed company.
- Both use the `combined` task with grammar-constrained JSON. Llama produced 1 invalid output out
  of 2,390 calls; Qwen produced none.
- After grounding and netting to one event per hearing × company, Llama 3.1 8B gives
  743 events and Qwen2.5 14B gives 565.
- 0% of events were lost to missing prices.

**Primary spec** (calendar-time, `published`, 20-day hold, long − short, net of 10 bps/side,
≥ 10 positions per leg, 500 placebo reps):

| Model | Days | α/yr gross | α/yr net | NW t | Direction-shuffle p | Random-date p | Pass |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Llama 3.1 8B Q4_K_M | 187 | −2.2% | −6.9% | −0.60 | 0.525 | 0.226 | No |
| Qwen2.5 14B Q4_K_M | 101 | −24.1% | −28.5% | −1.32 | 0.900 | 0.707 | No |

The pass bar (α > 0, NW t > 2, direction-shuffle p < 0.05) fails on its first condition for both
models, so the Holm correction across the two co-primary tests changes nothing.

**Legs** (net α/yr, NW t; the short leg holds the shorted stocks, so negative means the shorts
worked):

| Model | Long | Short | Short-leg HML loading |
| --- | --- | --- | --- |
| Llama 3.1 8B | +0.7% (0.05), 252 days | +7.1% (0.77), 325 days | 0.45 |
| Qwen2.5 14B | −4.8% (−0.27), 161 days | +18.9% (1.89), 227 days | 0.46 |

**Reading:**
- The LLM's stance adds nothing measurable. With direction-shuffle p values of 0.53 and 0.90,
  randomly reassigning long and short labels does as well as the models' calls, or better.
- Neither model beats the mention baseline (+7.8%/yr long-only, t 1.15, random-date p 0.062 at
  500 reps), and the baseline is not significant either.
- The stocks both models shorted *rose* after publication. Those shorts load on value
  (HML ≈ 0.45): the models are bearish on the companies members attack, which skew toward banks
  and energy.
  - This is a secondary result found after seeing the data, and Qwen's t of 1.89 does not
    survive any correction. It is **not** evidence for a contrarian strategy and will not be
    tested as one on this data.
- Qwen's training data runs into 2024, so on dev hearings it could have "remembered" outcomes.
  That bias would push toward a pass, and Qwen still failed by the wider margin.
- The long-short series are short (101–187 qualifying days), so the test has low power. A small
  effect would not be detectable here. Large effects are ruled out.

**Deviations from this plan, recorded for transparency:**
- 500 placebo reps instead of the planned 200, for more precise p-values. Nothing else changed.
- Llama 3.1 8B was added as a co-primary model on 2026-12-04 at about 23:45. At that point a
  Qwen run at 65% coverage had already been seen (−39.6%/yr, t −1.28, shuffle p 0.955). Llama
  was chosen because its knowledge cutoff matches the dev/holdout split, not because of that
  result. Making it the sole primary would have looked like moving the goalposts, so both models
  are reported as co-primary.
- The `--min-positions 10` rule from the 2026-12-04 amendment applies.

**Holdout: not run.** The primary spec failed on dev, so there is no dev result for the holdout
to confirm. The holdout stays untouched and is still available for any new, pre-registered
hypothesis.

**Conclusion:** within this design (published transcripts, 20-day hold, Carhart alpha, one
event per hearing × company), statement-level LLM stance from congressional hearings shows no
tradable edge. That is consistent with this plan's prior, which comes from studies of members'
own trades (Eggers & Hainmueller 2013; Belmont et al. 2022). No cited study tested hearing
statements directly.

## Pre-registration 2 (2026-12-05): contrarian test on the holdout

Written and committed **before** any hearing held after 2023-12-31 was downloaded. Until this
commit, the local database held only the 625 dev hearings (2022–23).

**Where the hypothesis came from (post hoc, on dev):** the primary test failed. In the
secondary grid with `held` timing and a 20-day hold, though, the stocks both models called
*bearish* outperformed after the hearing:
- Llama 3.1 8B short leg: +20.7%/yr, t 2.46
- Qwen2.5 14B short leg: +16.0%/yr, t 2.69, Holm 0.049 within its grid
- Llama long − short: −28.2%/yr, t −2.26

This was found after looking at the data, so dev cannot confirm it. Only the untouched holdout
can.

**H2:** stocks that the LLM calls bearish in a hearing outperform the stocks it calls bullish
over the following 20 trading days.

| Setting | Value |
| --- | --- |
| Model | Llama 3.1 8B Instruct Q4_K_M only. Qwen2.5 is excluded because its training data runs into 2024, which overlaps the holdout. |
| Task and prompt | `combined`, `llm/prompts/combined.md` unchanged from commit `12b6f87` |
| Scorer | `llm_v0` with every direction flipped (`validate --contrarian`): long the bearish calls, short the bullish calls. Sentiment threshold 0.5, grounding and netting unchanged. |
| Sample | `--split holdout`: hearings held after 2023-12-31 from the same market committees as dev (`MARKET_COMMITTEES` in `cli.py`), as published on GovInfo on the download date. Fetched with `hearings sync --years-back 2` (2024–2026 sitemaps). |
| Candidates | Same as dev: ≥ 200 characters and mentioning a listed company (current ticker universe; the survivorship caveat applies). |
| Timing | `held`. Entry is at the first close after the hearing date, which assumes a system that processes hearings live. Hearings are broadcast live, so this is achievable in principle. |
| Portfolio | Long − short, 20-trading-day hold, net of 10 bps/side, ≥ 10 positions per leg, Carhart 4-factor, Newey-West lag 20 |
| Pass | Alpha > 0 with NW t > 2 **and** direction-shuffle p < 0.05 (500 reps, seed 0) |
| Underpowered | If fewer than 60 long − short days qualify, the result is reported as inconclusive and counted as a failure. |

**Rules:**
- One run. No prompt, threshold, hold or timing changes after the holdout data is downloaded.
- Secondary tests (reported only, not used to claim success): `published` timing on the same
  spec, and each leg on its own.
- If H2 fails or is inconclusive, the project is shelved. Intraday-reaction and member-holdings
  ideas go to the parking lot, not into another test on this data.

### 2026-12-05: pre-registration 2 result, holdout. **Fails.**

Run once, at commit `7006de9`: 521 hearings held 2024-01-10 to 2026-07-30, 683 events, no events
lost to missing prices. Llama 3.1 8B labeled all 2,238 candidate statements. Factor data ends
2026-09-30.

| Test | Long − short days | α/yr gross | α/yr net | NW t | Direction-shuffle p | Random-date p | Pass |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Primary: contrarian, `held` | 224 | −24.2% | −29.1% | −2.53 | 0.984 | 0.976 | No |
| Secondary: contrarian, `published` | 216 | +5.8% | +0.7% | 0.04 | 0.365 | 0.397 | n/a |

**Legs, `held`, net:** long (bearish calls) −1.6%/yr, t −0.18; short (bullish calls) +29.7%/yr,
t 3.01. The shorted stocks rose.

**Reading:**
- H2 is rejected. The sample was large enough to count (224 days, minimum 60).
- The sign is the opposite of dev, where bearish calls outperformed. The effect found on dev did
  not carry over.
- This is **not** evidence that the uninverted signal works. That was not the registered
  hypothesis, it had the opposite sign on dev, and it disappears with `published` timing.
- The holdout is now spent. A new hypothesis needs hearings held after it is registered.

### 2026-12-24: company-matching fixes, dev split (sensitivity check, not a new test)

Seven matching bugs were fixed in `market/tickers.py` and `signals/scoring.py`. Among them: `FB`
and `GOOG` answers were dropped, companies in a comma-separated list hid each other, and
possessives, AT&T, Merck and Deere were missed. Every result above was run on the unfixed code and
stands as recorded. The holdout was not rerun.

Same spec as the primary test (`published`, 20-day hold, ≥ 10 positions, net of 10 bps/side):

| Dev split | Events | Leg | Days | α/yr net | NW t |
| --- | --- | --- | --- | --- | --- |
| Baseline | 1,582 → 1,719 | long | 809 → 821 | +7.8% → +8.6% | 1.15 → 1.28 |
| Llama 3.1 8B | 743 → 821 | long − short | 187 → 204 | −6.9% → −8.8% | −0.60 → −0.77 |
| Qwen2.5 14B | 565 → 629 | long − short | 101 → 131 | −28.5% → −10.5% | −1.32 → −0.47 |

- No conclusion changes: nothing reaches t > 2.
- The model rows reuse saved outputs. The matcher now selects 2,498 candidate statements instead
  of 2,390, and the added ones have not been sent to a model.
- One event (Organon) is skipped because Yahoo no longer serves its price history.
- The stored ticker list predates the fix that stopped "unit" from matching "United". United
  Airlines, UPS and others stay missing until the list is downloaded again.

### 2026-12-24: late-entry fix, dev split (sensitivity check, not a new test)

The backtest entered at a stock's first available price, however late. A company that listed years
after the hearing was "bought" on its first trading day, up to 1,113 days after the decision. An
event is now skipped if the stock has no price within 7 calendar days of the decision, and the
report counts it as "not trading yet". The limit was not tuned; it is long enough for holiday
weekends and short halts.

| Dev split, `published`, 20 days, net | Late entries | α/yr net | NW t |
| --- | --- | --- | --- |
| Baseline, original matching | 25 | +7.8% → +9.4% | 1.15 → 1.46 |
| Baseline, fixed matching | 26 | +8.6% → +10.3% | 1.28 → 1.63 |
| Llama 3.1 8B, either matching | 0 | unchanged | unchanged |
| Qwen2.5 14B, either matching | 1 | unchanged | unchanged |

Still nothing reaches t > 2. The 1- and 5-day grids, the event table and the holdout were not
rerun, so their recorded figures may include late entries.
