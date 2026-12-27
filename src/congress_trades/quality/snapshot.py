"""What changed since the last accepted copy of the data?

Most corruptions leave rows that look fine on their own: a swapped buy and sell, a lost page, a
renumbered hearing. They only show up next to an earlier copy. New rows are fine. Changed or
missing ones are not, and must be explained before the new snapshot is accepted.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections import defaultdict

from .checks import TABLES

# table -> columns that identify a group. Rows inside a stored group never change on their own.
GROUPS = {"statements": ("package_id",), "ptr_transactions": ("doc_id",),
          "model_outputs": ("id",), "hearings": ("package_id",), "filings": ("doc_id",),
          "participants": ("package_id",)}
PRICE_STEP = 5  # keep every 5th price
PRICE_TOLERANCE = 0.002


def take(conn: sqlite3.Connection) -> dict:
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    groups = {}
    for table, key in GROUPS.items():
        cols = TABLES[table][0].split()
        order = TABLES[table][1]
        digests: dict[str, hashlib._Hash] = defaultdict(hashlib.sha256)
        for row in conn.execute(f"SELECT {', '.join(key)}, {', '.join(cols)} FROM {table} "
                                f"ORDER BY {order}"):
            digests[str(row[0])].update(repr(tuple(row)).encode())
        groups[table] = {k: d.hexdigest()[:16] for k, d in digests.items()}
    prices: dict[str, dict[str, float]] = defaultdict(dict)
    for i, (s, d, p) in enumerate(conn.execute(
            "SELECT symbol, day, adj_close FROM prices WHERE typeof(adj_close) = 'real' AND "
            "adj_close > 0 ORDER BY symbol, day")):
        if i % PRICE_STEP == 0 or not prices[s]:
            prices[s][d] = p
    return {"counts": counts, "groups": groups, "prices": prices}


def compare(old: dict, conn: sqlite3.Connection) -> list[str]:
    """STOP. Rows that shrank, vanished or changed since ``old`` was taken."""
    new, out = take(conn), []
    out += [f"{t}: {n} rows before, {new['counts'].get(t, 0)} now"
            for t, n in old["counts"].items() if new["counts"].get(t, 0) < n]
    for table, before in old["groups"].items():
        now = new["groups"][table]
        for k, digest in before.items():
            if now.get(k) != digest:
                out.append(f"{table}: {k} {'changed' if k in now else 'is gone'}")
    for s, before in old["prices"].items():
        now = dict(conn.execute("SELECT day, adj_close FROM prices WHERE symbol = ? AND "
                                "typeof(adj_close) = 'real' AND adj_close > 0", (s,)))
        if gone := [d for d in before if d not in now]:
            out.append(f"prices: {s} lost {gone[0]}")
            continue
        # A later dividend or split rescales the whole history by one factor, which is fine.
        ratios = [now[d] / p for d, p in before.items()]
        if max(ratios) / min(ratios) - 1 > PRICE_TOLERANCE:
            out.append(f"prices: {s} history changed shape")
    return out
