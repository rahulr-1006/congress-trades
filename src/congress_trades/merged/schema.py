"""Tables of docs/DATASET_DESIGN.md. A test keeps the two equal."""

SCHEMA = """
CREATE TABLE company (
  company_id TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  sec_cik    TEXT
);
CREATE TABLE listing_evidence (
  evidence_id INTEGER PRIMARY KEY,
  source      TEXT NOT NULL CHECK (source IN ('sec','symbol_file','stored_list','house_filing')),
  symbol      TEXT NOT NULL,
  name_as_printed TEXT NOT NULL,
  exchange    TEXT,
  seen_on     TEXT,
  public_on   TEXT,
  ref         TEXT NOT NULL
);
CREATE TABLE listing (
  listing_id INTEGER PRIMARY KEY,
  company_id TEXT REFERENCES company,
  symbol     TEXT NOT NULL,
  name       TEXT NOT NULL,
  exchange   TEXT,
  first_seen TEXT, last_seen TEXT,
  start_date TEXT, end_date TEXT,
  certainty  TEXT NOT NULL CHECK (certainty IN ('stated','seen','single','conflict')),
  source     TEXT NOT NULL
);
CREATE TABLE person (
  person_id   TEXT PRIMARY KEY,
  bioguide_id TEXT,
  name        TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('member','witness'))
);
CREATE TABLE attendance (
  package_id  TEXT NOT NULL,
  person_id   TEXT NOT NULL REFERENCES person,
  role        TEXT NOT NULL,
  party TEXT, state TEXT, chamber TEXT, description TEXT,
  happened_on TEXT NOT NULL, public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, role, person_id)
);
CREATE TABLE filer (
  filer_id INTEGER PRIMARY KEY,
  first TEXT NOT NULL, last TEXT NOT NULL, state_district TEXT NOT NULL,
  person_id TEXT REFERENCES person,
  match_rule TEXT NOT NULL,
  UNIQUE (first, last, state_district)
);
CREATE TABLE hearing (
  package_id TEXT PRIMARY KEY,
  title TEXT NOT NULL, committee TEXT NOT NULL, committee_id TEXT, chamber TEXT NOT NULL,
  congress INTEGER NOT NULL,
  happened_on TEXT NOT NULL,
  public_on   TEXT NOT NULL,
  live_public_on TEXT
);
CREATE TABLE turn (
  package_id TEXT NOT NULL REFERENCES hearing,
  seq INTEGER NOT NULL,
  speaker_label TEXT NOT NULL,
  person_id TEXT REFERENCES person,
  person_match TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('speech','document_suspected')),
  n_chars INTEGER NOT NULL,
  happened_on TEXT,
  public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, seq)
);
CREATE TABLE mention (
  package_id TEXT NOT NULL, seq INTEGER NOT NULL,
  company_id TEXT NOT NULL REFERENCES company,
  listing_id INTEGER NOT NULL REFERENCES listing,
  matched_text TEXT NOT NULL,
  matcher_version TEXT NOT NULL,
  review TEXT NOT NULL DEFAULT 'unchecked' CHECK (review IN ('unchecked','confirmed','false')),
  happened_on TEXT, public_on TEXT NOT NULL,
  PRIMARY KEY (package_id, seq, company_id)
);
CREATE TABLE trade (
  doc_id TEXT NOT NULL, seq INTEGER NOT NULL,
  filer_id INTEGER NOT NULL REFERENCES filer,
  company_id TEXT REFERENCES company,
  company_match TEXT NOT NULL,
  symbol_as_read TEXT, asset TEXT NOT NULL, asset_type TEXT NOT NULL,
  tx_type TEXT NOT NULL, owner TEXT NOT NULL,
  amount_low INTEGER NOT NULL, amount_high INTEGER,
  happened_on TEXT,
  tx_date_as_filed TEXT NOT NULL, notified_on TEXT NOT NULL,
  public_on TEXT NOT NULL,
  date_flag TEXT,
  duplicate_of TEXT,
  PRIMARY KEY (doc_id, seq)
);
CREATE TABLE price (
  company_id TEXT NOT NULL REFERENCES company,
  symbol TEXT NOT NULL,
  adj_close REAL NOT NULL CHECK (adj_close > 0),
  happened_on TEXT NOT NULL,
  public_on TEXT NOT NULL,
  source TEXT NOT NULL, retrieved_on TEXT,
  PRIMARY KEY (symbol, happened_on)
);
CREATE TABLE model_answer (
  id INTEGER PRIMARY KEY,
  package_id TEXT NOT NULL, seq INTEGER NOT NULL,
  task TEXT NOT NULL, model TEXT NOT NULL, output TEXT NOT NULL,
  created_at TEXT NOT NULL,
  truncated INTEGER NOT NULL,
  knowledge_cutoff TEXT,
  happened_on TEXT, public_on TEXT NOT NULL
);
CREATE TABLE exposure_link (
  model_answer_id INTEGER NOT NULL REFERENCES model_answer,
  company_id TEXT NOT NULL REFERENCES company,
  name_as_given TEXT NOT NULL,
  link TEXT NOT NULL CHECK (link IN ('producer','user')),
  direction TEXT NOT NULL CHECK (direction IN ('positive','negative')),
  mechanism TEXT NOT NULL,
  named_in_statement INTEGER NOT NULL,
  PRIMARY KEY (model_answer_id, company_id)
);
CREATE TABLE company_link (
  link_id INTEGER PRIMARY KEY,
  company_id TEXT REFERENCES company,
  other_company_id TEXT REFERENCES company,
  substance TEXT, cas TEXT,
  source TEXT NOT NULL,
  role TEXT, status TEXT, relation TEXT,
  reported_name TEXT NOT NULL, facility_id TEXT, share REAL,
  match_tier TEXT NOT NULL,
  current_owner_only INTEGER NOT NULL,
  happened_on TEXT,
  public_on TEXT
);
CREATE TABLE join_log (
  build_id TEXT NOT NULL, join_name TEXT NOT NULL, reason TEXT NOT NULL,
  rows INTEGER NOT NULL, rows_in INTEGER NOT NULL, rows_out INTEGER NOT NULL,
  PRIMARY KEY (build_id, join_name, reason)
);
"""
