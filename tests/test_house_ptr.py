import io
import zipfile
from datetime import date

from congress_trades import http
from congress_trades.ingest.house_ptr import download_index, parse_ptrs


def test_parse_keeps_only_valid_ptrs(sample_xml):
    filings = list(parse_ptrs(sample_xml))
    assert [f.doc_id for f in filings] == ["20026001", "20026002", "20026003"]


def test_parse_fields(sample_xml):
    f = next(parse_ptrs(sample_xml))
    assert f.name == "Jane Doe"
    assert f.state == "CA"
    assert f.filing_date == date(2025, 3, 14)
    assert f.pdf_url.endswith("/ptr-pdfs/2025/20026001.pdf")


def test_download_index_goes_through_polite_http(sample_xml, monkeypatch):
    # The Clerk ships the index as a zip alongside a .txt copy; only the XML is wanted.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("2025FD.txt", "ignored")
        zf.writestr("2025FD.xml", sample_xml)
    urls = []

    def fake_get(url, **kwargs):
        urls.append(url)
        return buf.getvalue()

    monkeypatch.setattr(http, "get", fake_get)
    assert download_index(2025) == sample_xml
    assert urls == ["https://disclosures-clerk.house.gov/public_disc/financial-pdfs/2025FD.zip"]
