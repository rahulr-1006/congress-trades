"""Records typed in from the source documents themselves, not from our parsers.

Read on 2026-12-24 from the House Clerk's PDFs (with Ghostscript, not pypdf) and GovInfo's MODS
and transcript pages. A mismatch means our copy changed or a parser broke. This is the only check
that can see a swapped buy/sell or a dropped row without an earlier snapshot, and only in these
documents.
"""

# doc_id -> transactions printed in the PDF
FILING_ROWS = {"20033619": 178, "20000788": 2, "20023404": 541, "20021563": 28,
               "20023892": 188, "20035402": 3013}

# doc_id, owner, ticker, side, traded, notified, amount
TRADES = [
    ("20033619", "", "SPXC", "S (partial)", "2025-11-06", "2025-12-12", "$1,001 - $15,000"),
    ("20000788", "", "CL", "S", "2023-08-25", "2023-08-25", "$1,001 - $15,000"),
    ("20023404", "", "SYY", "S", "2023-07-12", "2023-08-09", "$1,001 - $15,000"),
    ("20021563", "", "RBA", "S (partial)", "2022-07-22", "2022-08-04", "$1,001 - $15,000"),
    ("20023892", "SP", "TMO", "P", "2023-09-26", "2023-10-21", "$1,001 - $15,000"),
    ("20023892", "SP", "TMO", "S", "2023-10-24", "2023-10-26", "$1,001 - $15,000"),
    ("20035402", "SP", "PEP", "S (partial)", "2025-09-29", "2025-09-30", "$1,001 - $15,000"),
    # The filer's own typo: the PDF says 02/23/2028.
    ("20035402", "SP", "SBAC", "P", "2028-02-23", "2023-02-28", "$1,001 - $15,000"),
]

# package_id, held, published on GovInfo
HEARINGS = [
    ("CHRG-117shrg59663", "2022-03-16", "2025-05-07"),
    ("CHRG-119hhrg59657", "2025-01-22", "2025-05-06"),
    ("CHRG-119shrg61333", "2025-01-28", "2025-08-12"),
    ("CHRG-119shrg62988", "2025-11-19", "2026-03-05"),
    ("CHRG-118hhrg56909", "2024-07-23", "2026-03-21"),
    ("CHRG-117hhrg48852", "2022-05-11", "2023-08-16"),
    ("CHRG-118shrg54466", "2023-02-09", "2024-05-02"),
    ("CHRG-119shrg61984", "2025-04-09", "2025-12-24"),
    ("CHRG-118hhrg52933", "2023-05-11", "2023-10-02"),
    ("CHRG-118hhrg55469", "2024-01-17", "2024-07-15"),
]

# package_id, seq, speaker, how the turn starts
STATEMENTS = [
    ("CHRG-117shrg59663", 94, "Mr. Patterson", "Senator, there are so many challenges"),
    ("CHRG-119hhrg59657", 187, "Mr. GARBARINO", "Good afternoon, Chairman Smith"),
    ("CHRG-119shrg61333", 286, "Senator Young", "Thank you, and good to see you again, sir."),
    ("CHRG-119shrg62988", 108, "Mr. Sununu", "Yes, and I would look to their unions"),
    ("CHRG-118hhrg56909", 115, "Mrs. Beatty", "Thank you, Mr. Chairman and Ranking Member"),
    ("CHRG-117hhrg48852", 435, "Mr. Langevin", "I have been a big fan of the electromagnetic"),
]

# Days the market is known for: (symbol, day, one-day return). Prices stored a day early or late
# for every symbol at once, SPY included, still agree with each other but not with these.
MOVES = [("SPY", "2022-09-13", -0.043),  # August inflation report
         ("SPY", "2022-11-10", 0.055),   # October inflation report
         ("SPY", "2025-04-04", -0.059),  # second day of the tariff sell-off
         ("SPY", "2025-04-09", 0.105)]   # tariff pause
