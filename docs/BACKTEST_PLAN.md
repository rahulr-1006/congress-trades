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

## Results log

_Append dated entries here: spec, sample, alpha, t, placebo p._
