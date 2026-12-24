"""Command-line interface. Run ``congress-trades -h`` for the full list."""

from __future__ import annotations

import argparse
import statistics
import sys
import time
import urllib.error
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import date, timedelta
from http.client import HTTPException
from pathlib import Path

from .analysis import most_active
from .backtest import member_trades, report, splits
from .backtest.event_study import HORIZONS, run_event_study
from .ingest import audio, house_ptr, ptr_transactions
from .ingest import hearings as src
from .ingest.people import resolve_speakers, with_presiding
from .market import tickers as tk
from .market.factors import load_factors
from .market.loader import load_prices
from .models import Hearing
from .signals import exposure, scoring
from .store import Store

DEFAULT_DB = Path("data/congress.db")
MARKET_COMMITTEES = [
    "Financial Services", "Banking", "Energy and Commerce", "Commerce", "Armed Services",
    "Finance", "Ways and Means", "Energy and Natural Resources", "Agriculture",
]


# ---------------------------------------------------------------- hearings
# What one bad package can raise: network failures after http.get's retries (OSError covers
# URLError and timeouts), truncated responses, malformed MODS XML, or missing dates.
FETCH_ERRORS = (OSError, HTTPException, ET.ParseError, ValueError)


def _save(store: Store, pid: str, meta: dict | None = None) -> str:
    meta = meta or src.fetch_meta(pid)
    hearing, statements, raw = src.fetch_hearing(pid, meta)
    if not statements:
        store.skip_package(pid, "no transcript text")
        return f"skip  {pid} (no transcript text)"
    store.save_hearing(hearing, statements, raw)
    store.save_participants(pid, with_presiding(meta["participants"], src.parse_presiding(raw)))
    return (f"saved {pid}  held {hearing.held_on}  published {hearing.published_on}  "
            f"{len(statements):>4} stmts  {hearing.committee}: {hearing.title[:50]}")


def _isolated(store: Store, pid: str, fetch: Callable[[], str | None]) -> str | None:
    """Run one package's fetch so its failure can't abort the rest of the run.

    A 404 is recorded as a permanent skip; anything else is reported but not recorded, so
    the next run retries it.
    """
    try:
        return fetch()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            store.skip_package(pid, "http 404")
            return f"skip  {pid} (http 404)"
        return f"error {pid}: HTTP {e.code}"
    except FETCH_ERRORS as e:
        return f"error {pid}: {type(e).__name__}: {e}"


def _hearings_fetch(args, store: Store) -> int:
    errors = 0
    for pid in args.package_ids:
        msg = _isolated(store, pid, lambda pid=pid: _save(store, pid))
        errors += msg.startswith("error")
        print(msg)
    return 1 if errors else 0


# Committee skips depend on the run's --committee filter, so they are cached filter results
# (with the package's committee names) rather than permanent decisions.
COMMITTEE_SKIP = "committee: "


def _wants(committee_names: str, wanted: list[str]) -> bool:
    """``committee_names`` is lowercased and " | "-joined; an empty ``wanted`` keeps all."""
    return not wanted or any(w in committee_names for w in wanted)


def _backfill_one(store: Store, pid: str, wanted: list[str]) -> str | None:
    """Fetch one package if its committee is wanted. None means filtered out."""
    meta = src.fetch_meta(pid)
    names = " | ".join(name for _, name in meta["committees"]).lower()
    if not _wants(names, wanted):
        store.skip_package(pid, f"{COMMITTEE_SKIP}{names or '?'}")
        return None
    return _save(store, pid, meta)


def _hearings_backfill(args, store: Store) -> int:
    wanted = [c.lower() for c in args.committee]
    saved = errors = 0
    for year in args.year:
        try:
            pids = src.list_packages(year)
        except FETCH_ERRORS as e:
            print(f"error {year} sitemap: {e}")
            errors += 1
            continue
        print(f"{year}: {len(pids)} hearing packages on GovInfo")
        s, e = _backfill_year(store, pids, wanted, args.limit and args.limit - saved)
        saved, errors = saved + s, errors + e
        if args.limit and saved >= args.limit:
            break
    print(f"Saved {saved} hearings, {errors} errors.")
    return 1 if errors else 0


def _hearings_sync(args, store: Store) -> int:
    # A transcript is filed under the year the hearing was *held* but usually published months
    # (sometimes years) later, so new ones keep appearing in older sitemaps. Stored and
    # skipped packages cost no requests, so rescanning recent years is cheap.
    this_year = date.today().year
    args.year = list(range(this_year - args.years_back, this_year + 1))
    args.limit = None
    return _hearings_backfill(args, store)


def _backfill_year(
    store: Store, pids: list[str], wanted: list[str], limit: int | None
) -> tuple[int, int]:
    saved = errors = 0
    for pid in pids:
        if limit is not None and saved >= limit:
            break
        reason = store.skip_reason(pid)
        if reason is None and store.has_hearing(pid):
            continue  # already saved
        if reason is not None and not (
            reason.startswith(COMMITTEE_SKIP)
            and _wants(reason.removeprefix(COMMITTEE_SKIP), wanted)
        ):
            continue  # permanent skip, or filtered out again (decided without a request)
        msg = _isolated(store, pid, lambda pid=pid: _backfill_one(store, pid, wanted))
        if msg is None:
            continue
        saved += msg.startswith("saved")
        errors += msg.startswith("error")
        print(msg)
    return saved, errors


def _enrich_one(store: Store, pid: str) -> str:
    raw = store.raw_text(pid) or ""
    people = with_presiding(src.fetch_meta(pid)["participants"], src.parse_presiding(raw))
    store.save_participants(pid, people)
    speakers = {st.speaker for st in store.statements(pid)}
    resolved = resolve_speakers(speakers, people)
    return (f"enrich {pid}  {len(people):>3} people  "
            f"{len(resolved)}/{len(speakers)} speakers identified")


def _hearings_enrich(args, store: Store) -> int:
    pids = args.package_ids or store.hearings_without_participants()
    print(f"{len(pids)} hearings to enrich")
    errors = 0
    for pid in pids:
        msg = _isolated(store, pid, lambda pid=pid: _enrich_one(store, pid))
        errors += msg.startswith("error")
        print(msg)
    return 1 if errors else 0


def _hearings_speakers(args, store: Store) -> int:
    people = store.participants(args.package_id)
    counts: dict[str, int] = {}
    for st in store.statements(args.package_id):
        counts[st.speaker] = counts.get(st.speaker, 0) + 1
    resolved = resolve_speakers(counts, people)
    for speaker, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        p = resolved.get(speaker)
        who = (f"{p.role:<7} {p.name}  {p.party}-{p.state}".rstrip(" -") if p and p.role == "member"
               else f"{p.role:<7} {p.name}  {p.description[:50]}" if p else "?")
        print(f"{n:>4}  {speaker:<26} {who}")
    return 0


def _hearings_listen(args, store: Store) -> int:
    """Transcribe a recording or live stream, saving each statement as it completes."""
    pid = audio.live_package_id(args.title, args.date)
    if store.has_hearing(pid):
        # Model outputs are keyed by statement number, so new text must not reuse the ID.
        print(f"{pid} is already stored; use a different --title.")
        return 1
    engine = audio.WhisperEngine(args.asr_model)
    # Broadcast live, so the words were public on the day they were spoken.
    hearing = Hearing(pid, args.title, args.committee, args.chamber, args.congress,
                      args.date, args.date)
    done = []
    chunks = audio.audio_chunks(args.source, args.chunk_seconds,
                                args.max_minutes and args.max_minutes * 60)
    try:
        for st in audio.transcribe(pid, chunks, engine.transcribe):
            done.append(st)
            store.save_hearing(hearing, done, "\n\n".join(s.text for s in done))
            print(f"[{st.seq:>3}] {st.text}", flush=True)
    except KeyboardInterrupt:
        print("Stopped; the statements above are saved.")
    except RuntimeError as e:
        print(f"error: {e}")
        return 1
    if not done:
        print("No speech found.")
        return 1
    print(f"saved {pid}  {len(done)} statements. Next: congress-trades extract {pid} "
          f"--tasks exposure --model <file>.gguf")
    return 0


def _hearings_list(args, store: Store) -> int:
    for h in store.hearings():
        n = len(store.statements(h.package_id))
        print(f"{h.held_on}  pub {h.published_on}  {h.package_id:<20} {n:>4}  "
              f"{h.committee[:22]:<22} {h.title[:50]}")
    return 0


# ---------------------------------------------------------------- tickers / prices
def _mention_index(store: Store) -> tk.MentionIndex:
    listings = store.listings()
    if not listings:
        sys.exit("No tickers stored. Run `congress-trades tickers sync` first.")
    return tk.MentionIndex(listings)


def _tickers_sync(args, store: Store) -> int:
    print(f"Stored {store.save_listings(tk.fetch_listings())} listed common stocks.")
    return 0


def _mentions(args, store: Store) -> int:
    index = _mention_index(store)
    stmts = store.statements(args.package_id)
    names = tk.speaker_surnames(s.speaker for s in stmts)
    hit = 0
    for st in stmts:
        found = index.find(st.text, names)
        if found:
            hit += 1
            print(f"[{st.seq:>3}] {st.speaker:<18} {found}")
    print(f"{hit}/{len(stmts)} statements mention a listed company.")
    return 0


def _prices(args, store: Store) -> int:
    series = load_prices(store, args.symbol.upper(), args.start, args.end)
    days = sorted(series)
    if not days:
        print("No prices returned.")
        return 1
    print(f"{args.symbol.upper()}: {len(days)} days {days[0]} -> {days[-1]}, "
          f"last adj close {series[days[-1]]:.2f}")
    return 0


# ---------------------------------------------------------------- LLM
def _extract(args, store: Store) -> int:
    from .llm import LlamaCppEngine, run_task, trace_exposure

    pids = [h.package_id for h in store.hearings()] if args.package_id == "all" else [
        args.package_id]
    index = _mention_index(store) if args.prefilter else None
    # The grammar shortcut can abort the process on the exposure prompts (seen with Qwen2.5),
    # so those runs use the slower stock sampler.
    traces = exposure.TASK in args.tasks
    engine = (LlamaCppEngine(str(args.model), grammar_prefilter_p=0) if traces
              else LlamaCppEngine(str(args.model)))
    resolver = tk.NameResolver(store.listings()) if traces else None
    model_id = args.model.name
    for pid in pids:
        hearing = store.hearing(pid)
        if hearing is None:
            print(f"{pid} not stored; run `hearings fetch {pid}` first.")
            return 1
        stmts = store.statements(pid, min_chars=args.min_chars)
        wanted = {task: stmts for task in args.tasks}
        if index:
            names = tk.speaker_surnames(s.speaker for s in store.statements(pid))
            named = [s for s in stmts if index.find(s.text, names)]
            # Exposure looks for companies nobody named, so it has its own filter.
            wanted = {task: [s for s in stmts if exposure.topics(s.text)]
                      if task == exposure.TASK else named for task in args.tasks}
        wanted = {task: {s.seq for s in sts[: args.limit]} for task, sts in wanted.items()}
        stmts = [s for s in stmts if any(s.seq in seqs for seqs in wanted.values())]
        print(f"{pid}: {len(stmts)} statements to process")
        for st in stmts:
            for task in args.tasks:
                if st.seq not in wanted[task] or store.has_output(st, task, model_id):
                    continue
                t0 = time.perf_counter()
                try:
                    if task == exposure.TASK:
                        out, usage = trace_exposure(engine, hearing, st, resolver.find)
                    else:
                        out, usage = run_task(engine, task, hearing, st), engine.last_usage
                except ValueError as e:
                    print(f"[{st.seq:>3}] {task}: invalid output ({e})")
                    continue
                ms = (time.perf_counter() - t0) * 1000
                store.log_output(st, task, model_id, out, ms, usage)
                print(f"[{st.seq:>3}] {st.speaker:<18} {task:<9} {ms:>6.0f}ms {out}")
    return 0


def _latency(args, store: Store) -> int:
    rows = store.latency_rows()
    if not rows:
        print("No timed model calls yet. Run `extract` first.")
        return 1
    groups: dict[tuple[str, str], list] = {}
    for r in rows:
        groups.setdefault((r["model"], r["task"]), []).append(r)
    print(f"{'model':<38} {'task':<10} {'n':>4} {'p50 ms':>8} {'p95 ms':>8} {'out tok/s':>10}")
    for (model, task), rs in sorted(groups.items()):
        lat = sorted(r["latency_ms"] for r in rs)
        p95 = lat[min(len(lat) - 1, int(0.95 * len(lat)))]
        toks = [r["completion_tokens"] / (r["latency_ms"] / 1000) for r in rs
                if r["completion_tokens"]]
        tps = f"{statistics.mean(toks):.1f}" if toks else "-"
        print(f"{model[:38]:<38} {task:<10} {len(rs):>4} {statistics.median(lat):>8.0f} "
              f"{p95:>8.0f} {tps:>10}")
    return 0


# ---------------------------------------------------------------- validation
def _hearing_pool(args, store: Store) -> list[Hearing]:
    """Hearings to evaluate. Live transcripts never mix with GovInfo ones: the same hearing
    could count twice, and the pre-registered samples are defined on GovInfo transcripts."""
    if args.split == "live":
        return [h for h in store.hearings() if audio.is_live(h.package_id)]
    dev, holdout = splits.split(
        h for h in store.hearings() if not audio.is_live(h.package_id))
    if args.split != "dev":
        print("WARNING: evaluating on the holdout set. Don't tune on what you see here.\n")
    return {"dev": dev, "holdout": holdout, "all": dev + holdout}[args.split]


def _event_source(args, store: Store, pool: list[Hearing]) -> Callable[[str], list]:
    """timing -> events for the chosen scorer."""
    items = [(h, st) for h in pool for st in store.statements(h.package_id)]
    index = _mention_index(store)
    outputs = store.outputs(args.model) if args.scorer != "baseline" else {}
    if args.scorer == "baseline":
        return lambda timing: scoring.mention_baseline(items, index, timing)
    if args.scorer == "exposure":
        resolver = tk.NameResolver(store.listings())
        if lost := exposure.unresolved(items, outputs):
            top = ", ".join(f"{name} ({n})" for name, n in lost.most_common(10))
            print(f"no listing found for {len(lost)} company names, most often: {top}\n")
        return lambda timing: exposure.exposure_v0(items, outputs, index, resolver, timing)
    return lambda timing: scoring.llm_v0(items, outputs, index, timing, args.sentiment_threshold)


def _compare(args, store: Store) -> int:
    """Hearing signals next to members' own trades in the same stocks."""
    pool = _hearing_pool(args, store)
    events = _event_source(args, store, pool)(args.timing)
    if not events:
        print("No events generated. (LLM scorers need `extract` outputs for these hearings.)")
        return 1
    trades = member_trades.member_trades(store.ptr_transactions(), store.filings())
    if not trades:
        print("No member trades stored. Run `ptr ingest` and `ptr transactions` first.")
        return 1
    lo = min(e.decision_date for e in events)
    hi = max(e.decision_date for e in events)
    print(f"scorer={args.scorer} timing={args.timing} split={args.split} hearings={len(pool)} "
          f"events={len(events)} ({lo} to {hi})")
    print(f"House trades stored: {len(trades)} "
          f"({trades[0].traded_on} to {trades[-1].traded_on}); no Senate trades\n")
    matches = member_trades.match(events, trades, args.window)
    print(f"{len(matches)} of {len(events)} signals have a member trade in the same stock "
          f"within {args.window} days")
    result = member_trades.agreement(matches, args.placebo, args.seed)
    if result is None:
        print("No signal has a clear net buy or sell by members, so there is nothing to compare.")
        return 0
    n = sum(m.net_side != 0 for m in matches)
    chance = sum(result.null) / len(result.null) if result.null else float("nan")
    print(f"agreement: {result.observed:.0%} of {n} signals point the way members traded "
          f"(shuffled directions: {chance:.0%}, p {result.p:.3f})\n")

    followed = member_trades.trade_events(matches)
    studies = [("Hearing signal, all events", events),
               ("Hearing signal, events with a member trade", [m.event for m in matches]),
               ("Following the member, from the trade date (not public yet)", followed["traded"]),
               ("Following the member, from the disclosure date", followed["disclosed"])]
    every = [e for _, evs in studies for e in evs]
    lo = min(e.decision_date for e in every) - timedelta(days=7)
    hi = min(max(e.decision_date for e in every)
             + timedelta(days=max(HORIZONS) * 7 // 5 + 14), date.today())
    bench = load_prices(store, args.benchmark, lo, hi)
    prices = {t: load_prices(store, t, lo, hi) for t in sorted({e.ticker for e in every})}
    for title, evs in studies:
        print(f"{title}\n{report.event_table(run_event_study(evs, prices, bench))}\n")
    return 0


def _validate(args, store: Store) -> int:
    pool = _hearing_pool(args, store)
    source = _event_source(args, store, pool)

    def events_for(timing: str) -> list:
        evs = source(timing)
        return scoring.invert(evs) if args.contrarian else evs

    timings = ["held", "published"] if args.grid else [args.timing]
    by_timing = {t: events_for(t) for t in timings}
    every = [e for evs in by_timing.values() for e in evs]
    if not every:
        print("No events generated. (LLM scorer needs `extract` outputs for these hearings.)")
        return 1
    lo = min(e.decision_date for e in every) - timedelta(days=7)
    # Enough calendar days to cover the longest holding window in trading days.
    span = max(max(HORIZONS), args.hold) * 7 // 5 + 14
    hi = min(max(e.decision_date for e in every) + timedelta(days=span), date.today())
    bench = load_prices(store, args.benchmark, lo, hi)
    prices = {t: load_prices(store, t, lo, hi) for t in sorted({e.ticker for e in every})}

    if args.grid:
        print(f"scorer={args.scorer}{'(contrarian)' if args.contrarian else ''} "
              f"split={args.split} hearings={len(pool)} "
              + " ".join(f"events[{t}]={len(v)}" for t, v in by_timing.items()) + "\n")
        factors = load_factors(args.db.parent / "factors")
        print(report.grid_report(by_timing, prices, bench, factors, HORIZONS, args.cost_bps,
                                 args.min_positions))
        return 0
    events = by_timing[args.timing]
    print(f"scorer={args.scorer}{'(contrarian)' if args.contrarian else ''} "
          f"timing={args.timing} split={args.split} "
          f"hearings={len(pool)} events={len(events)} benchmark={args.benchmark}\n")
    if args.method == "event":
        res = run_event_study(events, prices, bench)
        print(f"skipped: {len(res.skipped_no_prices)} no price data (delisted?), "
              f"{len(res.skipped_not_trading)} not trading yet, "
              f"{len(res.skipped_out_of_range)} too recent\n")
        print(report.event_table(res))
    else:
        factors = load_factors(args.db.parent / "factors")
        print(report.ctp_report(events, prices, bench, factors, args.hold, args.cost_bps,
                                args.placebo, args.seed, args.min_positions))
    return 0


# ---------------------------------------------------------------- distillation
def _distill_label(args, store: Store) -> int:
    """Teacher pass: label every dev candidate statement with the combined task (resumable)."""
    from .llm import LlamaCppEngine, run_task
    from .training import dataset

    items = dataset.candidates(store, _mention_index(store))
    model_id = args.model.name
    todo = [(h, st) for h, st in items if not store.has_output(st, dataset.TASK, model_id)]
    print(f"{len(items)} candidate statements, {len(todo)} still to label with {model_id}")
    engine = LlamaCppEngine(str(args.model), n_ctx=args.n_ctx)
    t_start = time.perf_counter()
    for i, (h, st) in enumerate(todo[: args.limit], 1):
        t0 = time.perf_counter()
        try:
            out = run_task(engine, dataset.TASK, h, st)
        except ValueError as e:
            print(f"[{i}] {st.package_id}#{st.seq}: invalid output ({str(e)[:80]})")
            continue
        ms = (time.perf_counter() - t0) * 1000
        store.log_output(st, dataset.TASK, model_id, out, ms, engine.last_usage)
        rate = i / (time.perf_counter() - t_start) * 3600
        print(f"[{i}/{min(len(todo), args.limit)}] {st.package_id}#{st.seq} {ms:>6.0f}ms "
              f"({rate:.0f}/h) tickers={out.get('tickers')} dir={out.get('direction')}",
              flush=True)
    return 0


def _distill_build(args, store: Store) -> int:
    from .training import dataset

    stats = dataset.build(store, _mention_index(store), args.teacher, args.out, args.valid_frac)
    print(f"train={stats.train} valid={stats.valid} unlabeled={stats.unlabeled} "
          f"teacher tickers dropped as ungrounded={stats.tickers_dropped} -> {args.out}")
    return 0


def _distill_train(args, store: Store) -> int:
    from .training import pipeline

    pipeline.train(args.base, args.data, args.run / "adapters", iters=args.iters,
                   batch_size=args.batch_size, num_layers=args.num_layers,
                   learning_rate=args.lr)
    return 0


def _distill_export(args, store: Store) -> int:
    from .training import pipeline

    f16 = pipeline.fuse_to_gguf(args.base, args.run / "adapters", args.run)
    print(f"f16: {f16} ({f16.stat().st_size / 1e9:.2f} GB)")
    for q in args.quants:
        out = pipeline.quantize(f16, args.run / f"{args.run.name}-{q}.gguf", q)
        print(f"{q}: {out} ({out.stat().st_size / 1e9:.2f} GB)")
    return 0


def _distill_eval(args, store: Store) -> int:
    """Run a model on the held-out (valid) hearings and score agreement with the teacher."""
    from .llm import LlamaCppEngine, run_task
    from .training import dataset
    from .training.evaluate import Agreement

    index = _mention_index(store)
    labels = store.outputs(args.teacher)
    items = [(h, st) for h, st in dataset.candidates(store, index)
             if dataset.is_valid_hearing(h.package_id, args.valid_frac)
             and dataset.TASK in labels.get((st.package_id, st.seq), {})][: args.limit]
    if not items:
        print("No labeled validation statements. Run `distill label` first.")
        return 1
    engine = LlamaCppEngine(str(args.model), n_ctx=args.n_ctx)
    model_id = args.model.name
    agg = Agreement()
    names: dict[str, set[str]] = {}
    for h, st in items:
        if h.package_id not in names:
            names[h.package_id] = tk.speaker_surnames(
                s.speaker for s in store.statements(h.package_id))
        ref = dataset.clean_label(labels[(st.package_id, st.seq)][dataset.TASK],
                                  index.find(st.text, names[h.package_id]), index.canonical)
        t0 = time.perf_counter()
        try:
            pred = run_task(engine, dataset.TASK, h, st, constrained=args.schema)
        except ValueError:
            pred = None
        ms = (time.perf_counter() - t0) * 1000
        agg.latencies_ms.append(ms)
        if engine.last_timing:
            agg.timings.append(engine.last_timing)
        if pred is not None:
            store.log_output(st, dataset.TASK, model_id, pred, ms, engine.last_usage)
            pred = {**pred, "tickers": [index.canonical(str(t)) for t in pred["tickers"]]}
        agg.add(ref, pred)
    print(f"model={model_id} teacher={args.teacher} schema_constrained={args.schema}")
    for k, v in agg.summary().items():
        print(f"  {k:<17} {v:.3f}" if isinstance(v, float) else f"  {k:<17} {v}")
    return 0


# ---------------------------------------------------------------- PTRs
def _ptr_ingest(args, store: Store) -> int:
    for year in args.year:
        filings = house_ptr.fetch_ptrs(year)
        print(f"{year}: {len(filings)} PTRs, {store.upsert_filings(filings)} new")
    return 0


def _ptr_transactions_one(store: Store, f) -> str:
    try:
        pdf = ptr_transactions.fetch_pdf(f.year, f.doc_id)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            store.save_ptr_transactions(f.doc_id, [], "http 404")
            return f"skip  {f.doc_id} (http 404)"
        return f"error {f.doc_id}: HTTP {e.code}"
    except FETCH_ERRORS as e:
        return f"error {f.doc_id}: {type(e).__name__}: {e}"
    try:
        status, txs = ptr_transactions.read_pdf(f.doc_id, pdf)
    except Exception as e:  # pypdf's errors share no narrower base class
        # A malformed PDF stays malformed: record it so later runs don't re-download it.
        status, txs = f"unreadable: {type(e).__name__}", []
    store.save_ptr_transactions(f.doc_id, txs, status)
    if not txs:
        return f"skip  {f.doc_id} ({status})"
    return f"saved {f.doc_id} {f.last}: {len(txs)} transactions"


def _ptr_transactions(args, store: Store) -> int:
    ptr_transactions.require_pypdf()
    todo = store.filings_without_transactions(args.year)[:args.limit]
    if not todo:
        print("No unprocessed filings. Run `congress-trades ptr ingest` to add more.")
        return 0
    errors = 0
    for f in todo:
        msg = _ptr_transactions_one(store, f)
        errors += msg.startswith("error")
        print(msg)
    print(f"{len(todo)} filings processed, {errors} errors")
    return 1 if errors else 0


def _ptr_trades(args, store: Store) -> int:
    names = {f.doc_id: f"{f.first} {f.last}" for f in store.filings()}
    rows = store.ptr_transactions(ticker=args.ticker, since=args.since)[:args.limit]
    if not rows:
        print("No transactions stored. Run `congress-trades ptr transactions` first.")
        return 1
    for t in rows:
        owner = f" ({ptr_transactions.OWNERS[t.owner]})" if t.owner else ""
        print(f"{t.tx_date}  {t.ticker or '-':<6} {t.tx_type:<11} {t.amount:<24} "
              f"{names.get(t.doc_id, t.doc_id)}{owner}")
    return 0


def _ptr_top(args, store: Store) -> int:
    rows = most_active(store.filings(since=args.since), limit=args.limit)
    if not rows:
        print("No filings stored. Run `congress-trades ptr ingest` first.")
        return 1
    width = max(len(r.name) for r in rows)
    print(f"{'#':>3}  {'Member':<{width}}  {'Dist':<5} {'PTRs':>5}  Last filed")
    for i, r in enumerate(rows, 1):
        print(f"{i:>3}  {r.name:<{width}}  {r.state_district:<5} {r.filings:>5}  {r.last_filed}")
    return 0


def _signal_args(p: argparse.ArgumentParser) -> None:
    """Options that pick which signals to evaluate, shared by `validate` and `compare`."""
    p.add_argument("--scorer", choices=["baseline", "llm", "exposure"], default="baseline",
                   help="exposure = companies a policy action reaches without being named")
    p.add_argument("--timing", choices=["held", "published"], default="published")
    p.add_argument("--split", choices=["dev", "holdout", "all", "live"], default="dev",
                   help="live = only hearings transcribed with `hearings listen`")
    p.add_argument("--model", default=None, help="Filter LLM outputs to this model file name")
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--sentiment-threshold", type=float, default=0.5)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="congress-trades",
        description="Trading signals from congressional hearings, extracted by a local LLM.",
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite path (default: %(default)s)")
    sub = p.add_subparsers(dest="command", required=True)
    iso = date.fromisoformat

    hp = sub.add_parser("hearings", help="Hearing transcripts").add_subparsers(
        dest="action", required=True)
    f = hp.add_parser("fetch", help="Download specific hearings by GovInfo package ID")
    f.add_argument("package_ids", nargs="+")
    f.set_defaults(func=_hearings_fetch)
    committee_help = "Substring filters on committee name (empty = all committees)"
    b = hp.add_parser("backfill", help="Bulk-download years of hearings from market committees")
    b.add_argument("--year", type=int, nargs="+", required=True)
    b.add_argument("--committee", nargs="*", default=MARKET_COMMITTEES, help=committee_help)
    b.add_argument("--limit", type=int, default=25)
    b.set_defaults(func=_hearings_backfill)
    sy = hp.add_parser("sync", help="Fetch every newly published hearing from recent years")
    sy.add_argument("--years-back", type=int, default=2,
                    help="Also rescan this many prior years (default: %(default)s)")
    sy.add_argument("--committee", nargs="*", default=MARKET_COMMITTEES, help=committee_help)
    sy.set_defaults(func=_hearings_sync)
    en = hp.add_parser("enrich", help="Add members/witnesses to stored hearings that lack them")
    en.add_argument("package_ids", nargs="*", help="Default: every hearing without participants")
    en.set_defaults(func=_hearings_enrich)
    spk = hp.add_parser("speakers", help="Who each speaker in a hearing is")
    spk.add_argument("package_id")
    spk.set_defaults(func=_hearings_speakers)
    li = hp.add_parser("listen", help="Transcribe a hearing recording or live stream (Whisper)")
    li.add_argument("source", help="Audio/video file, or a stream URL that ffmpeg can open")
    li.add_argument("--asr-model", type=Path, required=True, help="Path to a ggml Whisper model")
    li.add_argument("--title", required=True)
    li.add_argument("--committee", required=True)
    li.add_argument("--chamber", choices=["HOUSE", "SENATE"], required=True)
    li.add_argument("--congress", type=int, default=119)
    li.add_argument("--date", type=iso, default=date.today(),
                    help="Date the hearing was held (default: today)")
    li.add_argument("--chunk-seconds", type=int, default=30)
    li.add_argument("--max-minutes", type=int, default=None)
    li.set_defaults(func=_hearings_listen)
    hp.add_parser("list", help="List stored hearings").set_defaults(func=_hearings_list)

    tp = sub.add_parser("tickers", help="US-listed ticker universe").add_subparsers(
        dest="action", required=True)
    tp.add_parser("sync", help="Download Nasdaq/NYSE listings").set_defaults(func=_tickers_sync)

    m = sub.add_parser("mentions", help="Show listed companies mentioned in a hearing")
    m.add_argument("package_id")
    m.set_defaults(func=_mentions)

    pr = sub.add_parser("prices", help="Load (and cache) daily adjusted prices")
    pr.add_argument("symbol")
    pr.add_argument("--start", type=iso, default=date.today() - timedelta(days=365))
    pr.add_argument("--end", type=iso, default=date.today())
    pr.set_defaults(func=_prices)

    ex = sub.add_parser("extract", help="Run local llama.cpp extraction over stored hearings")
    ex.add_argument("package_id", help="GovInfo package ID, or 'all'")
    ex.add_argument("--model", type=Path, required=True, help="Path to a GGUF model")
    ex.add_argument("--tasks", nargs="+", default=["entities", "sentiment", "signal"])
    ex.add_argument("--limit", type=int, default=25, help="Max statements per hearing")
    ex.add_argument("--min-chars", type=int, default=200, help="Skip short procedural remarks")
    ex.add_argument("--no-prefilter", dest="prefilter", action="store_false",
                    help="Also process statements that mention no listed company")
    ex.set_defaults(func=_extract)

    sub.add_parser("latency", help="Per-model/task latency and throughput").set_defaults(
        func=_latency)

    v = sub.add_parser("validate", help="Event-study backtest of signals vs. a benchmark")
    _signal_args(v)
    v.add_argument("--method", choices=["ctp", "event"], default="ctp",
                   help="ctp = calendar-time portfolio + 4-factor alpha (primary); "
                        "event = per-event CAR table")
    v.add_argument("--hold", type=int, default=20, help="Holding period in trading days (ctp)")
    v.add_argument("--cost-bps", type=float, default=10.0, help="Cost per side, bps (ctp)")
    v.add_argument("--placebo", type=int, default=0, metavar="N",
                   help="Placebo reps for permutation p-values (ctp; 200 is a good default)")
    v.add_argument("--seed", type=int, default=0)
    v.add_argument("--min-positions", type=int, default=10,
                   help="Drop portfolio days with fewer open positions per leg (ctp, grid)")
    v.add_argument("--contrarian", action="store_true",
                   help="Flip every signal's direction (pre-registration 2 in BACKTEST_PLAN.md)")
    v.add_argument("--grid", action="store_true",
                   help="Secondary grid: held/published × hold 1/5/20 × legs, Holm-adjusted")
    v.set_defaults(func=_validate)

    cmp = sub.add_parser("compare", help="Compare hearing signals with members' own trades")
    _signal_args(cmp)
    cmp.add_argument("--window", type=int, default=30,
                     help="Calendar days between hearing and trade (default: %(default)s)")
    cmp.add_argument("--placebo", type=int, default=500, metavar="N", help="Shuffle reps")
    cmp.add_argument("--seed", type=int, default=0)
    cmp.set_defaults(func=_compare)

    dp = sub.add_parser("distill", help="Teacher labeling + student fine-tuning").add_subparsers(
        dest="action", required=True)
    dl = dp.add_parser("label", help="Label dev-set statements with a local teacher model")
    dl.add_argument("--model", type=Path, required=True, help="Teacher GGUF")
    dl.add_argument("--limit", type=int, default=10_000)
    dl.add_argument("--n-ctx", type=int, default=4096)
    dl.set_defaults(func=_distill_label)
    db = dp.add_parser("build", help="Export teacher labels as train/valid JSONL")
    db.add_argument("--teacher", required=True, help="Teacher model file name")
    db.add_argument("--out", type=Path, default=Path("data/distill"))
    db.add_argument("--valid-frac", type=float, default=0.15)
    db.set_defaults(func=_distill_build)
    dt = dp.add_parser("train", help="LoRA fine-tune a student with MLX")
    dt.add_argument("--base", required=True, help="HF repo or path, e.g. "
                    "mlx-community/Llama-3.2-1B-Instruct-bf16")
    dt.add_argument("--data", type=Path, default=Path("data/distill"))
    dt.add_argument("--run", type=Path, required=True, help="Output dir, e.g. runs/llama-1b")
    dt.add_argument("--iters", type=int, default=600)
    dt.add_argument("--batch-size", type=int, default=2)
    dt.add_argument("--num-layers", type=int, default=16)
    dt.add_argument("--lr", type=float, default=1e-4)
    dt.set_defaults(func=_distill_train)
    de = dp.add_parser("export", help="Fuse adapter, export GGUF, quantize")
    de.add_argument("--base", required=True)
    de.add_argument("--run", type=Path, required=True)
    de.add_argument("--quants", nargs="+", default=["Q8_0", "Q4_K_M"])
    de.set_defaults(func=_distill_export)
    dv = dp.add_parser("eval", help="Agreement with the teacher on held-out hearings")
    dv.add_argument("--model", type=Path, required=True)
    dv.add_argument("--teacher", required=True)
    dv.add_argument("--limit", type=int, default=200)
    dv.add_argument("--valid-frac", type=float, default=0.15)
    dv.add_argument("--n-ctx", type=int, default=4096)
    dv.add_argument("--no-schema", dest="schema", action="store_false",
                    help="Disable grammar-constrained decoding (to measure its effect)")
    dv.set_defaults(func=_distill_eval)

    pp = sub.add_parser("ptr", help="House trade disclosures (PTRs)").add_subparsers(
        dest="action", required=True)
    pi = pp.add_parser("ingest", help="Download PTR filings from the House Clerk")
    pi.add_argument("--year", type=int, nargs="+", default=[date.today().year])
    pi.set_defaults(func=_ptr_ingest)
    pt = pp.add_parser("top", help="Members ranked by number of PTRs filed")
    pt.add_argument("--limit", type=int, default=10)
    pt.add_argument("--since", type=iso, default=None)
    pt.set_defaults(func=_ptr_top)
    px = pp.add_parser("transactions",
                       help="Download stored filings' PDFs and parse their trades (needs pypdf)")
    px.add_argument("--year", type=int, nargs="+", default=None,
                    help="Only filings from these years (default: all stored)")
    px.add_argument("--limit", type=int, default=None)
    px.set_defaults(func=_ptr_transactions)
    pr = pp.add_parser("trades", help="Parsed PTR transactions, newest first")
    pr.add_argument("--ticker", default=None)
    pr.add_argument("--since", type=iso, default=None)
    pr.add_argument("--limit", type=int, default=50)
    pr.set_defaults(func=_ptr_trades)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args, Store(args.db))


if __name__ == "__main__":
    sys.exit(main())
