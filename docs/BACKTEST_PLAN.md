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
| ≥ 10 positions/day | 809 | 36.4 | +10.4% | +7.8% | 1.15 | 1.04 | 1.01 | 18% | 0.080 |
| ≥ 1 position/day | 1092 | 28.1 | +2.2% | −0.5% | −0.04 | 1.10 | 0.46 | 43% | 0.672 |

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
