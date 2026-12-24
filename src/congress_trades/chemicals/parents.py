"""Hand-written parent-company facts that name matching can't work out.

Reviewed December 2026 against that month's Nasdaq Trader files. Ownership changes, so
``TickerMatcher`` drops aliases whose ticker has disappeared and lists them in
``stale_aliases``. These are *current* owners: a 2023 report by Livent maps to Rio Tinto, which
bought it in 2025. Don't use this table for point-in-time work without adding dates.
"""

from __future__ import annotations

from dataclasses import dataclass

# Reported name -> ticker. Subsidiaries, renamed companies and spellings seen in the data.
ALIASES: dict[str, str] = {
    # U.S. arms and operating subsidiaries
    "AMAZON COM SERVICES LLC": "AMZN",
    "AMCOR FLEXIBLES NORTH AMERICA INC": "AMCR",
    "ARQ SOLUTIONS (RED RIVER) LLC": "ARQ",
    "BERKSHIRE HATHAWAY ENERGY": "BRK.B",
    "BHE RENEWABLES": "BRK.B",
    "BERKSHIRE HATHAWAY INC": "BRK.B",  # same share class as market/tickers.ALIASES
    "CARRIER CORP": "CARR",
    "CHAMPION HOME BUILDERS INC": "SKY",
    "CONSTELLATION ENERGY GENERATION LLC": "CEG",
    "CONSTELLIUM US HOLDING 1 LLC": "CSTM",
    "ELANCO US INC": "ELAN",
    "ELMET TECHNOLOGIES LLC": "ELMT",
    "ENERSYS DELAWARE INC": "ENS",
    "ENTERPRISE PRODUCTS OPERATING LLC": "EPD",
    "THE DOW CHEMICAL CO": "DOW",
    "GARMIN INTERNATIONAL INC": "GRMN",
    "GATES CORP": "GTES",
    "GE VERNOVA INTERNATIONAL LLC": "GEV",
    "GERDAU MACSTEEL INC": "GGB",
    "GLOBE SPECIALTY METALS INC": "GSM",
    "HALLADOR POWER CO LLC": "HNRG",
    "HALLIBURTON ENERGY SERVICES INC": "HAL",
    "HARLEY-DAVIDSON MOTOR CO": "HOG",
    "HUNTSMAN INTERNATIONAL LLC": "HUN",
    "ICL SPECIALTY PRODUCTS NORTH AMERICA INC": "ICL",
    "JAMES HARDIE BUILDING PRODUCTS INC": "JHX",
    "JOHNSON CONTROLS INC": "JCI",
    "KAISER ALUMINUM FABRICATED PRODUCTS LLC": "KALU",
    "KENNECOTT UTAH COPPER LLC": "RIO",
    "KRONOS LOUISIANA INC": "KRO",
    "LATHAM POOL PRODUCTS INC": "SWIM",
    "MACDERMID INC": "ESI",
    "MAGNA US HOLDING INC": "MGA",
    "NATIONAL GRID USA": "NGG",
    "ORION ENGINEERED CARBONS LLC": "OEC",
    "PCS PHOSPHATE COMPANY INC": "NTR",
    "PRECISION CASTPARTS CORP": "BRK.B",
    "SCHLUMBERGER HOLDINGS CORP": "SLB",
    "SCHLUMBERGER TECHNOLOGY CORPRATION": "SLB",  # sic
    "SIBANYE-STILLWATER MINING CO": "SBSW",
    "SMITH & NEPHEW INC": "SNN",
    "SPECIALITY MINERALS INC": "MTX",  # sic
    "SPECIALTY MINERALS INC": "MTX",
    "ULTRA CLEAN TECHNOLOGIES LLC": "UCTT",
    "U.S. BORAX": "RIO",
    # Renamed or acquired
    "AMERICAN AXLE & MANUFACTURING HOLDINGS INC": "DCH",
    "BARRICK GOLD CORP": "B",
    "CALUMET SPECIALTY PRODUCTS PARTNERS LP": "CLMT",
    "ENERGY TRANSFER PARTNERS LP": "ET",
    "ENPRO INDUSTRIES INC": "NPO",
    "GENERAL ELECTRIC CO (GE CO)": "GE",
    "GREEN PLAINS RENEWABLE ENERGY INC": "GPRE",
    "LIVENT USA CORP": "RIO",  # Livent -> Arcadium Lithium -> Rio Tinto (2025)
    "MCEWEN MINING INC": "MUX",
    "POLARIS INDUSTRIES INC": "PII",
    "SCHLUMBERGER": "SLB",
    "WABTEC CORP": "WAB",
    # Spelling differences between the sources and the exchange files
    "AIR PRODUCTS CORPORATION INC": "APD",
    "GENERAC HOLDINGS INC": "GNRC",
    "GREENBRIER COS": "GBX",
    "HESS MIDSTREAM LP": "HESM",
    "KNIFE RIVER CORP": "KNF",
    "MARTIN MIDSTREAM PTNRS LP": "MMLP",
    "PHILIPS 66": "PSX",
    "TERNIUM": "TX",
    # Pesticide registrants (pesticides.py). Checked against SEC filings or company releases
    # where possible; docs/pesticide_lookup_check.csv has the audited sample.
    "3M": "MMM",
    "ABERCO INC": "BCPC",
    "ACTAGRO LLC": "NTR",
    "AMBRANDS": "CENT",
    "AMVAC CHEMICAL CORPORATION": "AVD",
    "ARC SPECIALTY PRODUCTS, BALCHEM CORPORATION": "BCPC",
    "BAKER PETROLITE LLC": "BKR",
    "BROMINE COMPOUNDS LTD": "ICL",
    "CALUMET REFINING LLC": "CLMT",
    "CENTRAL GARDEN & PET, GARDEN DIVISION": "CENT",
    "CHAMPIONX LLC": "SLB",  # bought July 2025
    "CHEMINOVA A/S": "FMC",
    "CHEMTREAT INC": "VLTO",
    "CLOROX PROFESSIONAL PRODUCTS COMPANY": "CLX",
    "CONAGRA FOODS PACKAGED FOODS LLC": "CAG",
    "CORTEVA AGRISCIENCE LLC": "CTVA",
    "DANISCO US INC": "IFF",
    "EVERRIS NA INC": "ICL",
    "FARNAM COMPANIES INC": "CENT",
    "FOUR PAWS PRODUCTS LTD": "CENT",
    "GOOGLE LLC": "GOOGL",
    "GRO TEC INC": "CENT",
    "HALLIBURTON ENERGY SERVICE INC": "HAL",
    "HF SINCLAIR L&S LLC": "DINO",
    "HF SINCLAIR REFINING & MARKETING LLC": "DINO",
    "HYPONEX CORPORATION": "SMG",
    "ICL-IP AMERICA INC": "ICL",
    "INTERVET INC": "MRK",
    "ITW PERMATEX INC": "ITW",
    "ITW PRO BRANDS": "ITW",
    "JANSSEN PMP": "JNJ",
    "KAY CHEMICAL CO": "ECL",
    "KIMBERLY-CLARK GLOBAL SALES LLC": "KMB",
    "KOP-COAT INC": "RPM",
    "KOPPERS PERFORMANCE CHEMICALS INC": "KOP",
    "KOPPERS PERFORMANCE CHEMICALS NEW ZEALAND": "KOP",
    "LESCO INC": "SITE",
    "LOVELAND PRODUCTS INC": "NTR",
    "MARTIN OPERATING PARTNERSHIP LP": "MMLP",
    "MEDIVATORS INC": "STE",
    "METREX RESEARCH": "NVST",
    "MIRACLE GRO LAWNS PRODUCTS INC": "SMG",
    "OCCIDENTAL CHEMICAL CORPORATION": "BRK.B",  # bought from Occidental, January 2026
    "OHP INC": "AVD",
    "OLIN CHLOR ALKALI PRODUCTS": "OLN",
    "PHIBRO-TECH INC": "PAHC",
    "PINCH A PENNY LLC": "POOL",
    "PIONEER AMERICAS LLC": "OLN",
    "PIONEER HI-BRED INTERNATIONAL INC": "VYLR",  # Corteva's seed business, spun off Oct 2026
    "PRAXAIR PUERTO RICO B.V.": "LIN",
    "RUST-OLEUM CORPORATION": "RPM",
    "SCOTTS COMPANY": "SMG",
    "SCOTTS COMPANY, THE": "SMG",
    "SHERWIN-WILLIAMS CONSUMER BRANDS GROUP": "SHW",
    "SHERWIN-WILLIAMS MANUFACTURING COMPANY": "SHW",
    "SPECTRUM BRANDS PET GROUP INC": "SPB",
    "STERIGENICS U.S. LLC": "SHC",
    "STOLLER ENTERPRISES INC": "CTVA",  # bought March 2023
    "THE LUBRIZOL CORPORATION": "BRK.B",
    "UNITED INDUSTRIES CORP": "SPB",
    "WELLMARK INTERNATIONAL": "CENT",
    "WESTLAKE CHEMICALS AND VINYLS LLC": "WLK",
}

_GOV = "government"
_PRIVATE = "private or cooperative"
_FOREIGN = "no U.S. exchange listing"  # often trades abroad or over the counter
_JV = "joint venture"
_NAMESAKE = "different company from the similarly named listing"


def _group(why: str, names: str) -> dict[str, str]:
    return {n.strip(): why for n in names.strip().splitlines()}


# Reported name -> why there is no ticker. Covers the largest names only; anything not here and
# not matched is "unresolved", which means nobody has looked.
NOT_LISTED: dict[str, str] = {
    **_group(_GOV, """
        US DEPARTMENT OF DEFENSE
        US DEPARTMENT OF ENERGY
        US DEPARTMENT OF HOMELAND SECURITY
        US DEPARTMENT OF JUSTICE
        US TENNESSEE VALLEY AUTHORITY
        TENNESSEE VALLEY AUTHORITY
        SOUTH CAROLINA PUBLIC SERVICE AUTHORITY
        U.S. Government
        PDV HOLDING INC
        PDVSA PETROLEOS SA
    """),
    **_group(_PRIVATE, """
        ARCWOOD ENVIRONMENTAL LLC
        ASCEND PERFORMANCE MATERIALS OPERATIONS LLC
        BASIN ELECTRIC POWER COOPERATIVE
        CARGILL INC
        CHS INC
        DAIRY FARMERS OF AMERICA INC
        ERGON INC
        HARCROS CHEMICALS INC
        HEXION HOLDINGS CORP
        HYDRITE CHEMICAL CO
        INEOS LTD
        KOCH INC
        Koch, Inc.
        LAND O LAKES INC
        MCWANE INC
        MILLIKEN & CO
        OZINGA BROS INC
        PERDUE FARMS INC
        POET HOLDING CO LLC
        QUIKRETE HOLDINGS
        REAL ALLOY HOLDING LLC
        Redwood Materials
        RELADYNE LLC
        SC JOHNSON & SON INC
        SIMPLOT CO
        SMYRNA READY MIX LLC
        SOUTHWIRE CO
        SUPERIOR INDUSTRIAL SOLUTIONS INC
        The Doe Run Co.
        The Renco Group, Inc.
        UNIVAR SOLUTIONS USA INC
        VIBRANTZ TECHNOLOGIES INC
        W R GRACE & CO
        WAYNE-SANDERSON FARMS LLC
        WEGO CHEMICAL GROUP INC
        WELLS ENTERPRISES INC
        ABC COMPOUNDING CO INC
        ALBAUGH LLC
        ALBAUGH NORTH AMERICA LIMITED
        ARXADA LLC
        ATTICUS LLC
        BELL LABORATORIES INC
        BIO-LAB INC
        BUCKMAN LABORATORIES INC
        DREXEL CHEMICAL COMPANY
        ENVIRONMENTAL SCIENCE U.S. LLC
        GOWAN COMPANY LLC
        LIBERTY CROP PROTECTION LLC
        MULTI-CHEM GROUP LLC
        PBI/GORDON CORPORATION
        PROFARM
        S.C. JOHNSON & SON INC
        SEPRO CORPORATION
        SOLENIS LLC
        TROY CHEMICAL CORPORATION
        WINFIELD SOLUTIONS LLC
    """),  # EPA lists Wells (Ferrero) under "Ferroglobe", so its foreign parent must be ignored
    **_group(_FOREIGN, """
        AKZO NOBEL NV
        ARKEMA
        ARKEMA DELAWARE INC
        BASF CORP
        BASF SE
        BAYER AG
        BAYER US HOLDING LP
        BRENNTAG AG
        BRENNTAG NORTH AMERICA INC
        CLARIANT INTERNATIONAL LTD
        COVESTRO AG
        COVESTRO LLC
        EVONIK CORP
        EVONIK INDUSTRIES AG
        GIVAUDAN SA
        Glencore plc.
        Grupo México, S.A.B. de C.V.
        HEIDELBERG MATERIALS US INC
        HENKEL AG & CO KGAA
        HENKEL OF AMERICA INC
        Korea Zinc Company, Ltd.
        LANXESS CORP
        LANXESS DEUTSCHLAND GMBH
        Lynas Rare Earth Ltd.
        MERCK KGAA
        Neo Performance Materials Inc.
        RECKITT BENCKISER GROUP PLC
        SAINT-GOBAIN CORP
        SIKA AG
        SYENSQO HOLDING INC
        SYENSQO SA
        Syrah Resources Limited
        Talon Metals Corp.
        Ucore Rare Metals Inc.
        UMICORE SA
        US STEEL CORP
        VEOLIA NORTH AMERICA
        ADAMA AGRICULTURAL SOLUTIONS LTD
        BASF AGRICULTURAL SOLUTIONS US LLC
        BASF CORPORATION
        BAYER CROPSCIENCE LLC
        BAYER ENVIRONMENTAL SCIENCE
        CERTIS USA LLC
        CONTROL SOLUTIONS INC
        HAWTHORNE HYDROPONICS LLC
        HELENA AGRI-ENTERPRISES LLC
        LANXESS CORPORATION
        MAKHTESHIM AGAN OF NORTH AMERICA INC
        MONSANTO COMPANY LAWN & GARDEN PRODUCTS
        NUFARM AMERICAS INC
        NUFARM INC
        NUFARM LIMITED
        RECKITT BENCKISER LLC
        RUVEON LLC
        SHARDA CROPCHEM LIMITED
        SHARDA USA LLC
        SUMITOMO BIORATIONAL COMPANY LLC
        SYNGENTA CROP PROTECTION LLC
        SYNGENTA SEEDS LLC - FIELD CROPS - NAFTA
        TESSENDERLO KERLEY INC
        THE HAWTHORNE GARDENING COMPANY
        UPL DELAWARE INC
        UPL NA INC
        VALENT U.S.A. LLC
    """),
    # Found by checking matched names against their facilities.
    **_group(_NAMESAKE, """
        A.C.C.O. INCORPORATED
        AMREP INC
        ANDERSEN CORP
        API CORPORATION
        CORVEL
        HEICO HOLDING INC
        INTER-AG CORPORATION
        KOPPERS COMPANY INC
        MATSON LLC
        PARSONS CO INC
        RESEARCH SOLUTIONS GROUP INC
        SABRE CORP
        UNITED INDUSTRIES INC
    """),
    **_group(_JV, """
        CHEVRON PHILLIPS CHEMICAL CO LLC
        WRB REFINING LP
        Nevada Gold Mines JV
    """),
}


@dataclass(frozen=True)
class Successor:
    """Who holds a former company's pesticide registrations today."""

    company: str
    ticker: str  # "" when it has no U.S. exchange listing
    since: str  # ISO date the business reached today's owner
    company_numbers: tuple[int, ...]  # EPA company numbers that came from the former name
    note: str


# Former names that people and language models still use. CURRENT OWNERSHIP ONLY: these say who
# holds the registrations now, not who held them on a hearing's date, so never use them in a
# backtest. DowDuPont itself (2017-2019) was a holding company and never a registrant.
_BAYER = Successor("Bayer AG", "", "2018-06-07", (524, 71995, 105211),
                   "glyphosate moved to its Ruveon unit in 2026; "
                   "trades in Frankfurt, over the counter only in the U.S.")
_DOW_AGRO = Successor("Corteva, Inc.", "CTVA", "2019-06-01", (62719,), "from Dow AgroSciences")
_DUPONT_AG = Successor("Corteva, Inc.", "CTVA", "2019-06-01", (352,),
                       "from DuPont; part of its crop protection line went to FMC in 2017")
_PIONEER = Successor("Vylor Inc.", "VYLR", "2026-10-01", (29964,),
                     "seed business spun off by Corteva; mostly traits built into the crop")
SUCCESSORS: dict[str, tuple[Successor, ...]] = {
    "monsanto": (_BAYER,),
    "dowdupont": (_DOW_AGRO, _DUPONT_AG, _PIONEER),
    "dow agrosciences": (_DOW_AGRO,),
    "dupont crop protection": (_DUPONT_AG,),
    "dupont pioneer": (_PIONEER,),
}
