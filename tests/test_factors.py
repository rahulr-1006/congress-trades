import io
import zipfile
from datetime import date
from pathlib import Path

import pytest

from congress_trades.market import factors
from congress_trades.market.factors import Factors, combine, parse_factor_csv

FIX = Path(__file__).parent / "fixtures"
FF3 = (FIX / "ff3_daily_sample.csv").read_text()
MOM = (FIX / "mom_daily_sample.csv").read_text()


def test_parse_skips_preamble_trailer_and_missing_values():
    ff3 = parse_factor_csv(FF3)
    assert sorted(ff3) == [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
    assert ff3[date(2024, 1, 2)] == pytest.approx(
        {"Mkt-RF": -0.0071, "SMB": 0.0085, "HML": 0.0115, "RF": 0.0002})


def test_parse_handles_crlf_line_endings():
    assert parse_factor_csv(MOM.replace("\n", "\r\n")) == parse_factor_csv(MOM)


def test_combine_keeps_only_days_in_both_files():
    f = combine(parse_factor_csv(FF3), parse_factor_csv(MOM))
    assert sorted(f) == [date(2024, 1, 2), date(2024, 1, 3)]  # 01-04 lacks Mom, 01-05 missing
    assert f[date(2024, 1, 2)].loadings() == pytest.approx([-0.0071, 0.0085, 0.0115, -0.0131])
    assert f[date(2024, 1, 2)].rf == pytest.approx(0.0002)


def _zip(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, text)
    return buf.getvalue()


def test_load_factors_uses_disk_cache_without_network(tmp_path, monkeypatch):
    (tmp_path / factors.FF3_ZIP).write_bytes(_zip("ff3.csv", FF3))
    (tmp_path / factors.MOM_ZIP).write_bytes(_zip("mom.csv", MOM))
    monkeypatch.setattr(factors.http, "get", lambda *a, **k: pytest.fail("network used"))
    f = factors.load_factors(tmp_path)
    assert isinstance(f[date(2024, 1, 3)], Factors)
