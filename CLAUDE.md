# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Trading signals from U.S. congressional hearing transcripts. A local LLM (llama.cpp, GGUF)
extracts companies, stance, and policy signals per statement; signals are validated with an
event study against SPY. Python 3.10+, stdlib-only core (no runtime deps; HTTP via `urllib`).
Optional extras add heavy or platform-specific pieces; import them lazily, inside the
function that needs them.

## Commands

```bash
pip install -e ".[dev]"          # core + pytest/ruff/pypdf (what CI installs)
pip install -e ".[pdf]"          # + pypdf, needed for `ptr transactions`
pip install -e ".[dev,llm]"      # + llama-cpp-python, needed for extract/distill
pip install -e ".[audio]"        # + pywhispercpp (and ffmpeg), needed for `hearings listen`
pip install -e ".[train]"        # + mlx-lm (macOS only), needed for distill train/export

ruff check .                     # lint (line length 100, rules E,F,I,B,UP)
pytest -q                        # full suite; CI runs ruff + pytest on 3.10 and 3.12
pytest tests/test_scoring.py -q                  # one file
pytest tests/test_scoring.py::test_name -q       # one test

congress-trades -h               # CLI entry point: src/congress_trades/cli.py
```

Tests need no network and no model weights: LLM tests use a `FakeModel` with a
`chat(system, user, *, max_tokens, schema)` method, and ingestion tests parse files in
`tests/fixtures/`. Keep it that way.

## Architecture

Data flows one direction, with SQLite (`data/congress.db`, via `store.py`) as the hub between
every stage:

```
ingest/ (GovInfo hearings, House PTRs) ──► store ──► market/tickers.MentionIndex (pre-filter)
   ──► llm/ (run_task per statement × task) ──► store.model_outputs
   ──► signals/scoring (outputs → Events) ──► backtest/event_study (CARs vs. benchmark)
```

`cli.py` is the orchestrator: each subcommand wires store + modules together. Modules don't
call each other's I/O; they take plain data (`models.py` dataclasses) and return plain data.

Cross-file concepts that aren't obvious from any single file:

- **Engine vs. tasks.** `llm/engine.py` only knows `chat(system, user, schema)`. Task
  definitions live in `llm/tasks.py` (`TASKS` registry of `TaskSpec`) plus prompt files in
  `llm/prompts/*.md` (shipped as package data). Adding a task = new prompt file + `TaskSpec`;
  any new output field must also be added to `_FIELDS`, which drives the JSON schema that
  llama.cpp compiles to a GBNF grammar.
- **`combined` task.** One call producing all three tasks' fields; used for distillation.
  `split_combined()` converts it back to `entities`/`sentiment`/`signal` shape so scoring and
  eval treat both the same.
- **Grounding.** The deterministic `MentionIndex.find()` is the source of truth for which
  tickers a statement mentions. LLM tickers only count if the index also found them
  (`scoring.llm_v0`, `dataset.clean_label`). It is also the pre-filter that decides which
  statements are sent to the model at all (~2% of statements).
- **Exposure is grounded differently.** The `exposure` task finds companies nobody named, so the
  index can't ground it. `NameResolver` only proves the company is listed, not that the link is
  real. Don't change `clean_name` for it: `MentionIndex` and the pre-registered tests use it.
- **Live hearings** (`LIVE-` IDs, from `ingest/audio.py`) are kept out of dev and holdout.
- **Audit log.** Every model call goes through `store.log_output(...)` with latency and token
  usage (`engine.last_usage`). `store.has_output()` makes `extract` and `distill label`
  resumable; don't bypass it.
- **No lookahead.** Two splits, for different purposes:
  - `backtest/splits.py`: dev/holdout at `MODEL_KNOWLEDGE_CUTOFF` (2023-12-31), because the
    model may already know how older stories ended. Only use the holdout for final
    evaluation, never for tuning.
  - `training/dataset.py`: train/valid by hash of `package_id`, so no hearing appears in both.
  Event timing is `held` (hearing date, upper bound) or `published` (GovInfo publish date,
  what a transcript-only system can trade on). Returns are measured from the first close
  *after* the decision date.
- **Polite HTTP.** All network access goes through `http.get` (per-host throttle, retry with
  backoff, custom User-Agent), except audio streams, which ffmpeg opens. No API keys anywhere.

## Local-only paths

`data/`, `models/`, `runs/`, `tools/`, and `*.gguf` are gitignored and can be large (SQLite
DB, multi-GB weights). Don't read or search them. `scripts/setup_convert.sh` sets up the
llama.cpp GGUF converter used by `distill export`. See `docs/FINETUNING.md` for the
distillation pipeline and `docs/REQUIREMENTS.md` / `docs/COMPLIANCE.md` for scope.

## Parallel agents

Modules have clean boundaries, so parallel sessions (one git worktree each) should each own
one area and run only their own tests:

| Area | Owns | Tests |
| --- | --- | --- |
| ingest | `ingest/`, `http.py`, `store.py` | `test_hearings`, `test_people`, `test_backfill`, `test_house_ptr`, `test_ptr_transactions`, `test_http`, `test_store_and_analysis`, `test_audio` |
| llm | `llm/`, `training/` | `test_llm_tasks`, `test_training` |
| backtest | `backtest/`, `signals/`, `market/` | `test_event_study`, `test_metrics`, `test_scoring`, `test_market`, `test_exposure`, `test_member_trades` |

`models.py` and `cli.py` are shared and cause merge conflicts. Only one session should edit
them at a time.
