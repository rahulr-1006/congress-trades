# Risk & compliance notes

**This project is for research and education. Nothing it produces is investment advice.**

## MNPI (material non-public information)

| Data source | Public? | Notes |
| --- | --- | --- |
| GovInfo hearing transcripts | Yes | Official GPO publications, released after the hearing. |
| Live hearing streams | Yes | Hearings are open sessions broadcast to the public. Closed/classified sessions are never ingested. |
| House PTR disclosures | Yes | Published by the Clerk of the House under the STOCK Act. |
| Market prices (planned) | Yes | Standard end-of-day / delayed market data. |
| Lobbying filings (LDA.gov API) | Yes | Public filings under the Lobbying Disclosure Act. Only filings posted before a hearing's date count for it. |

- The pipeline only consumes information released to the public at the same time as it is
  available to everyone else. It does not use leaks, private briefings, or tips from staff,
  members, or lobbyists, and must never be extended to do so.
- Trading on information from a member of Congress or staff that has not been made public may
  violate the STOCK Act and securities law, even if the trader isn't a government employee.
- Signals are logged with their source hearing and text span (see `model_outputs`), so the
  origin of every signal can be traced to a public record.

## LDA.gov (lobbying filings)

**Required notice:** "Senate Office of Public Records cannot vouch for the data or analyses derived
from these data after the data have been retrieved from LDA.gov."

From the [terms of service](https://lda.gov/api/tos/) (last modified 2019-08-22, read 2026-12-26)
and the [API description](https://lda.gov/api/openapi/v1/):

- Show the notice above wherever results built from this data are shown, and cite the date the
  data were retrieved.
- Without a key the limit is 15 requests a minute. This project uses no key. Going over the limits,
  or around them, can get access blocked.
- Don't modify or misrepresent the content and still cite LDA.gov as its source.
- Don't use the U.S. Senate Seal.
- Use must also follow the [Senate privacy policy](https://www.senate.gov/general/privacy.htm) and
  applicable law. The data are provided "as is", and the terms can change.
- Filings name individual lobbyists. This project doesn't keep those names.
- The old API at `lda.senate.gov` was scheduled to close on 2026-07-31. Use `lda.gov`.

## Other risks
- **Model error:** LLM extraction can hallucinate tickers. Ticker mapping must be validated
  against an authoritative list (SEC `company_tickers.json`) before any signal is emitted.
- **Backtest bias:** transcripts are often published weeks after the hearing. Backtests must
  use the time the information was actually *available* (live stream time or transcript
  publish time), not the hearing date alone, to avoid lookahead.
