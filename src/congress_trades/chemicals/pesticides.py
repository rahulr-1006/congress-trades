"""EPA pesticide registrations (PPIS): active ingredient -> product -> registrant -> ticker.

PPIS is EPA's Pesticide Product Information System, fixed-width text refreshed every Tuesday:
https://www.epa.gov/ingredients-used-pesticide-products/ppis-download-product-information-data

A registrant holds the U.S. license for a product. That does NOT show that it makes the active
ingredient, still sells the product, or earns much from it, so registrations stay in their own
table and never mix with the ``Link`` rows (makers, users, mines).

Registrant names are today's names for an EPA company number, even on products cancelled decades
ago: number 524 now reads "Bayer CropScience" but was Monsanto. Not safe for backtests.
"""

from __future__ import annotations

import csv
import io
import random
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .. import http
from .match import TickerMatcher

URL = "https://www3.epa.gov/pesticides/PPISdata/{name}.zip"
FILES = ("product", "formula", "company", "chemname", "chemcas", "prodtype", "typename",
         "ctreason", "prodxfer")

# Product types aimed at germs, slime and fouling. A product with only these types is a
# disinfectant, pool chemical or preservative: legally a pesticide, but not what a hearing on
# "pesticides" is about, so the general word leaves them out.
_ANTIMICROBIAL_RE = re.compile(
    r"ANTIMICROBIAL|BACTERIO|MICROBI(?:CIDE|STAT)|DISINFECT|SANITIZ|STERILIZER|SPORICIDE|"
    r"TUBERCULOCIDE|VIRUCIDE|SLIM[AI]CIDE|ANTIFOUL|WATER PURIFIER|FUNGISTAT|ALG(?:AE|A|I)CIDE|"
    r"MEDICAL WASTE|INDUSTRIAL CHEMICAL|BIOCIDE"
)
_ALL_WORDS = {"pesticide", "agrochemical", "crop protection", "crop protection chemical",
              "agricultural chemical"}
_SYNONYMS = {"weedkiller": "herbicide", "weed killer": "herbicide", "rat poison": "rodenticide"}
# Name types that are chemistry rather than something a person would say. Leaving them out keeps
# "2,4-D" from matching every "2,4-dichloro..." compound.
_SYSTEMATIC = {"Other Systematic", "IUPAC", "FCH"}
_PARENT_RE = re.compile(
    r"\b(?:subsidiary|division|div|unit)\.? of (?:the )?(.+?)\.?\)?$", re.I
)
_TRAILER_RE = re.compile(r"[\s,]*(?:\bC/O\b|\bD/B/A\b|,\s*AN? .*\bOF\b).*$", re.I)


@dataclass(frozen=True)
class Ingredient:
    code: str  # EPA "PC code"
    name: str
    synonyms: tuple[str, ...]  # common and trade names
    cas: tuple[str, ...]


@dataclass(frozen=True)
class Registration:
    """One federal (FIFRA section 3) product registration."""

    reg_no: str  # "524-475": company number, product number
    product: str
    registrant: str
    registrant_note: str  # second name line: "D/B/A ...", "A SUBSIDIARY OF ..."
    status: str  # "registered" | "cancelled"
    approved: str  # ISO date
    cancelled: str  # ISO date, "" while registered
    reason: str  # why cancelled, when EPA says
    restricted: bool  # restricted use: certified applicators only
    types: tuple[str, ...]
    ingredients: tuple[str, ...]  # PC codes
    transferred: str = ""  # ISO date this registration last moved between company numbers
    transferred_from: str = ""  # today's name of the previous company number
    ticker: str = ""
    tier: str = ""

    @property
    def company_no(self) -> int:
        return int(self.reg_no.split("-")[0])


@dataclass(frozen=True)
class Pesticides:
    registrations: list[Registration]
    ingredients: dict[str, Ingredient]


def fetch(name: str) -> bytes:
    return http.get(URL.format(name=name), timeout=300)


def _lines(payload: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        text = zf.read(zf.namelist()[0]).decode("cp1252", errors="replace")
    # Not splitlines(): company names contain stray control characters that it would split on.
    return [ln.rstrip("\r") for ln in text.split("\n") if ln.strip()]


def _date(yyyymmdd: str) -> str:
    if not yyyymmdd.isdigit() or yyyymmdd == "00000000":
        return ""
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"


def _squash(text: str) -> str:
    return " ".join(text.split())


def _cas(raw: str) -> str:
    digits = raw.strip().lstrip("0")
    return f"{digits[:-3]}-{digits[-3:-1]}-{digits[-1]}" if len(digits) > 4 else ""


def _reg_no(raw: str) -> str:
    return f"{int(raw[:6])}-{int(raw[6:])}"


def parse(raw: Mapping[str, bytes]) -> Pesticides:
    """Parse the zips named in ``FILES``. Columns follow EPA's PPIS data dictionary."""
    company = {ln[:6]: (_squash(ln[6:66]), _squash(ln[66:126]))
               for ln in _lines(raw["company"]) if ln[:6].isdigit()}
    type_name = {ln[:2]: _squash(ln[2:]) for ln in _lines(raw["typename"])}
    reason = {ln[:2]: _squash(ln[2:]) for ln in _lines(raw["ctreason"])}

    cas: dict[str, set[str]] = defaultdict(set)
    for ln in _lines(raw["chemcas"]):
        if number := _cas(ln[6:16]):
            cas[ln[:6]].add(number)
    display: dict[str, str] = {}
    synonyms: dict[str, set[str]] = defaultdict(set)
    for ln in _lines(raw["chemname"]):
        code, kind, name = ln[:6], ln[6:26].strip(), _squash(ln[26:296])
        # The dictionary puts the display flag in column 279; the files have it in 297.
        if ln[296:297] == "Y" or code not in display:
            display[code] = name
        if kind not in _SYSTEMATIC and not kind.startswith("CAS "):
            synonyms[code].add(name)

    types: dict[str, set[str]] = defaultdict(set)
    for ln in _lines(raw["prodtype"]):
        types[ln[:11]].add(type_name.get(ln[11:13], ln[11:13]))
    formula: dict[str, set[str]] = defaultdict(set)
    for ln in _lines(raw["formula"]):
        formula[ln[:11]].add(ln[11:17])
    moved: dict[str, tuple[str, str]] = {}
    for ln in _lines(raw["prodxfer"]):
        old, new, when = ln[:6], ln[11:22], ln[24:32]
        if old != new[:6]:  # renumbering inside one company is not a change of holder
            moved[new] = max(moved.get(new, ("", "")), (when, old))

    registrations = []
    for ln in _lines(raw["product"]):
        reg = ln[:11]
        name, note = company.get(reg[:6], ("", ""))
        when, old = moved.get(reg, ("", ""))
        cancelled = _date(ln[22:30])
        registrations.append(Registration(
            reg_no=_reg_no(reg),
            product=_squash(ln[32:102]),
            registrant=name,
            registrant_note=note,
            status="cancelled" if cancelled else "registered",
            approved=_date(ln[14:22]),
            cancelled=cancelled,
            reason=reason.get(ln[30:32], "") if cancelled else "",
            restricted=ln[102:103] == "T",
            types=tuple(sorted(types.get(reg, ()))),
            ingredients=tuple(sorted(formula.get(reg, ()))),
            transferred=_date(when),
            transferred_from=company.get(old, ("", ""))[0],
        ))
    used = {c for r in registrations for c in r.ingredients}
    return Pesticides(registrations, {
        c: Ingredient(c, display.get(c, c), tuple(sorted(synonyms.get(c, ()))),
                      tuple(sorted(cas.get(c, ()))))
        for c in sorted(used)
    })


def stated_parent(name: str, note: str) -> str:
    """Parent named by the registrant itself: "A SUBSIDIARY OF ECOLAB, INC." -> "ECOLAB, INC"."""
    for text in (note, name):
        if m := _PARENT_RE.search(text):
            return m[1]
    return ""


def resolve(registrations: Iterable[Registration], matcher: TickerMatcher) -> list[Registration]:
    decided: dict[tuple[str, str], tuple[str, str]] = {}
    out = []
    for r in registrations:
        key = (r.registrant, r.registrant_note)
        if key not in decided:
            name = _TRAILER_RE.sub("", r.registrant)
            m = matcher.resolve(name, stated_parent(*key))
            why = matcher.why_unlisted(name)
            decided[key] = (m.ticker, m.tier) if m else (
                "", f"not listed: {why}" if why else "unresolved")
        ticker, tier = decided[key]
        out.append(Registration(**{**r.__dict__, "ticker": ticker, "tier": tier}))
    return out


def _word_in(term: str, text: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", text.lower()) is not None


def search(data: Pesticides, term: str, *, include_cancelled: bool = False,
           ) -> tuple[str, list[Registration]]:
    """Products for a general word ("herbicides"), an ingredient, trade name or CAS number.

    Returns how the term was read ("all" | "type" | "ingredient" | "none") and the products.
    """
    t = _squash(term.lower())
    singular = t[:-1] if t.endswith("s") else t
    singular = _SYNONYMS.get(singular, singular)
    pool = [r for r in data.registrations if include_cancelled or r.status == "registered"]
    if not t:
        return "none", []
    if singular in _ALL_WORDS:
        return "all", [r for r in pool if not is_antimicrobial(r)]
    if by_type := [r for r in pool if any(_word_in(singular, x) for x in r.types)]:
        return "type", by_type
    for word in dict.fromkeys((t, singular)):  # as typed first, then without a plural "s"
        codes = {i.code for i in data.ingredients.values()
                 if word in i.cas or any(_word_in(word, n) for n in (i.name, *i.synonyms))}
        if codes:
            return "ingredient", [r for r in pool if codes.intersection(r.ingredients)]
    return "none", []


def is_antimicrobial(r: Registration) -> bool:
    return bool(r.types) and all(_ANTIMICROBIAL_RE.search(t) for t in r.types)


def sample_registrants(registrations: Iterable[Registration], n: int, seed: int,
                       ) -> list[tuple[Registration, int]]:
    """``n`` random (registrant, ticker) pairs with live products, and how many each holds."""
    pairs: dict[tuple[str, str], list[Registration]] = defaultdict(list)
    for r in registrations:
        if r.ticker and r.status == "registered":
            pairs[(re.sub(r"\W", "", r.registrant), r.ticker)].append(r)
    rng = random.Random(seed)
    return [(rng.choice(pairs[k]), len(pairs[k]))
            for k in rng.sample(sorted(pairs), min(n, len(pairs)))]


def coverage(registrations: Iterable[Registration]) -> dict[str, int]:
    """Live registrations only, by how the ticker decision came out."""
    live = [r for r in registrations if r.status == "registered"]
    return {
        "registered": len(live),
        "matched": sum(bool(r.ticker) for r in live),
        "not_listed": sum(r.tier.startswith("not listed") for r in live),
        "unresolved": sum(r.tier == "unresolved" for r in live),
        "registrants": len({r.registrant for r in live}),
        "registrants_matched": len({r.registrant for r in live if r.ticker}),
        "tickers": len({r.ticker for r in live if r.ticker}),
        "no_ingredient": sum(not r.ingredients for r in live),
    }


# --- Files -------------------------------------------------------------------------------

_COLS = ["ticker", "tier", "reg_no", "product", "registrant", "registrant_note", "status",
         "approved", "cancelled", "reason", "restricted", "types", "ingredients", "transferred",
         "transferred_from"]
_LISTS = ("types", "ingredients")


def write(data: Pesticides, folder: Path) -> None:
    with (folder / "pesticides.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, _COLS)
        w.writeheader()
        for r in data.registrations:
            w.writerow({**r.__dict__, "restricted": int(r.restricted),
                        **{c: "|".join(getattr(r, c)) for c in _LISTS}})
    with (folder / "pesticide_ingredients.csv").open("w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["code", "name", "synonyms", "cas"])
        for i in data.ingredients.values():
            out.writerow([i.code, i.name, "|".join(i.synonyms), "|".join(i.cas)])


def _split(value: str) -> tuple[str, ...]:
    return tuple(value.split("|")) if value else ()


def read(folder: Path) -> Pesticides:
    with (folder / "pesticides.csv").open(newline="", encoding="utf-8") as fh:
        regs = [
            Registration(**{**d, "restricted": d["restricted"] == "1",
                            **{c: _split(d[c]) for c in _LISTS}})
            for d in csv.DictReader(fh)
        ]
    with (folder / "pesticide_ingredients.csv").open(newline="", encoding="utf-8") as fh:
        ingredients = {
            d["code"]: Ingredient(d["code"], d["name"], _split(d["synonyms"]), _split(d["cas"]))
            for d in csv.DictReader(fh)
        }
    return Pesticides(regs, ingredients)
