# Next steps (2026-12-27)

What is decided, what is open, and in what order. Longer-term ideas are in [BACKLOG.md](BACKLOG.md).

## Exposure task: where it stands

Qwen2.5 14B's answers on 100 statements from 2022-23 hearings are being labeled by hand. A separate
Opus 5.6 also reviewed all 100 without seeing the project, the hand labels or Qwen's reasons
(`scripts/blind_review.py`). No prices were used.

| Qwen's answers, judged by Opus | Right |
| --- | --- |
| Policy action it reported | 61 of 67 |
| Company link | 114 of 127 sure answers |
| Up/down call | 104 of 111 sure answers |
| "Nobody is affected" | 12 of 33 |

Opus rejected all 47 planted wrong companies. This is a first impression, not a result: only 7 statements
have hand labels so far, Opus may share blind spots with Qwen, and its instructions didn't say that the
action must be the U.S. government's.

## In order

1. Label by hand up to about statement 30, in page order, without looking at the blind review. Then compare.
2. Count a policy only when the speaker discusses a specific rule, bill, tax credit or ban (decided
   2026-12-27). A passing mention, such as "the 2032 EV mandate" with no details, is no action.
3. Rewrite the `exposure_action` prompt to miss fewer actions, and test it on statements outside these 100.
4. Choose between the chemical lookup and fine-tuning only if errors remain. These 100 are never training data.

## Also open

- **Lobbying-filings test** (`research-backlog`): needs every policy action labeled. Two rules were tightened on
  2026-12-27, before any search: at least one real match is required, and each product and company pair counts once.
- **Joined dataset** (`src/congress_trades/merged/`): reviewed, but tested on made-up data only. Needs a run on a
  copy of the real data.
- **House trades** (PR #5): ready to merge. Filings already stored keep the old parser's rows until re-read.
- **Company list:** still needs a refresh, with the old list kept.
- **Not now:** scanned House filings, Senate trades, SEC delisting dates.
