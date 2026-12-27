"""Lobbying Disclosure Act filings from the LDA.gov API.

A filing counts for a hearing only if its issue text names the product and it was posted before
the day the hearing was held. The posting date is what matters, not the quarter it covers.

Terms of use and the notice that must accompany results: ``docs/COMPLIANCE.md``.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone

from .. import http

API_URL = "https://lda.gov/api/v1/filings/"
# The limit without a key is 15 requests a minute. ``http.get`` also applies this to retries.
MIN_INTERVAL = 4.1
PAGE_SIZE = 25  # the API's maximum
NOTICE = ("Senate Office of Public Records cannot vouch for the data or analyses derived from "
          "these data after the data have been retrieved from LDA.gov.")


@dataclass(frozen=True)
class LobbyingFiling:
    uuid: str
    client: str
    client_country: str
    posted: date  # in UTC, which is never earlier than the date in Washington
    issues: tuple[str, ...]  # one issue text per lobbying activity


def forms(term: str) -> list[str]:
    """The term and its singular or plural. All-capital words ("PFAS", "EVs") are left alone
    when they end in a capital, since that S is not a plural."""
    term = " ".join(term.replace('"', " ").split())
    if not term:
        return []
    word = term.split()[-1]
    if word.isupper():
        other = term + "s"
    elif term.endswith("ies"):
        other = term[:-3] + "y"
    elif term.endswith("y") and term[-2:-1].lower() not in "aeiou":
        other = term[:-1] + "ies"
    elif term.endswith("s") and not term.endswith("ss"):
        other = term[:-1]
    else:
        other = term + "s"
    return [term, other]


def names_product(text: str, terms: Sequence[str]) -> bool:
    """Does the text name the product as a whole word or phrase?"""
    for form in (f for t in terms for f in forms(t)):
        words = r"[\s-]+".join(re.escape(w) for w in re.split(r"[\s-]+", form))
        if re.search(rf"(?<!\w){words}(?!\w)", text, re.IGNORECASE):
            return True
    return False


def build_query(terms: Sequence[str], held_on: date) -> str:
    """First-page URL for filings naming any of the terms, posted up to ``held_on``. The exact
    cut-off is applied again by ``keep``."""
    phrases = list(dict.fromkeys(f for t in terms for f in forms(t)))
    if not phrases:
        raise ValueError("no search terms")
    params = {
        # Quoted text is a phrase; unquoted words would be OR-ed together.
        "filing_specific_lobbying_issues": " OR ".join(f'"{p}"' for p in phrases),
        "filing_dt_posted_before": held_on.isoformat(),
        "page_size": PAGE_SIZE,
    }
    return f"{API_URL}?{urllib.parse.urlencode(params)}"


def _posted_date(stamp: str) -> date:
    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))  # 3.10 can't read "Z"
    return (when.astimezone(timezone.utc) if when.tzinfo else when).date()


def parse_page(payload: bytes) -> tuple[list[LobbyingFiling], str | None]:
    """(filings, URL of the next page or None)."""
    data = json.loads(payload)
    filings = [
        LobbyingFiling(
            uuid=r["filing_uuid"],
            client=" ".join(((r.get("client") or {}).get("name") or "").split()),
            client_country=(r.get("client") or {}).get("country") or "",
            posted=_posted_date(r["dt_posted"]),
            issues=tuple(a["description"] for a in r.get("lobbying_activities") or []
                         if a.get("description")),
        )
        for r in data["results"]
    ]
    return filings, data.get("next")


def keep(filing: LobbyingFiling, terms: Sequence[str], held_on: date) -> bool:
    return filing.posted < held_on and any(names_product(i, terms) for i in filing.issues)


def fetch(url: str) -> bytes:
    return http.get(url, min_interval=MIN_INTERVAL, timeout=60)


def search(
    terms: Sequence[str], held_on: date, get: Callable[[str], bytes] = fetch
) -> list[LobbyingFiling]:
    """Every filing that counts for a product and hearing date, one per filing id."""
    url: str | None = build_query(terms, held_on)
    found: dict[str, LobbyingFiling] = {}
    seen: set[str] = set()
    while url:
        if not url.startswith(API_URL) or url in seen:
            raise ValueError(f"unexpected next page: {url}")
        seen.add(url)
        filings, url = parse_page(get(url))
        found.update({f.uuid: f for f in filings if keep(f, terms, held_on)})
    return list(found.values())
