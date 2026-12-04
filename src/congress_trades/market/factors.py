"""Daily Fama-French 3 factors + momentum (Carhart 4-factor) from the Ken French Data Library.

Free, keyless, and the standard risk model in the congressional-trading literature. Values
are published in percent; they are converted to decimal returns here. The library is
rebuilt monthly from CRSP and trails the present by 1-2 months, so callers must clip their
sample to ``max(factors)``.

The raw zips are cached on disk (not in SQLite) and re-downloaded once they are older than
``max_age_days``.
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .. import http

BASE = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
FF3_ZIP = "F-F_Research_Data_Factors_daily_CSV.zip"
MOM_ZIP = "F-F_Momentum_Factor_daily_CSV.zip"
_MISSING = {-99.99, -999.0}


@dataclass(frozen=True)
class Factors:
    mkt_rf: float
    smb: float
    hml: float
    mom: float
    rf: float

    def loadings(self) -> list[float]:
        """Regressor row for the Carhart model (rf is not a regressor)."""
        return [self.mkt_rf, self.smb, self.hml, self.mom]


def parse_factor_csv(text: str) -> dict[date, dict[str, float]]:
    """Parse one Ken French CSV into ``{day: {column: decimal return}}``.

    The files wrap the data in free-text preamble and a copyright trailer. Data rows are the
    ones whose first field is an 8-digit YYYYMMDD date; the header is the row starting with
    an empty first field.
    """
    out: dict[date, dict[str, float]] = {}
    cols: list[str] = []
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        first = row[0].strip()
        if first == "" and len(row) > 1:
            cols = [c.strip() for c in row[1:]]
        elif cols and len(first) == 8 and first.isdigit():
            vals = [float(v) for v in row[1 : len(cols) + 1]]
            if any(v in _MISSING for v in vals):
                continue
            day = date(int(first[:4]), int(first[4:6]), int(first[6:]))
            out[day] = {c: v / 100 for c, v in zip(cols, vals, strict=True)}
    return out


def _read_zip(blob: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return zf.read(zf.namelist()[0]).decode("latin-1")


def combine(ff3: dict[date, dict[str, float]], mom: dict[date, dict[str, float]]
            ) -> dict[date, Factors]:
    """Join the two files on date; days missing from either are dropped."""
    return {
        d: Factors(f["Mkt-RF"], f["SMB"], f["HML"], mom[d]["Mom"], f["RF"])
        for d, f in ff3.items() if d in mom
    }


def _cached(cache_dir: Path, name: str, max_age_days: float) -> bytes:
    path = cache_dir / name
    fresh = path.exists() and time.time() - path.stat().st_mtime < max_age_days * 86400
    if not fresh:
        cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(http.get(BASE + name, min_interval=1.0))
    return path.read_bytes()


def load_factors(cache_dir: Path, max_age_days: float = 30) -> dict[date, Factors]:
    ff3 = parse_factor_csv(_read_zip(_cached(cache_dir, FF3_ZIP, max_age_days)))
    mom = parse_factor_csv(_read_zip(_cached(cache_dir, MOM_ZIP, max_age_days)))
    return combine(ff3, mom)
