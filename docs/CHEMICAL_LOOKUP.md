# Company ↔ chemical lookup (prototype)

Which listed companies are tied to a chemical or critical mineral? Built 2026-12-24 from public
U.S. government data. No stock returns were used, and nothing here feeds the signal pipeline yet.

**Bottom line:** name matching is accurate (30 of 30 checked pairs) but covers a minority of rows,
mostly because many reporting companies are private or foreign. The sources also lag ownership
changes by a year or more. It works as a candidate list. It isn't yet evidence that a company
*sells* a substance, and it isn't safe for backtests, because it uses today's owners.

## Sources

| Source | What a row means | Used for |
| --- | --- | --- |
| [EPA TRI](https://www.epa.gov/toxics-release-inventory-tri-program), reporting year 2025 | A U.S. facility made, processed or used a listed chemical above a threshold | Industrial chemicals |
| [EPA CDR 2024](https://www.epa.gov/chemical-data-reporting/access-chemical-data-reporting-data) (covers 2020–2023) | A company made or imported a chemical | Who makes it, including lithium and rare-earth compounds |
| [USGS mineral facilities](https://doi.org/10.5066/P1BUPUAM), 2026 | A mine, refinery or recycler, with operator and equity owners | Lithium, rare earths, other critical minerals |

TRI alone can't cover critical minerals: it lists lithium carbonate but no rare earths, gallium
or graphite. The USGS file is the best public match. MSHA's
[mine registry](https://arlweb.msha.gov/OpenGovernmentData/OGIMSHA.asp) was also checked and left
out: it is updated weekly, but it had only 2 open lithium mines and 1 rare-earth mine, and no
refineries. The mineral list is the
[final 2025 list of 60](https://www.govinfo.gov/content/pkg/FR-2025-11-07/html/2025-19813.htm).

Pesticides come from a fourth source, EPA's registration files, kept in a separate table
([below](#pesticide-registrations)).

## Coverage

| | TRI | CDR | USGS |
| --- | --- | --- | --- |
| Rows | 77,091 | 50,433 | 1,738 |
| Matched to a ticker | 38.8% | 26.0% | 35.3% |
| Known to have no U.S. ticker | 11.5% | 23.2% | 12.7% |
| Company name withheld as confidential | – | 15.0% | – |
| Unresolved (nobody has looked) | 49.7% | 35.9% | 52.0% |
| Facilities matched | 6,391 of 21,396 | 1,539 of 4,480 | 356 of 849 |
| Distinct tickers | 622 | 226 | 106 |

678 distinct tickers overall. Unresolved is not the same as missed: in 120 random unresolved rows
(40 per source), 2 had a listed parent the matcher should have found (Enpro and Dow Chemical,
both since added), plus 1 possible (Premier Gold Mines USA). The rest looked private,
foreign or government-owned, judging by name.

Tickers per mineral, from CDR and USGS only (TRI use is too broad to be informative):

| Mineral | Listed companies | USGS mines and plants |
| --- | --- | --- |
| Lithium | 29 | ABAT, ALB, BRK.B, EQNR, IONR, LAC, OXY, RIO, SLI |
| Rare earths | 12 | ALOY, CC, IPX, MP, NB, UUUU |
| Graphite | 15 | ENTG, NVX, TII, WWR, XOM |
| Cobalt | 27 | ABAT, ELBM, NTH, RIO, TECK |
| Uranium | 6 | CCJ, EU, ISOU, UEC, URG, UUUU |
| Antimony | 10 | PPTA, SSMR, UAMY, USAS |
| Tungsten | 14 | ELMT, KMT |
| Germanium | 1 | TECK |
| Gallium | 0 | none: owners are private or listed abroad |

No listed company turned up for gallium, ruthenium or 11 individual rare earths (dysprosium,
terbium and others). For dysprosium oxide the only named maker is Neo Performance Materials
(Toronto). USGS says "rare earths" without naming the element, so MP isn't tied to a specific one.

## Match accuracy: 30 pairs

`sample --seed 20261224` drew 30 distinct (reported company, ticker) pairs at random. Results are
in [chemical_lookup_check.csv](chemical_lookup_check.csv).

- **Right company for the name: 30 of 30** (95% interval 88–100%).
- **Still owns that facility today: 28 of 30** (78–99%). Polaris's Spirit Lake plant left with
  Indian Motorcycle in February 2026, and Aqua Metals' old lead plant has belonged to American
  Battery Technology since 2023.

Three cautions:

- Claude did the checking, not a person. Seven pairs were confirmed by web search and the rest
  from facility names and general knowledge.
- Before sampling, all 832 distinct matches were read through and about 8 wrong ones fixed (for
  example Andersen windows → Andersen Group, Sachem Inc → Sachem Capital). New data would start
  nearer 99% than 100%, and would need the same read-through.
- Three aliases were added after the draw, so the same seed now gives different pairs.

## Pesticide registrations

Source: EPA's [PPIS files](https://www.epa.gov/ingredients-used-pesticide-products/ppis-download-product-information-data),
refreshed every Tuesday (this copy: 2026-12-21). They link active ingredient → product →
registrant, with status, approval and cancellation dates, and transfers between companies.

**A registrant holds the license to sell a product. That doesn't show it makes the chemical, still
sells it, or earns much from it.** So registrations sit in their own table, `pesticides.csv`, apart
from the makers and users above.

### Coverage

19,683 live registrations (plus 83,302 cancelled), 1,720 live registrant names.

| Live registrations | |
| --- | --- |
| Matched to a ticker | 3,040 (15.4%), 112 registrant names, 69 tickers |
| Known to have no U.S. ticker | 8,308 (42.2%) |
| Unresolved | 8,335 (42.3%) |

Low coverage is mostly real: the biggest holders are foreign (Bayer, BASF, Syngenta, UPL, Nufarm)
or private (Drexel, Albaugh, Atticus). Every unresolved live registrant name was read through once.

| Search | Live products | Held by listed companies |
| --- | --- | --- |
| chlorpyrifos | 29 | 5: NTR 3, ANDE 1, SPB 1 |
| glyphosate (all salts) | 493 | 26: NTR 11, CTVA 7, FMC 6, SITE 1, SMG 1 |
| paraquat | 35 | 1: NTR |
| atrazine | 164 | 29: CTVA 9, SMG 8, NTR 4, SITE 4, four others 1 each |
| "herbicides" | 5,265 | 833: CTVA 313, NTR 161, FMC 110, SMG 86, AVD 49 |
| "pesticides" | 16,812 | 2,625: CTVA 477, NTR 358, CENT 349, FMC 229, AVD 201 |

"Pesticides" leaves out 2,871 products that only target germs, slime or fouling (bleach, pool
chemicals). General words return a long list ranked by product count. That isn't a ranking by
revenue, and 60 tickers for one word is too broad to treat as a signal.

### "DowDuPont" and "Monsanto"

These are **current holders only, not safe for backtests**.

- **DowDuPont → Corteva (CTVA).** Corteva holds 444 live registrations, under the old Dow
  AgroSciences (62719) and DuPont (352) company numbers. Two exceptions: part of DuPont's line went
  to FMC in 2017, and the Pioneer seed traits (62) went to Vylor (VYLR), which Corteva spun off on
  2026-10-01. DowDuPont itself was never a registrant.
- **Monsanto → Bayer, which has no U.S. exchange listing.** There is no ticker to assign. Glyphosate
  moved again in 2026, to Bayer's Ruveon unit. "Monsanto Company Lawn & Garden Products" is still a
  live registrant name with 68 products, so a model answering "Monsanto" isn't always out of date.
- **Chlorpyrifos is the trap.** Corteva is the obvious guess, but all 75 of its chlorpyrifos and
  related registrations are cancelled, the last in October 2024.

### Match accuracy: 30 pairs

`sample --pesticide --seed 20261225` drew 30 of the live (registrant, ticker) pairs after the
aliases were final. Results are in [pesticide_lookup_check.csv](pesticide_lookup_check.csv).

- **Right company: 30 of 30** (95% interval 88–100%).
- **15 confirmed by a source from 2025–26** or a current company page, and **15 only by an older
  source** (mostly 2021–24). None rests on general knowledge alone.
- Claude did the checking from search-result excerpts. SEC's site refused direct downloads, so
  the filings themselves were not opened.
- The weakest three are Everris (sources from 2011–15), ICL-IP America (undated copy of an EPA
  record) and Pioneer (business confirmed, exact legal entity not seen).
- The sample counts names equally. It covers live registrations only: matches on cancelled ones
  were read through (five look-alikes fixed) but not checked against sources.

Checking owners first prevented three wrong aliases: Multi-Chem (sold by Halliburton, May 2026),
Hawthorne (sold by Scotts, April 2026) and Pro Farm (lost by Bioceres, January 2026).

### Still missing for pesticides

- **Past owners.** EPA shows today's name for a company number, even on products cancelled decades
  ago. The transfer dates help only when a product changed number.
- **State-only registrations** (section 24(c)) and **distributor brands** aren't loaded.
- **Who makes the ingredient, and how much is sold.** Neither is in these files.
- **A few likely misses** left unresolved because ownership wasn't confirmed, such as H.B. Fuller
  Construction Products and Sunbeam Products. 225 live products list no ingredient.
- **Odd dates in EPA's data.** 58 registrations show a cancellation before their approval, and 642
  transfers don't name the previous holder. They are kept as EPA has them.

## What's missing

1. **Ownership dates.** Aliases and tickers are current. OxyChem went from Occidental to Berkshire
   in January 2026, but 2025 TRI and 2023 CDR rows still say OXY (277 of OXY's
   341 rows). A backtest needs
   dated ownership. SEC 10-K Exhibit 21 subsidiary lists are the likely source.
2. **Pesticide makers.** Registrations are covered above, but a registrant isn't always the
   maker, and CDR excludes pesticides.
3. **Makers vs. users vs. disposers.** Asbestos finds the chlorine producers (OLN, WLK, DOW, OXY)
   but also landfills, which are now marked `waste site`. Apart from that, TRI doesn't say whether
   a site makes or merely uses a chemical.
4. **Foreign and private owners.** BASF, Glencore, Korea Zinc, Lynas and Neo have no U.S. exchange
   listing. OTC tickers aren't included.
5. **Withheld names.** 7,546 CDR rows hide the company, and Albemarle hides whether it makes or
   imports its lithium compounds.
6. **Size.** Nothing says how much of a company's revenue a chemical represents. Private-equity
   owners (CG, KKR) match through funds they manage.
7. **Known source errors.** EPA lists Ferroglobe as the foreign parent of Wells Enterprises, an
   ice-cream maker, apparently by confusion with Ferrero. That one is blocked; others may exist.
8. **Mineral tags are name-based.** "Lead" also catches ordinary lead compounds. USGS says only
   "Coke", so Phillips 66's Lake Charles refinery is still tagged metallurgical coal.

## Tests

`tests/test_chemicals.py` and `tests/test_spec_chemicals.py`, all offline. The second was written
independently during mutation testing, which found three bugs (petroleum coke tagged as coal, pool
algicides counted as pesticides, and BNY Mellon's own name not matching). Following up its other
notes stopped names shared by two listed companies (such as First Bancorp) from being guessed.
None of these fixes changed a ticker in the tables.

## Use

```bash
python -m congress_trades.chemicals.lookup fetch      # about 85 MB, into data/chemicals/raw/
python -m congress_trades.chemicals.lookup build      # writes links.csv, pesticides.csv
python -m congress_trades.chemicals.lookup find --substance "rare earths"
python -m congress_trades.chemicals.lookup find --ticker ALB
python -m congress_trades.chemicals.lookup pesticide --substance paraquat    # or herbicides
python -m congress_trades.chemicals.lookup pesticide --company Monsanto      # former names
python -m congress_trades.chemicals.lookup coverage
```
