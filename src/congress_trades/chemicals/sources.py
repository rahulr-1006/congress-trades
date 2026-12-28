"""Parsers for the public datasets that tie a company to a chemical or mineral.

- EPA Toxics Release Inventory (TRI): facilities that manufacture, process or otherwise use a
  listed chemical above a threshold. A TRI row does NOT mean the company sells the chemical.
- EPA Chemical Data Reporting (CDR): companies that manufacture or import a chemical (every four
  years). Says who makes it, but companies can withhold names as confidential (CBI).
- USGS "Mines, smelters, refineries, and recycling facilities in the United States"
  (doi:10.5066/P1BUPUAM): mineral facilities with operator and equity owners. This is the
  source for lithium, rare earths and other critical minerals.

Parsers take bytes/text and return plain ``Link`` rows; only the ``fetch_*`` functions use HTTP.
"""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass

from .. import http

TRI_URL = "https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/{year}_US/csv"
CDR_URL = "https://www.epa.gov/system/files/other-files/2026-04/2024-cdr-public-csv-data.zip"
USGS_ITEM_URL = "https://www.sciencebase.gov/catalog/item/6a3edaf71ba49b7c2e263528?format=json"

_BLANK = {"", "NA", "N/A", "NONE"}


@dataclass(frozen=True)
class Link:
    """One reported tie between a company and a substance at a facility."""

    source: str  # "tri" | "cdr" | "usgs"
    year: int  # reporting year (CDR: principal year; USGS: publication year)
    substance: str
    cas: str
    role: str  # tri: "reports"/"waste site"; cdr: "manufacture"/"import"/...; usgs: site type
    status: str  # usgs only: "Assumed active", "In development", ...
    relation: str  # "parent" | "facility" (no parent reported) | "owner" | "operator"
    company: str  # best company name; "" when withheld
    alt_company: str  # the other parent level (e.g. foreign parent), if different
    facility: str
    facility_id: str
    state: str
    share: float | None = None  # usgs equity share, percent


def _clean(value: str | None) -> str:
    v = " ".join((value or "").split())
    return "" if v.upper() in _BLANK else v


# --- EPA TRI -----------------------------------------------------------------------------


def fetch_tri(year: int) -> bytes:
    return http.get(TRI_URL.format(year=year), timeout=300)


def parse_tri(payload: bytes) -> Iterator[Link]:
    """TRI "basic" CSV. Headers are numbered ("37. CHEMICAL"); numbers shift between years."""
    reader = csv.reader(io.StringIO(payload.decode("utf-8", errors="replace"), newline=""))
    col = {re.sub(r"^\d+\.\s*", "", h.lstrip("\ufeff")): i for i, h in enumerate(next(reader))}
    for row in reader:
        if len(row) != len(col):
            continue
        parent = _clean(row[col["STANDARD PARENT CO NAME"]]) or _clean(row[col["PARENT CO NAME"]])
        foreign = _clean(row[col["STANDARD FOREIGN PARENT CO NAME"]])
        facility = _clean(row[col["FACILITY NAME"]])
        yield Link(
            source="tri",
            year=int(row[col["YEAR"]]),
            substance=_clean(row[col["CHEMICAL"]]),
            cas=_clean(row[col["CAS#"]]),
            # Landfills report what they bury; that says nothing about who uses the chemical.
            role="waste site" if row[col["INDUSTRY SECTOR"]] == "Hazardous Waste" else "reports",
            status="",
            relation="parent" if parent else "facility",
            company=parent or facility,
            alt_company=foreign if foreign != parent else "",
            facility=facility,
            facility_id=row[col["TRIFD"]],
            state=row[col["ST"]],
        )


# --- EPA CDR -----------------------------------------------------------------------------


def fetch_cdr() -> bytes:
    return http.get(CDR_URL, timeout=300)


def parse_cdr(payload: bytes, year: int = 2023) -> Iterator[Link]:
    """CDR "Manufacture-Import" table from the public CSV zip."""
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        name = next(n for n in zf.namelist() if "manufacture-import" in n.lower())
        text = zf.read(name).decode("cp1252", errors="replace")
    text = text.removeprefix("\u00ef\u00bb\u00bf")  # UTF-8 byte-order mark read as cp1252
    for r in csv.DictReader(io.StringIO(text, newline="")):
        parent = _clean(r["STANDARDIZED PARENT COMPANY NAME"])
        domestic = _clean(r["DOMESTIC PARENT COMPANY NAME"])
        cbi = "CBI" in (parent, domestic)
        company = "" if cbi else parent or domestic
        site = _clean(r["SITE NAME"])
        yield Link(
            source="cdr",
            year=year,
            substance=_clean(r["CHEMICAL NAME"]),
            cas=_clean(r["CHEMICAL ID"]),
            role={"CBI": "withheld", "": "not reported"}.get(r["ACTIVITY"], r["ACTIVITY"].lower()),
            status="",
            relation="parent",
            company=company,
            alt_company=domestic if company and domestic != parent else "",
            facility="" if site == "CBI" else site,
            facility_id=_clean(r["EPA FACILITY REGISTRY ID"]),
            state=_clean(r["SITE STATE"]),
        )


# --- USGS mineral facilities -------------------------------------------------------------


def fetch_usgs() -> bytes:
    item = json.loads(http.get(USGS_ITEM_URL, timeout=60))
    url = next(f["url"] for f in item["files"] if f["name"].endswith(".xlsx"))
    return http.get(url, timeout=120)


def read_xlsx(payload: bytes, sheet: str = "xl/worksheets/sheet1.xml") -> list[list[str]]:
    """Minimal stdlib .xlsx reader: cell values as text, gaps as ""."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        shared = [
            "".join(t.text or "" for t in si.iter(f"{ns}t"))
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml"))
        ]
        root = ET.fromstring(zf.read(sheet))
    out = []
    for row in root.iter(f"{ns}row"):
        cells: dict[int, str] = {}
        for c in row.iter(f"{ns}c"):
            v = c.find(f"{ns}v")
            if v is None or v.text is None:
                continue
            idx = 0
            for ch in re.match(r"[A-Z]+", c.attrib["r"])[0]:
                idx = idx * 26 + ord(ch) - 64
            cells[idx - 1] = shared[int(v.text)] if c.attrib.get("t") == "s" else v.text
        out.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
    return out


def parse_usgs(payload: bytes) -> Iterator[Link]:
    """One row per (facility, commodity, equity owner), plus the operator if it isn't an owner."""
    rows = read_xlsx(payload)
    header = [h.strip() for h in rows[0]]
    for raw in rows[1:]:
        r = dict(zip(header, raw + [""] * (len(header) - len(raw)), strict=False))
        substance = _clean(r["Level 2 (Commodity)"])
        if not substance:
            continue
        base = {
            "source": "usgs",
            "year": int(r["Published Year"]),
            "substance": substance,
            "cas": "",
            "role": (_clean(r["Level 3 (Type)"]) or _clean(r["Feature Type"])).lower(),
            "status": _clean(r["Facility Status"]),
            "alt_company": "",
            "facility": _clean(r["Facility Name"]),
            "facility_id": r["USGS Facility ID"],
            "state": _clean(r["First-Level Administrative Division name"]),
        }
        owners = set()
        for i in range(1, 10):
            owner = _clean(r[f"Equity Owner {i}"])
            if not owner:
                continue
            owners.add(owner)
            try:
                share = float(r[f"Share of Equity Owner {i}"])
            except ValueError:
                share = None
            yield Link(**base, relation="owner", company=owner, share=share)
        operator = _clean(r["Major Operating Company"])
        if operator and operator not in owners:
            yield Link(**base, relation="operator", company=operator)


# --- Critical minerals -------------------------------------------------------------------

RARE_EARTHS = (
    "cerium", "dysprosium", "erbium", "europium", "gadolinium", "holmium", "lanthanum",
    "lutetium", "neodymium", "praseodymium", "samarium", "scandium", "terbium", "thulium",
    "ytterbium", "yttrium",
)
# Final 2025 List of Critical Minerals, 90 FR 2025-19813 (Nov 7, 2025): 60 minerals. The value is
# a regex for substance names; None means the mineral's own name is specific enough.
CRITICAL_MINERALS: dict[str, str | None] = {
    **dict.fromkeys(RARE_EARTHS),
    "aluminum": r"alumin(?:um|a|ate)|bauxite", "antimony": None, "arsenic": r"arsen\w+",
    # Barite is barium sulfate, which TRI's barium category leaves out.
    "barite": r"barite|(?<!except for )barium sulfate|sulfuric acid, barium salt",
    "beryllium": None, "bismuth": None,
    "boron": r"boron|\w*borate|boric|borax", "cesium": None,
    "chromium": r"chromium|chrom(?:ite|ate)",
    "cobalt": None, "copper": None, "fluorspar": r"fluorspar|calcium fluoride", "gallium": None,
    "germanium": None, "graphite": None, "hafnium": None, "indium": None, "iridium": None,
    "lead": None, "lithium": None, "magnesium": None, "manganese": None,
    "metallurgical coal": r"metallurgical coal|(?<!petroleum )coke(?! \(petroleum)",
    "nickel": None, "niobium": None,
    "palladium": None, "phosphate": r"phosphate rock|^phosphate$", "platinum": None,
    "potash": r"potash|potassium chloride", "rhenium": None, "rhodium": None, "rubidium": None,
    "ruthenium": None, "silicon": None, "silver": None, "tantalum": None, "tellurium": None,
    "tin": None, "titanium": None, "tungsten": None, "uranium": None, "vanadium": None,
    "zinc": None, "zirconium": None,
}
_MINERAL_RE = {
    m: re.compile(rf"\b(?:{pattern or m})\b", re.I) for m, pattern in CRITICAL_MINERALS.items()
}
_ANY_RARE_EARTH = re.compile(r"\brare[ -]earths?\b", re.I)


def minerals_in(substance: str) -> set[str]:
    """Critical minerals named in a substance: 'Cerium oxide (CeO2)' -> {cerium, rare earths}."""
    found = {m for m, rx in _MINERAL_RE.items() if rx.search(substance)}
    if found & set(RARE_EARTHS) or _ANY_RARE_EARTH.search(substance):
        found.add("rare earths")
    return found
