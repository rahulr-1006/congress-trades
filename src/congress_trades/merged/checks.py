"""Join tests run on every build (docs/DATASET_DESIGN.md, "Join tests"). Any problem stops it."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def accounting(conn) -> list[str]:
    return [f"{j}: {n} rows counted, {total} in" for j, n, total in conn.execute(
        "SELECT join_name, SUM(rows), MIN(rows_in) FROM join_log GROUP BY build_id, join_name "
        "HAVING SUM(rows) <> MIN(rows_in)")]


# Reasons whose rows are deliberately not written. Every other reason writes one row each, so an
# unmatched trade, say, is still in ``trade`` with no company.
_DROPPED = {"no_filing", "no_hearing", "no_statement"}  # the parent row is missing
NOT_WRITTEN = {
    "mention_to_company": {"blocked_word", "conflict", "unlisted", "no_listing",
                           "same_company_twice"},
    "price_to_company": {"conflict", "unlisted", "bad_price"},
    "exposure_name_to_company": {"unresolved", "opposite_directions", "same_company_twice",
                                 "unlisted_at_run"},
}


def fan_out(conn) -> list[str]:
    """Rows in the built table against rows that should have been written: lost or added."""
    out, expected = [], {}
    for join, reason, rows, rows_in, rows_out in conn.execute(
            "SELECT join_name, reason, rows, rows_in, rows_out FROM join_log"):
        expected.setdefault(join, [rows_in, rows_out])
        if reason in _DROPPED | NOT_WRITTEN.get(join, set()):
            expected[join][0] -= rows
    for join, (want, got) in expected.items():
        if want != got:
            out.append(f"{join}: {got} rows written, {want} expected")
    return out


def orphans(conn) -> list[str]:
    return [f"{t} row {rowid}: no {parent}" for t, rowid, parent, _ in
            conn.execute("PRAGMA foreign_key_check")]


def dates(conn) -> list[str]:
    out = []
    for table in ("attendance", "hearing", "turn", "mention", "trade", "price", "model_answer",
                  "company_link"):
        n = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE public_on < happened_on").fetchone()[0]
        out += [f"{table}: {n} rows public before they happened"] if n else []
    for table in ("turn", "mention", "model_answer"):
        n = conn.execute(f"SELECT COUNT(*) FROM {table} c JOIN hearing h USING (package_id) "
                         "WHERE c.public_on < h.public_on").fetchone()[0]
        out += [f"{table}: {n} rows public before their hearing"] if n else []
    return out


def _shares(conn) -> dict[str, float]:
    return {j: s for j, s in conn.execute(
        "SELECT join_name, 1.0 * SUM(CASE WHEN reason = 'matched' THEN rows ELSE 0 END) / "
        "MIN(rows_in) FROM join_log WHERE rows_in > 0 GROUP BY 1")}


def silent_fall(conn, accepted: Path) -> list[str]:
    old = sqlite3.connect(f"file:{accepted}?mode=ro", uri=True)
    now = _shares(conn)
    return [f"{j}: matched {now.get(j, 0):.2%}, was {s:.2%}"
            for j, s in _shares(old).items() if now.get(j, 0) < s - 1e-9]


def stable_ids(conn, accepted: Path) -> list[str]:
    old = sqlite3.connect(f"file:{accepted}?mode=ro", uri=True)
    have = {r[0] for r in conn.execute("SELECT company_id FROM company")}
    return [f"{c} is gone" for c, in old.execute("SELECT company_id FROM company")
            if c not in have]


def run(conn: sqlite3.Connection, accepted: Path | None = None) -> dict[str, list[str]]:
    found = {f.__name__: f(conn) for f in (accounting, fan_out, orphans, dates)}
    if accepted:
        found |= {f.__name__: f(conn, accepted) for f in (silent_fall, stable_ids)}
    return {k: v for k, v in found.items() if v}
