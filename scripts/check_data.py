"""Check the stored data before using it. Reads only; exits 1 if any STOP check fails.

    python scripts/check_data.py --db data/audit.db
    python scripts/check_data.py --db data/audit.db --events            # + late entries (slow)
    python scripts/check_data.py --db data/audit.db --save-snapshot runs/snap.json
    python scripts/check_data.py --db data/audit.db --snapshot runs/snap.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from congress_trades.market.tickers import Listing, MentionIndex, speaker_surnames  # noqa: E402
from congress_trades.quality import checks, snapshot  # noqa: E402

_index: MentionIndex
_db: str


def _open(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _start(path: str) -> None:
    global _index, _db
    _db = path
    _index = MentionIndex(Listing(*r) for r in _open(path).execute(
        "SELECT symbol, name, exchange FROM tickers ORDER BY rowid"))


def _mentions(hearing: tuple[str, str]) -> list[tuple[str, str]]:
    pid, day = hearing
    rows = _open(_db).execute("SELECT speaker, text FROM statements WHERE package_id = ?",
                              (pid,)).fetchall()
    names = speaker_surnames({r[0] for r in rows})
    return [(t, day) for t in sorted({t for _, text in rows for t in _index.find(text, names)})]


def mention_events(path: str, timing: str, before: str) -> list[tuple[str, str]]:
    """One (ticker, decision date) per hearing and company, as scoring.mention_baseline does."""
    hearings = _open(path).execute(
        f"SELECT package_id, {timing}_on FROM hearings WHERE held_on <= ? ORDER BY 1",
        (before,)).fetchall()
    with ProcessPoolExecutor(4, initializer=_start, initargs=(path,)) as pool:
        return [e for evs in pool.map(_mentions, hearings, chunksize=8) for e in evs]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True)
    p.add_argument("--events", action="store_true", help="also check backtest entry dates")
    p.add_argument("--timing", choices=["held", "published"], default="published")
    p.add_argument("--before", default="2023-12-31", help="only events from hearings held by then")
    p.add_argument("--snapshot", type=Path, help="compare with an earlier snapshot")
    p.add_argument("--save-snapshot", type=Path)
    p.add_argument("--show", type=int, default=3, help="examples per check")
    args = p.parse_args()
    conn = _open(args.db)

    if broken := checks.CHECKS["schema"].run(conn):
        print("STOP  schema\n" + "\n".join(f"       - {line}" for line in broken))
        return 1  # nothing else can be checked
    results = [(c.severity, name, c.why, c.run(conn)) for name, c in checks.CHECKS.items()]
    results.append((checks.STOP, "golden_records", "Stored rows differ from their source document.",
                    checks.golden_records(conn)))
    if args.events:
        events = mention_events(args.db, args.timing, args.before)
        results.append((checks.STOP, "late_entries", "The backtest would buy these before they "
                        "were listed.", checks.late_entries(conn, events)))
    if args.snapshot:
        old = json.loads(args.snapshot.read_text())
        results.append((checks.STOP, "snapshot", "Rows changed or vanished since the snapshot.",
                        snapshot.compare(old, conn)))
    failed = 0
    for severity, name, why, found in results:
        print(f"{'ok' if not found else severity:<5}{name:<22}{len(found) or ''}")
        if found:
            failed += severity == checks.STOP
            print(f"       {why}")
            for line in found[: args.show]:
                print(f"       - {line}")
    print(f"\n{failed} checks would stop a run." if failed else "\nNothing stops a run.")
    if args.save_snapshot:
        args.save_snapshot.write_text(json.dumps(snapshot.take(conn)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
