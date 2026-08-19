# Google Ads Reporting Connector

[![tests](https://github.com/Ark2027/google-ads-connector/actions/workflows/tests.yml/badge.svg)](https://github.com/Ark2027/google-ads-connector/actions/workflows/tests.yml)

Pulls ten reports out of the Google Ads API, cleans them up, and returns one JSON payload you can cache and render however you like.

I wrote this because I was running ads across a set of partner organizations, each with their own campaigns and markets, and the Google Ads UI is not built for that question. It shows you the account. I needed to know which *partner* was working, in which city, and whether the people clicking were getting anywhere near the end of the form. Exporting to a spreadsheet every week got old fast.

This is the generalized version of that. Anything specific to my situation moved into config.

## What you get

One call gives you a payload covering campaigns, conversions, search terms, keywords, devices, dayparts, landing pages, auction insights, and ads. There's a trimmed example with fabricated numbers in [`docs/example_payload.json`](docs/example_payload.json) if you want to see the shape before installing anything.

```python
from google_ads_connector import collect_google_ads

payload = collect_google_ads({"google_ads": {"enabled": True, "lookback_days": 30}})

print(payload["refresh_status"])       # fresh | fresh_with_warnings | config_missing | disabled
print(payload["totals"]["cost"])

for theme in payload["searchThemes"]:
    print(theme["theme"], theme["cost"], theme["read"])
```

If one report fails, you get a warning in `issues[]` and the rest of the payload anyway. A run that returns nine reports and a complaint is more useful than an exception.

## Two things it scrubs

**Your credentials.** The Google Ads API will sometimes include your refresh token or client secret inside an error message. Log that raw and it sits in your log aggregator forever. So error text goes through this first:

```python
def scrub_error(exc: Exception) -> str:
    message = str(exc)
    message = re.sub(r"1//[A-Za-z0-9._/-]+", "[redacted-refresh-token]", message)
    message = re.sub(r"ya29\.[A-Za-z0-9._/-]+", "[redacted-access-token]", message)
    message = re.sub(r"(client_secret['\"=: ]+)[A-Za-z0-9._/-]+", r"\1[redacted]", message, flags=re.IGNORECASE)
    return message[:700]
```

**Other people's.** The search terms report contains what users literally typed into Google, and a surprising number of people type their own email address or phone number into a search box. Anything matching either pattern gets replaced before it's stored.

Neither of these is clever. Both are the kind of thing that's obvious in hindsight and easy to skip.

## Search terms, grouped by intent

Instead of handing you four hundred individual queries, terms get bucketed and each bucket carries a note about what to do:

| Theme | Clicks | Cost | Read |
|---|---|---|---|
| Free or no-cost intent | 2,840 | $4,120 | High volume, often low fit for paid products. Confirm milestone depth before scaling. |
| Price intent | 1,610 | $3,890 | Strong intent but price-sensitive. Watch cost per conversion before scaling spend. |

Those two rows are the whole argument for doing it this way. Roughly the same spend, wildly different outcomes, and you'd never spot it scrolling a raw term list.

## Conversion depth

A conversion isn't a conversion. Someone who filled in their email and someone who finished a full application both show up as "1" in most reporting, which is useless. Each conversion action maps to a milestone with a depth, so you can tell them apart.

Rules resolve deepest-first, which matters more than it sounds: `completed_application_step` contains the substring `completed_application`, but a naive loop would match a shallower rule first if it happened to be listed earlier.

## Campaign name parsing

Give it `NWP-Portland, OR` and you get back tenant, market, and state as separate fields, which is what makes per-partner rollups possible.

It degrades rather than complains. Unknown prefix passes straight through. No trailing state code, and it scans the text for a spelled-out state name instead. Campaign called something unstructured like `brand awareness`, and you get `Unknown` for state and the name itself as tenant. Nothing raises. Marketing teams rename campaigns constantly and I did not want a reporting job dying at 6am over it.

## Configuration

Copy `config/google_ads_local.example.json` to `config/google_ads_local.json` (gitignored) and edit. Three keys carry all the domain logic:

- `tenant_prefixes` maps campaign prefixes to readable names
- `milestones` defines which conversion actions count and how deep each one is
- `search_themes` defines the intent buckets and their keywords

All three fall back to defaults if you leave them out, and garbage values get ignored rather than blowing up.

Credentials come from environment variables first, then local config, then OAuth files:

```
GOOGLE_ADS_CUSTOMER_ID
GOOGLE_ADS_DEVELOPER_TOKEN
GOOGLE_ADS_CLIENT_ID
GOOGLE_ADS_CLIENT_SECRET
GOOGLE_ADS_REFRESH_TOKEN
GOOGLE_ADS_LOGIN_CUSTOMER_ID     # only for manager accounts
```

Miss one and you don't get an exception. You get `refresh_status: "config_missing"` and a `missing_setup` list naming exactly which variables are absent, which a UI can show the user directly.

## Setup

Needs Python 3.11 or newer.

```bash
git clone https://github.com/Ark2027/google-ads-connector
cd google-ads-connector

python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

**You can run the test suite right here, with no Google account and no credentials:**

```bash
python tests/test_google_ads_connector.py
```

That exercises the report builders, the credential scrubbing, and the parsing against fixtures. Pulling live data needs the OAuth handshake:

```bash
python scripts/google_ads_oauth_flow.py
```

The OAuth helper handles the one-time browser handshake and writes the token files.

Fair warning: you also need a Google Ads API developer token, which Google approves separately from ordinary account access, and getting one approved is its own small adventure. Nothing here can shortcut that.

## Tests

```bash
python tests/test_google_ads_connector.py
```

39 of them, standard library only, no pytest needed. They cover the scrubbing, the campaign name edge cases, milestone ordering, theme aggregation, date windows, and what happens when the config file contains nonsense.

## Known limits

Ad copy is deliberately not stored. The connector keeps ad strength and type but not the text, since duplicating creative into a reporting cache never seemed worth it.

Period comparison runs against the immediately preceding window of equal length. Google's own insight cards sometimes compare against something else, so the numbers won't always match what the UI tells you. The payload says so rather than quietly disagreeing.

Row limits are hardcoded per report (500 campaigns, 200 ads, 50 auction insights, 40 rows on most transforms). They were sized for the accounts I had. Raise them in the query builders if yours are bigger.

## License

MIT
