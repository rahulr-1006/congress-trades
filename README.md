# congress-trades

![CI](https://github.com/rahulr-1006/congress-trades/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![llama.cpp](https://img.shields.io/badge/inference-llama.cpp-orange)
![License](https://img.shields.io/badge/license-MIT-green)

**An offline LLM pipeline that turns U.S. congressional hearing transcripts into auditable,
backtested trading signals.** Extraction runs on a local llama.cpp model, and the signals go
through a pre-registered factor-model backtest.

- **Data engineering:** keyless ingestion of GovInfo hearing transcripts (speakers, committees,
  held and publish dates) and House STOCK Act trade disclosures (PTR PDFs), stored in SQLite.
- **Local LLM inference:** llama.cpp (GGUF, Metal/CUDA) extracts companies, stance and policy
  signals per statement. Output is JSON-schema constrained via a compiled grammar, and every
  call is logged with latency and token counts.
- **Model distillation:** a local Qwen2.5-14B teacher labels statements, MLX LoRA trains small
  Llama students, and llama.cpp converts and quantizes them to GGUF
  ([docs/FINETUNING.md](docs/FINETUNING.md)).
- **Honest evaluation:** calendar-time portfolios with Carhart 4-factor alpha, Newey-West SEs,
  permutation placebos, Holm correction, a knowledge-cutoff holdout and a pre-registered
  primary hypothesis (result: no edge, reported as such) ([docs/BACKTEST_PLAN.md](docs/BACKTEST_PLAN.md)).

No API keys and no cloud calls. The core package is stdlib-only, and the full test suite runs offline in CI.

## Pipeline

```mermaid
flowchart LR
    A[GovInfo hearing<br/>transcripts + MODS] --> B[Parse statements<br/>& identify speakers]
    B --> C[Company-mention<br/>pre-filter]
    C -->|~2% of statements| D[llama.cpp local LLM<br/>entities / sentiment / signal]
    D --> E[(SQLite<br/>audit log)]
    E --> F[Scoring<br/>grounded tickers,<br/>1 event per hearing x company]
    F --> G[Backtest<br/>Carhart alpha, placebos]
    H[Prices + Fama-French<br/>factors] --> G
    I[House PTR<br/>disclosures] --> E
```

SQLite (`data/congress.db`) sits between every stage. Modules pass plain dataclasses, and
`cli.py` wires them together.

| Package | Responsibility |
| --- | --- |
| `ingest/` | GovInfo transcripts + MODS metadata, speaker → member/witness resolution, House PTR filings and PDF transaction parsing |
| `market/` | Ticker universe (Nasdaq Trader), n-gram company-mention index, price cache, Ken French factor data |
| `llm/` | llama.cpp engine (schema → grammar, timing breakdown) and task specs with prompts kept in `llm/prompts/*.md` |
| `signals/` | Mention baseline and LLM scorer. LLM tickers only count if the deterministic index also found them. |
| `backtest/` | Event study, calendar-time portfolios, Newey-West / Holm stats, placebos, dev/holdout split |
| `training/` | Distillation: dataset build, MLX LoRA, GGUF export + quantization, student-vs-teacher eval |
| `store.py` | SQLite schema: transcripts, statements, model outputs (audit trail), prices, PTRs |

## Tech stack

Python 3.10+ · llama.cpp / `llama-cpp-python` (GGUF, grammar-constrained decoding) · MLX
(LoRA fine-tuning on Apple Silicon) · SQLite · pypdf · pytest + ruff · GitHub Actions

## Quickstart

```bash
git clone https://github.com/rahulr-1006/congress-trades.git
cd congress-trades
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,llm]"     # core + tests + llama-cpp-python

congress-trades tickers sync                                  # US-listed stock universe
congress-trades hearings backfill --year 2023 --limit 25      # market-relevant committees
congress-trades hearings list
congress-trades mentions CHRG-118hhrg52357                    # which companies came up?
```

```
saved CHRG-118hhrg52357  held 2023-02-07  published 2023-09-06   454 stmts  Financial Services: COMBATTING THE ECONOMIC THREAT FROM CHINA
[  8] Chairman McHenry   {'LRCX': 'LAM RESEARCH'}
[124] Mr. Hill           {'INTC': 'Intel'}
[168] Mr. Foster         {'TSM': 'TSMC'}
[320] Mr. Torres         {'META': 'Facebook'}
```

Data sources are all public: GovInfo content/sitemap endpoints, Nasdaq Trader listings, Yahoo's
public chart endpoint for prices, the Ken French Data Library for factors, and the House Clerk
for PTRs.

Optional extras: `pdf` (pypdf, for `ptr transactions`), `llm` (llama-cpp-python), `audio`
(pywhispercpp, for `hearings listen`), `train` (mlx-lm, macOS only).

### Run the local model

Put any instruct-tuned GGUF in `models/` (e.g. Llama 3.1 8B Instruct Q4_K_M, ~5 GB, ~6 GB RAM):

```bash
congress-trades hearings fetch CHRG-119hhrg64507
congress-trades extract CHRG-119hhrg64507 \
    --model models/llama-3.1-8b-instruct-q4_k_m.gguf \
    --tasks entities sentiment signal
congress-trades latency     # p50/p95 latency and tokens/sec per model and task
```

Example output (Llama 3.1 8B Q4_K_M, fully offline, Dec 2025 House Foreign Affairs
subcommittee hearing):

```
[  1] Mr. Keating  entities  {'companies': ['Nvidia'], 'tickers': ['NVDA'], 'sectors': ['Semiconductors']}
[  1] Mr. Keating  sentiment {'stance': 'hostile', 'score': -0.85, 'target': "Russia and China's hybrid warfare in Europe"}
[  1] Mr. Keating  signal    {'policy_signal': True, 'signal_type': 'regulation', 'direction': 'negative',
                              'affected': ['Nvidia'], 'summary': 'The White House approved the export of
                              advanced Nvidia H200 chips to China ...'}
[  2] Mr. Self     signal    {'policy_signal': False, 'signal_type': 'none', 'direction': 'none',
                              'affected': [], 'summary': 'None, procedural remarks and greetings'}
```

Only statements that mention a listed company go to the model (`--no-prefilter` disables
this). Every output is written to `model_outputs` with its model, task, latency and token
counts, so any signal traces back to the exact statement and model that produced it.

To reuse a model you already have in Ollama, link its blob (it's a GGUF file):

```bash
ollama show llama3.1 --modelfile | grep ^FROM      # prints the blob path
ln -s <that path> models/llama-3.1-8b-instruct-q4_k_m.gguf
```

**Swapping things:** pass a different `--model`, edit `src/congress_trades/llm/prompts/*.md`,
or register a new `TaskSpec` in `llm/tasks.py`. The engine interface is just
`chat(system, user) -> str`, which is how the tests run without weights.

### Same-day signals from hearing audio

GovInfo transcripts lag by months, so `hearings listen` transcribes a recording or a public
live stream with a local Whisper model. It needs ffmpeg, the `audio` extra and a ggml model
such as [`ggml-small.en.bin`](https://huggingface.co/ggerganov/whisper.cpp):

```bash
congress-trades hearings listen <file or stream URL> --asr-model models/ggml-small.en.bin \
    --title "Food additives" --committee "Energy and Commerce" --chamber HOUSE
```

Whisper doesn't identify speakers. These hearings get `LIVE-` IDs and are evaluated only with
`--split live`, so they never mix with the GovInfo dev and holdout samples.

### Companies nobody named

A ban on a sweetener matters to soft-drink makers even if no one says "Coca-Cola". The
`exposure` task asks the model one small question at a time: what is being restricted or
supported, which companies make or use it, and whether each link holds up. A fixed rule then
sets the direction (a tariff, for example, helps domestic producers and hurts buyers):

```bash
congress-trades extract <package_id> --tasks exposure --model models/<file>.gguf
congress-trades validate --scorer exposure --model <file>.gguf
```

A keyword filter picks statements about policy actions on chemicals, batteries or critical
minerals, and each company must match a current listing. The *link* itself is the model's own
knowledge, checked only by asking it again, not against outside data. The stated reason is kept
in the audit log, and `scripts/exposure_review.py` builds a page for marking links by hand.

### Against members' own trades

```bash
congress-trades compare --scorer exposure --model <file>.gguf --window 30
```

This reports how often signals point the way House members traded the same stock (against
shuffled directions), and returns after the hearing, after the trade, and after its disclosure.

### Other commands

```bash
congress-trades hearings sync                    # fetch newly published transcripts
congress-trades hearings speakers <package_id>   # who each speaker is (member / witness)
congress-trades ptr ingest --year 2025           # House PTR filing index
congress-trades ptr transactions --year 2025     # parse trades from e-filed PDFs (needs pypdf)
congress-trades ptr trades --ticker NVDA
congress-trades distill -h                       # label / build / train / export / eval
```

## Validation

```bash
congress-trades validate --scorer baseline --timing published --split dev --placebo 200
congress-trades validate --scorer llm      --timing published --split dev --model <file>.gguf
congress-trades validate --scorer baseline --grid           # Holm-corrected secondary tests
congress-trades validate --scorer baseline --method event   # per-event CAR table
```

The default method (`--method ctp`) builds **calendar-time portfolios**, the approach used in
the congressional-trading literature (Ziobrowski et al.; Eggers & Hainmueller; Belmont et al.):

1. Each signal enters at the first close *after* its decision date and is held for `--hold`
   trading days (default 20).
2. Each day, the long and short legs are equal-weighted across open positions.
3. Each leg is regressed on the Carhart 4 factors. The intercept is the alpha, with Newey-West
   SEs.
4. `--cost-bps` per side (default 10), with alpha reported gross and net.
5. `--placebo N` adds permutation p-values. *Random-date* tests the timing. *Direction-shuffle*
   tests whether the LLM's stance adds anything beyond which companies it picked.

Design choices that keep the numbers honest:

- **Two timing modes.** `held` trades on the hearing date, an upper bound that assumes live
  processing. `published` trades when the transcript appeared on GovInfo, which is what a
  transcript-only system can actually do. 2023 transcripts appeared 1.5 to 18 months after
  the hearing.
- **Knowledge-cutoff split.** Llama 3.1's training data runs through ~Dec 2023, so it may
  "remember" how older stories played out. Hearings up to the cutoff are dev and later ones
  are the holdout.
- **Baseline first.** `baseline` goes long every mentioned company. The LLM has to beat it.
- **Grounding.** LLM tickers only count if the deterministic pre-filter also found that
  company in the statement, which drops hallucinated tickers.
- **One event per hearing × company.** Statement-level directions are netted.
- **Pre-registration.** The primary hypothesis and every later amendment are recorded in
  [docs/BACKTEST_PLAN.md](docs/BACKTEST_PLAN.md).
- **Survivorship is reported.** Delisted companies have no prices, and the report says how many
  events were skipped.

## Results so far

Mention baseline, dev split (625 hearings from 2022–23, 1,582 events, `published` timing,
20-day hold, Carhart 4-factor, net of 10 bps/side, days with ≥ 10 open positions):

```
leg   days  avg pos  alpha/yr net  NW t   mkt beta  sharpe  maxDD  random-date p
long   809     36.4         +7.8%  1.15       1.04    0.79    18%          0.080
```

**No significant edge.** Across the secondary grid (held/published × 1/5/20 days), every
Holm-adjusted p is ≥ 0.89. The ≥ 10-position rule was added after seeing the data, so +7.8% is
an upper bound. The Sharpe ratio was first published as 1.01, which ignored the risk-free rate.
These figures predate the December 2026 company-matching and late-entry fixes, which change the
event counts but not the conclusion. Full tables, caveats and the amendment log are in
[docs/BACKTEST_PLAN.md](docs/BACKTEST_PLAN.md).

### Primary test: LLM stance has no edge

The pre-registered primary test (`llm_v0`, long − short, `published` timing, dev split, net of
10 bps/side) on 2,390 candidate statements, run with two local models:

```
model                events  days  alpha/yr net   NW t  direction-shuffle p  pass
Llama 3.1 8B Q4_K_M     743   187         -6.9%  -0.60                0.525    no
Qwen2.5 14B Q4_K_M      565   101        -28.5%  -1.32                0.900    no
```

The pass bar was alpha > 0, NW t > 2 **and** direction-shuffle p < 0.05. Both models fail. The
shuffle p values show the LLM's bullish/bearish call adds nothing beyond which companies were
mentioned. Because the primary test failed on dev, the holdout was not spent on it. It was used
once, for a pre-registered contrarian test (long the bearish calls, short the bullish ones),
which also failed: -29.1%/yr net, NW t -2.53, direction-shuffle p 0.984. Details:
[docs/BACKTEST_PLAN.md](docs/BACKTEST_PLAN.md#2026-12-05-primary-test-llm_v0-dev-split-fails).

Engineering results recorded in [docs/FINETUNING.md](docs/FINETUNING.md) and the commit log:

- Grammar-constrained decoding took a briefly trained 1B student from 0% to 100% valid JSON on
  the smoke set.
- Pruning unlikely tokens before the grammar sampler cut sampling overhead from 11.8 to 2.5
  ms/token on 30 real statements, with identical outputs.

## Limitations

- **Transcript lag.** Transcripts are published months after hearings, so a real-time version
  needs live audio → text (`hearings listen`, not yet evaluated).
- **Survivorship bias.** The ticker universe is current listings, so delisted names never
  enter.
- **No gold labels yet.** Student models are scored on agreement with the teacher, not
  against hand-labeled ground truth.
- **Short legs have no borrow cost.** Factor data lags 1–2 months, which caps the sample end.

## Roadmap

- [x] Hearing ingestion with speakers, committees, held + publish dates
- [x] Ticker universe, mention pre-filter, price and factor data
- [x] llama.cpp inference with swappable task prompts and an audit log
- [x] Calendar-time backtest with placebos, Holm-corrected grid and cutoff-aware split
- [x] Distillation pipeline: local 14B teacher → LoRA students → GGUF → quantization
- [x] Grammar-constrained decoding and per-call prefill/decode/sampling profiling
- [x] House PTR filings and transaction parsing
- [x] Full teacher run (Qwen2.5-14B, 2,390 dev statements, 0 invalid outputs)
- [x] Pre-registered primary backtest (Llama 3.1 8B + Qwen2.5 14B): no edge
- [ ] Student/quantization matrix (accuracy vs. latency vs. memory)
- [ ] Hand-labeled gold set for extraction accuracy
- [x] Live hearing audio → text with whisper.cpp
- [x] Indirect exposure task: policy action → product → companies nobody named
- [x] Cross-reference hearing signals with members' own PTR trades (`compare`)
- [x] Pre-registered contrarian holdout test: failed
- [ ] Pre-register the exposure test on hearings held after registration, then run it
- [ ] Verify exposure links against company filings (10-K text)
- [ ] Senate trade disclosures

## Development

```bash
pip install -e ".[dev]"
ruff check .
pytest -q          # no network and no model weights needed
```

Scope and compliance notes: [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) ·
[docs/COMPLIANCE.md](docs/COMPLIANCE.md)

## License

MIT. For research and educational purposes only. Not investment advice.
