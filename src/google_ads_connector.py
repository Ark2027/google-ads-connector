from __future__ import annotations

import os
import re
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo


STATE_NAMES = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "district of columbia": "DC",
    "florida": "FL",
    "georgia": "GA",
    "illinois": "IL",
    "missouri": "MO",
    "new jersey": "NJ",
    "new york": "NY",
    "ohio": "OH",
    "tennessee": "TN",
    "texas": "TX",
    "washington": "WA",
    "wisconsin": "WI",
}

# Campaign names are expected to follow "<tenant>-<market>, <ST>", for example
# "NWP-Portland, OR". This maps the short code used in campaign names to a
# readable tenant label. Override with config key "tenant_prefixes".
DEFAULT_TENANT_PREFIXES = {
    "NWP": "Northwest Partners",
    "GLC": "Great Lakes Collective",
    "SWA": "Southwest Alliance",
}

# Conversion actions treated as funnel milestones, shallowest depth first.
# "match" is tested as a substring of the lowercased conversion action name.
# Override with config key "milestones".
DEFAULT_MILESTONES = (
    {"match": "completed_signup", "label": "Signup milestone", "depth": 1},
    {"match": "completed_contact", "label": "Contact info milestone", "depth": 2},
    {"match": "completed_application", "label": "Application milestone", "depth": 3},
)

DEFAULT_ACTION_PATTERNS = tuple(milestone["match"] for milestone in DEFAULT_MILESTONES)

# Search-term intent themes. The first rule whose keywords appear in the term
# wins; "read" is the recommendation surfaced alongside the aggregated numbers.
# Override with config key "search_themes".
DEFAULT_SEARCH_THEMES = (
    {
        "theme": "Comparison shopping",
        "keywords": ("vs", "compare", "alternative", "review", "best"),
        "read": "Late-stage intent. Check whether landing pages answer the comparison directly.",
    },
    {
        "theme": "Price intent",
        "keywords": ("price", "pricing", "cost", "cheap", "quote", "fee"),
        "read": "Strong intent but price-sensitive. Watch cost per conversion before scaling spend.",
    },
    {
        "theme": "Free or no-cost intent",
        "keywords": ("free", "grant", "no cost", "discount"),
        "read": "High volume, often low fit for paid products. Confirm milestone depth before scaling.",
    },
    {
        "theme": "Adjacent use case",
        "keywords": ("wholesale", "commercial", "bulk", "enterprise"),
        "read": "Segment separately so unrelated use cases do not inflate top-of-funnel metrics.",
    },
)

DEFAULT_THEME_FALLBACK = {
    "theme": "General intent",
    "read": "Core demand. Compare against downstream conversion depth before scaling.",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def number(value: Any) -> float:
    try:
        if value is None:
            return 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def integer(value: Any) -> int:
    return int(round(number(value)))


def micros(value: Any) -> float:
    return number(value) / 1_000_000


def ratio(value: Any, denominator: Any) -> float:
    denominator_number = number(denominator)
    if not denominator_number:
        return 0.0
    return number(value) / denominator_number


def enum_name(value: Any) -> str:
    name = getattr(value, "name", None)
    if name:
        return str(name)
    text = str(value or "")
    if "." in text:
        return text.rsplit(".", 1)[-1]
    return text


def scrub_error(exc: Exception) -> str:
    message = str(exc)
    message = re.sub(r"1//[A-Za-z0-9._/-]+", "[redacted-refresh-token]", message)
    message = re.sub(r"ya29\.[A-Za-z0-9._/-]+", "[redacted-access-token]", message)
    message = re.sub(r"(client_secret['\"=: ]+)[A-Za-z0-9._/-]+", r"\1[redacted]", message, flags=re.IGNORECASE)
    return message[:700]


def scrub_search_term(value: Any) -> str:
    term = str(value or "").strip()
    if re.search(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", term, re.IGNORECASE):
        return "[redacted search term]"
    if re.search(r"\b(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}\b", term):
        return "[redacted search term]"
    return term


def display_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "Unknown"
    parsed = urlparse(text)
    if not parsed.netloc:
        return text.split("?", 1)[0][:120]
    path = parsed.path.rstrip("/")
    return f"{parsed.netloc}{path}"[:120]


def title_from_url(value: Any) -> str:
    """Give a landing page a readable label instead of a raw URL."""
    text = display_url(value)
    lower = text.lower()
    if "/lp" in lower or "/landing" in lower:
        return "Primary campaign landing page"
    if lower.startswith("app.") or "/signup" in lower or "/apply" in lower:
        return "Application start"
    if "about" in lower:
        return "About page"
    if "contact" in lower:
        return "Contact page"
    if "pricing" in lower or "plans" in lower:
        return "Pricing page"
    if "blog" in lower or "resources" in lower or "education" in lower:
        return "Content or resources"
    return text


def clean_customer_id(customer_id: str) -> str:
    return re.sub(r"\D", "", customer_id or "")


def env_value(name: str | None) -> str:
    return os.environ.get(name or "", "").strip()


def env_or_config(local_config: dict[str, Any], key: str, default_env: str, fallback_env: str | None = None) -> tuple[str, str]:
    env_name = str(local_config.get(f"{key}_env") or default_env)
    value = env_value(env_name)
    if not value and fallback_env:
        value = env_value(fallback_env)
        if value:
            env_name = fallback_env
    if not value:
        value = str(local_config.get(key) or "").strip()
        if value:
            env_name = f"config.google_ads.{key}"
    return value, env_name


def load_local_google_ads_config(local_config: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    merged = dict(local_config)
    issues: list[dict[str, str]] = []
    configured_path = str(merged.get("local_config_path") or "").strip()
    local_path = Path(configured_path) if configured_path else Path(__file__).resolve().parents[1] / "config" / "google_ads_local.json"
    if not local_path.exists():
        return merged, issues
    try:
        local_values = json.loads(local_path.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append(
            {
                "source": "Google Ads API",
                "severity": "warning",
                "message": f"Google Ads local config could not be read: {type(exc).__name__}.",
            }
        )
        return merged, issues
    if not isinstance(local_values, dict):
        issues.append({"source": "Google Ads API", "severity": "warning", "message": "Google Ads local config must be a JSON object."})
        return merged, issues
    local_google_ads = local_values.get("google_ads", local_values)
    if not isinstance(local_google_ads, dict):
        issues.append({"source": "Google Ads API", "severity": "warning", "message": "Google Ads local config google_ads value must be a JSON object."})
        return merged, issues
    merged.update({key: value for key, value in local_google_ads.items() if value is not None and value != ""})
    merged["local_config_path"] = str(local_path)
    return merged, issues


def date_window(local_config: dict[str, Any]) -> dict[str, Any]:
    timezone_name = str(local_config.get("timezone") or "America/Chicago")
    try:
        tz = ZoneInfo(timezone_name)
    except Exception:
        timezone_name = "America/Chicago"
        tz = ZoneInfo(timezone_name)
    today = datetime.now(tz).date()
    end_offset = integer(local_config.get("end_offset_days", 1))
    lookback_days = max(integer(local_config.get("lookback_days", 30)), 1)
    end_date = today - timedelta(days=end_offset)
    start_date = end_date - timedelta(days=lookback_days - 1)
    previous_end = start_date - timedelta(days=1)
    previous_start = previous_end - timedelta(days=lookback_days - 1)
    return {
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "previous_start": previous_start.isoformat(),
        "previous_end": previous_end.isoformat(),
        "date_range": f"{start_date.isoformat()} - {end_date.isoformat()}",
        "previous_range": f"{previous_start.isoformat()} - {previous_end.isoformat()}",
        "timezone": timezone_name,
    }


def tenant_prefixes_from_config(local_config: dict[str, Any]) -> dict[str, str]:
    """Read tenant prefix mappings from config, falling back to the defaults."""
    configured = local_config.get("tenant_prefixes")
    if isinstance(configured, dict) and configured:
        return {str(key): str(value) for key, value in configured.items()}
    return DEFAULT_TENANT_PREFIXES


def milestones_from_config(local_config: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Read milestone rules from config, falling back to the defaults."""
    configured = local_config.get("milestones")
    if isinstance(configured, list) and configured:
        return tuple(rule for rule in configured if isinstance(rule, dict) and rule.get("match"))
    return DEFAULT_MILESTONES


def search_themes_from_config(local_config: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Read search-term theme rules from config, falling back to the defaults."""
    configured = local_config.get("search_themes")
    if isinstance(configured, list) and configured:
        return tuple(rule for rule in configured if isinstance(rule, dict) and rule.get("theme"))
    return DEFAULT_SEARCH_THEMES


def campaign_context(campaign_name: str, tenant_prefixes: dict[str, str] | None = None) -> dict[str, str]:
    """Pull tenant, market and state out of a structured campaign name.

    Expects "<tenant>-<market>, <ST>" but degrades gracefully: an unknown prefix
    is passed through as-is, and if there is no trailing state code the market
    text is scanned for a spelled-out state name.
    """
    prefixes = DEFAULT_TENANT_PREFIXES if tenant_prefixes is None else tenant_prefixes
    name = str(campaign_name or "").strip()
    prefix = name.split("-", 1)[0].strip()
    tenant = prefixes.get(prefix, prefix or "Unknown")
    state = ""
    state_match = re.search(r"(?:,\s*|\s)([A-Z]{2})\s*$", name)
    if state_match:
        state = state_match.group(1)
    else:
        lower = name.lower()
        for state_name, state_code in STATE_NAMES.items():
            if state_name in lower:
                state = state_code
                break
    market = name.split("-", 1)[1].strip() if "-" in name else name
    market = re.sub(r"\s+", " ", market).strip()
    return {"tenant": tenant or "Unknown", "market": market or name or "Unknown", "state": state or "Unknown"}


def milestone_stage(action_name: str, milestones: tuple[dict[str, Any], ...] | None = None) -> tuple[str, int]:
    """Map a conversion action name to a funnel label and depth.

    Depth lets the report distinguish a shallow conversion from someone who got
    most of the way through, rather than counting every conversion equally.
    """
    rules = DEFAULT_MILESTONES if milestones is None else milestones
    lower = str(action_name or "").lower()
    for rule in sorted(rules, key=lambda item: integer(item.get("depth")), reverse=True):
        if str(rule.get("match", "")).lower() in lower:
            return str(rule.get("label", "Tracked milestone")), integer(rule.get("depth", 1))
    return "Other tracked milestone", 1


def term_theme(term: str, themes: tuple[dict[str, Any], ...] | None = None) -> str:
    """Bucket a search term into an intent theme. First matching rule wins."""
    rules = DEFAULT_SEARCH_THEMES if themes is None else themes
    lower = str(term or "").lower()
    for rule in rules:
        for keyword in rule.get("keywords", ()):
            if str(keyword).lower() in lower:
                return str(rule.get("theme", DEFAULT_THEME_FALLBACK["theme"]))
    return str(DEFAULT_THEME_FALLBACK["theme"])


def aggregate_search_themes(
    search_terms: list[dict[str, Any]],
    themes: tuple[dict[str, Any], ...] | None = None,
) -> list[dict[str, Any]]:
    """Group search terms by intent theme and attach the reading for each.

    Aggregating by intent rather than listing raw terms is what makes the report
    actionable: it answers "what kind of demand am I buying" instead of dumping
    a few hundred individual queries.
    """
    rules = DEFAULT_SEARCH_THEMES if themes is None else themes
    reads = {str(rule["theme"]): str(rule.get("read", "Review before scaling.")) for rule in rules}
    reads.setdefault(str(DEFAULT_THEME_FALLBACK["theme"]), str(DEFAULT_THEME_FALLBACK["read"]))

    buckets: dict[str, dict[str, Any]] = {}
    for row in search_terms:
        theme = term_theme(row.get("term", ""), rules)
        bucket = buckets.setdefault(theme, {"theme": theme, "clicks": 0, "cost": 0.0, "conversions": 0.0, "terms": []})
        bucket["clicks"] += integer(row.get("clicks"))
        bucket["cost"] += number(row.get("cost"))
        bucket["conversions"] += number(row.get("conversions"))
        if row.get("term") and len(bucket["terms"]) < 3:
            bucket["terms"].append(row["term"])

    rows = []
    for bucket in buckets.values():
        rows.append(
            {
                "theme": bucket["theme"],
                "examples": "; ".join(bucket["terms"]),
                "clicks": bucket["clicks"],
                "cost": round(bucket["cost"], 2),
                "conversions": round(bucket["conversions"], 2),
                "read": reads.get(bucket["theme"], "Review before scaling."),
            }
        )
    return sorted(rows, key=lambda item: item["cost"], reverse=True)


def load_client(credentials: dict[str, str], config_file_path: str | None):
    from google.ads.googleads.client import GoogleAdsClient

    if config_file_path:
        return GoogleAdsClient.load_from_storage(config_file_path)
    google_ads_credentials = {
        "developer_token": credentials["developer_token"],
        "client_id": credentials["client_id"],
        "client_secret": credentials["client_secret"],
        "refresh_token": credentials["refresh_token"],
        "use_proto_plus": True,
    }
    if credentials.get("login_customer_id"):
        google_ads_credentials["login_customer_id"] = clean_customer_id(credentials["login_customer_id"])
    return GoogleAdsClient.load_from_dict(google_ads_credentials)


def query_rows(client: Any, customer_id: str, query: str, report: str, issues: list[dict[str, Any]]) -> list[Any]:
    try:
        service = client.get_service("GoogleAdsService")
        rows: list[Any] = []
        stream = service.search_stream(customer_id=customer_id, query=query)
        for batch in stream:
            rows.extend(batch.results)
        return rows
    except Exception as exc:
        issues.append(
            {
                "source": "Google Ads API",
                "severity": "warning",
                "message": f"{report} query failed: {type(exc).__name__}: {scrub_error(exc)}",
            }
        )
        return []


def campaign_query(start: str, end: str) -> str:
    return f"""
        SELECT campaign.name, campaign.status, campaign.optimization_score,
          campaign.advertising_channel_type, campaign.bidding_strategy_type,
          campaign_budget.amount_micros, metrics.impressions, metrics.clicks,
          metrics.interactions, metrics.ctr, metrics.average_cpc,
          metrics.cost_micros, metrics.conversions,
          metrics.conversions_from_interactions_rate, metrics.cost_per_conversion
        FROM campaign
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 500
    """


def customer_query() -> str:
    return "SELECT customer.descriptive_name, customer.time_zone FROM customer LIMIT 1"


def conversion_query(start: str, end: str) -> str:
    return f"""
        SELECT segments.conversion_action_name, segments.conversion_action_category,
          metrics.conversions, metrics.all_conversions
        FROM campaign
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.all_conversions DESC
        LIMIT 200
    """


def search_term_query(start: str, end: str) -> str:
    return f"""
        SELECT search_term_view.search_term, search_term_view.status,
          campaign.name, ad_group.name, metrics.impressions, metrics.clicks,
          metrics.ctr, metrics.average_cpc, metrics.cost_micros,
          metrics.conversions, metrics.conversions_from_interactions_rate,
          metrics.cost_per_conversion
        FROM search_term_view
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 200
    """


def keyword_query(start: str, end: str) -> str:
    return f"""
        SELECT ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type,
          ad_group_criterion.status, campaign.name, ad_group.name,
          metrics.impressions, metrics.clicks, metrics.ctr, metrics.average_cpc,
          metrics.cost_micros, metrics.conversions,
          metrics.conversions_from_interactions_rate, metrics.cost_per_conversion
        FROM keyword_view
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 200
    """


def device_query(start: str, end: str) -> str:
    return f"""
        SELECT segments.device, campaign.name, metrics.impressions, metrics.clicks,
          metrics.ctr, metrics.average_cpc, metrics.cost_micros,
          metrics.conversions, metrics.conversions_from_interactions_rate,
          metrics.cost_per_conversion
        FROM campaign
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 300
    """


def daypart_query(start: str, end: str) -> str:
    return f"""
        SELECT segments.day_of_week, segments.hour, campaign.name,
          metrics.impressions, metrics.clicks, metrics.ctr, metrics.average_cpc,
          metrics.cost_micros, metrics.conversions,
          metrics.conversions_from_interactions_rate, metrics.cost_per_conversion
        FROM campaign
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.clicks DESC
        LIMIT 200
    """


def landing_page_query(start: str, end: str) -> str:
    return f"""
        SELECT landing_page_view.unexpanded_final_url, metrics.impressions,
          metrics.clicks, metrics.ctr, metrics.average_cpc, metrics.cost_micros
        FROM landing_page_view
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 200
    """


def auction_query(start: str, end: str) -> str:
    return f"""
        SELECT segments.auction_insight_domain,
          metrics.auction_insight_search_impression_share,
          metrics.auction_insight_search_overlap_rate,
          metrics.auction_insight_search_position_above_rate,
          metrics.auction_insight_search_top_of_page_rate,
          metrics.auction_insight_search_absolute_top_of_page_rate,
          metrics.auction_insight_search_outranking_share
        FROM campaign
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.auction_insight_search_impression_share DESC
        LIMIT 50
    """


def ad_query(start: str, end: str) -> str:
    return f"""
        SELECT campaign.name, ad_group.name, ad_group_ad.status,
          ad_group_ad.ad.type, ad_group_ad.ad_strength, metrics.impressions,
          metrics.clicks, metrics.cost_micros, metrics.conversions
        FROM ad_group_ad
        WHERE segments.date BETWEEN '{start}' AND '{end}'
        ORDER BY metrics.cost_micros DESC
        LIMIT 200
    """


def campaign_row(row: Any, ad_group_by_campaign: dict[str, str], tenant_prefixes: dict[str, str] | None = None) -> dict[str, Any]:
    context = campaign_context(row.campaign.name, tenant_prefixes)
    cost = micros(row.metrics.cost_micros)
    conversions = number(row.metrics.conversions)
    return {
        "campaign": str(row.campaign.name),
        "adGroup": ad_group_by_campaign.get(str(row.campaign.name), "Not captured"),
        "tenant": context["tenant"],
        "market": context["market"],
        "state": context["state"],
        "status": enum_name(row.campaign.status).title().replace("_", " "),
        "budget": micros(getattr(row.campaign_budget, "amount_micros", 0)),
        "optimizationScore": number(getattr(row.campaign, "optimization_score", 0)),
        "impressions": integer(row.metrics.impressions),
        "clicks": integer(row.metrics.clicks),
        "interactions": integer(row.metrics.interactions),
        "ctr": number(row.metrics.ctr),
        "avgCpc": micros(row.metrics.average_cpc),
        "cost": round(cost, 2),
        "conversionRate": number(row.metrics.conversions_from_interactions_rate),
        "conversions": round(conversions, 2),
        "costPerConversion": round(cost / conversions, 2) if conversions else 0,
        "bidStrategy": enum_name(row.campaign.bidding_strategy_type).replace("_", " ").title(),
    }


def summarize_campaigns(rows: list[dict[str, Any]]) -> dict[str, Any]:
    impressions = sum(integer(row.get("impressions")) for row in rows)
    clicks = sum(integer(row.get("clicks")) for row in rows)
    interactions = sum(integer(row.get("interactions")) for row in rows)
    cost = sum(number(row.get("cost")) for row in rows)
    conversions = sum(number(row.get("conversions")) for row in rows)
    active = sum(1 for row in rows if number(row.get("cost")) or integer(row.get("clicks")) or integer(row.get("impressions")))
    return {
        "impressions": impressions,
        "clicks": clicks,
        "interactions": interactions,
        "conversions": round(conversions, 2),
        "conversionRate": ratio(conversions, interactions or clicks),
        "ctr": ratio(clicks, impressions),
        "avgCpc": ratio(cost, clicks),
        "cost": round(cost, 2),
        "costPerConversion": round(ratio(cost, conversions), 2),
        "enabledCampaignsInWindow": active,
        "visibleCampaigns": len(rows),
    }


def transform_conversion_rows(rows: list[Any], local_config: dict[str, Any]) -> list[dict[str, Any]]:
    patterns = tuple(str(item).lower() for item in local_config.get("application_milestone_action_contains", DEFAULT_ACTION_PATTERNS))
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        action = str(row.segments.conversion_action_name or "").strip()
        if not action or (patterns and not any(pattern in action.lower() for pattern in patterns)):
            continue
        current = grouped.setdefault(
            action,
            {"action": action, "category": enum_name(row.segments.conversion_action_category), "conversions": 0.0, "allConversions": 0.0},
        )
        current["conversions"] += number(row.metrics.conversions)
        current["allConversions"] += number(row.metrics.all_conversions)
    milestones = milestones_from_config(local_config)
    transformed = []
    for row in grouped.values():
        stage, weight = milestone_stage(row["action"], milestones)
        transformed.append({**row, "stage": stage, "weight": weight, "conversions": round(row["conversions"], 2), "allConversions": round(row["allConversions"], 2)})
    return sorted(transformed, key=lambda item: item["conversions"], reverse=True)


def transform_search_terms(rows: list[Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    transformed = []
    for row in rows:
        cost = micros(row.metrics.cost_micros)
        conversions = number(row.metrics.conversions)
        transformed.append(
            {
                "term": scrub_search_term(row.search_term_view.search_term),
                "status": enum_name(row.search_term_view.status),
                "campaign": str(row.campaign.name),
                "adGroup": str(row.ad_group.name),
                "clicks": integer(row.metrics.clicks),
                "impressions": integer(row.metrics.impressions),
                "ctr": number(row.metrics.ctr),
                "avgCpc": micros(row.metrics.average_cpc),
                "cost": round(cost, 2),
                "conversions": round(conversions, 2),
                "conversionRate": number(row.metrics.conversions_from_interactions_rate),
                "costPerConversion": round(cost / conversions, 2) if conversions else 0,
            }
        )
    total_cost = sum(number(row["cost"]) for row in transformed)
    total_clicks = sum(integer(row["clicks"]) for row in transformed)
    total_impressions = sum(integer(row["impressions"]) for row in transformed)
    total_conversions = sum(number(row["conversions"]) for row in transformed)
    total = {
        "rows": len(transformed),
        "impressions": total_impressions,
        "clicks": total_clicks,
        "cost": round(total_cost, 2),
        "conversions": round(total_conversions, 2),
        "ctr": ratio(total_clicks, total_impressions),
        "avgCpc": ratio(total_cost, total_clicks),
        "conversionRate": ratio(total_conversions, total_clicks),
        "costPerConversion": round(ratio(total_cost, total_conversions), 2),
    }
    return transformed[:40], total


def transform_keywords(rows: list[Any]) -> list[dict[str, Any]]:
    transformed = []
    for row in rows:
        cost = micros(row.metrics.cost_micros)
        conversions = number(row.metrics.conversions)
        transformed.append(
            {
                "keyword": str(row.ad_group_criterion.keyword.text),
                "matchType": enum_name(row.ad_group_criterion.keyword.match_type),
                "status": enum_name(row.ad_group_criterion.status),
                "campaign": str(row.campaign.name),
                "adGroup": str(row.ad_group.name),
                "impressions": integer(row.metrics.impressions),
                "clicks": integer(row.metrics.clicks),
                "ctr": number(row.metrics.ctr),
                "avgCpc": micros(row.metrics.average_cpc),
                "cost": round(cost, 2),
                "conversions": round(conversions, 2),
                "conversionRate": number(row.metrics.conversions_from_interactions_rate),
                "costPerConversion": round(cost / conversions, 2) if conversions else 0,
            }
        )
    return transformed[:40]


def transform_device_rows(rows: list[Any], tenant_prefixes: dict[str, str] | None = None) -> list[dict[str, Any]]:
    transformed = []
    for row in rows:
        cost = micros(row.metrics.cost_micros)
        conversions = number(row.metrics.conversions)
        context = campaign_context(row.campaign.name, tenant_prefixes)
        transformed.append(
            {
                "device": enum_name(row.segments.device).replace("_", " ").title(),
                "campaign": str(row.campaign.name),
                "tenant": context["tenant"],
                "impressions": integer(row.metrics.impressions),
                "clicks": integer(row.metrics.clicks),
                "ctr": number(row.metrics.ctr),
                "avgCpc": micros(row.metrics.average_cpc),
                "cost": round(cost, 2),
                "conversionRate": number(row.metrics.conversions_from_interactions_rate),
                "conversions": round(conversions, 2),
                "costPerConversion": round(cost / conversions, 2) if conversions else 0,
            }
        )
    return transformed


def transform_dayparts(rows: list[Any]) -> list[dict[str, Any]]:
    transformed = []
    for row in rows:
        cost = micros(row.metrics.cost_micros)
        conversions = number(row.metrics.conversions)
        hour = integer(row.segments.hour)
        transformed.append(
            {
                "day": enum_name(row.segments.day_of_week).replace("_", " ").title(),
                "hour": f"{hour:02d}:00 - {hour + 1:02d}:00",
                "campaign": str(row.campaign.name),
                "impressions": integer(row.metrics.impressions),
                "clicks": integer(row.metrics.clicks),
                "ctr": number(row.metrics.ctr),
                "avgCpc": micros(row.metrics.average_cpc),
                "cost": round(cost, 2),
                "conversionRate": number(row.metrics.conversions_from_interactions_rate),
                "conversions": round(conversions, 2),
                "costPerConversion": round(cost / conversions, 2) if conversions else 0,
            }
        )
    return transformed[:40]


def transform_landing_pages(rows: list[Any]) -> list[dict[str, Any]]:
    transformed = []
    for row in rows:
        url = str(row.landing_page_view.unexpanded_final_url or "")
        transformed.append(
            {
                "page": title_from_url(url),
                "url": display_url(url),
                "selectedBy": "Google Ads API",
                "impressions": integer(row.metrics.impressions),
                "clicks": integer(row.metrics.clicks),
                "ctr": number(row.metrics.ctr),
                "avgCpc": micros(row.metrics.average_cpc),
                "cost": round(micros(row.metrics.cost_micros), 2),
            }
        )
    return transformed[:40]


def transform_auction(rows: list[Any]) -> list[dict[str, Any]]:
    transformed = []
    for row in rows:
        metrics = row.metrics
        domain = str(row.segments.auction_insight_domain or "You")
        impression_share = number(metrics.auction_insight_search_impression_share)
        transformed.append(
            {
                "domain": domain,
                "impressionShare": impression_share if impression_share >= 0.1 else None,
                "impressionShareLabel": "< 10%" if 0 < impression_share < 0.1 else None,
                "overlapRate": number(metrics.auction_insight_search_overlap_rate),
                "positionAboveRate": number(metrics.auction_insight_search_position_above_rate),
                "topOfPageRate": number(metrics.auction_insight_search_top_of_page_rate),
                "absoluteTopOfPageRate": number(metrics.auction_insight_search_absolute_top_of_page_rate),
                "outrankingShare": number(metrics.auction_insight_search_outranking_share),
            }
        )
    return transformed[:25]


def transform_ads(rows: list[Any]) -> tuple[dict[str, str], dict[str, Any], list[dict[str, Any]]]:
    ad_group_by_campaign: dict[str, str] = {}
    ad_rows = []
    strength_counts: defaultdict[str, int] = defaultdict(int)
    type_counts: defaultdict[str, int] = defaultdict(int)
    for row in rows:
        campaign_name = str(row.campaign.name)
        ad_group_name = str(row.ad_group.name)
        if campaign_name and campaign_name not in ad_group_by_campaign:
            ad_group_by_campaign[campaign_name] = ad_group_name
        ad_type = enum_name(row.ad_group_ad.ad.type).replace("_", " ").title()
        ad_strength = enum_name(row.ad_group_ad.ad_strength).replace("_", " ").title()
        strength_counts[ad_strength] += 1
        type_counts[ad_type] += 1
        ad_rows.append(
            {
                "campaign": campaign_name,
                "adGroup": ad_group_name,
                "status": enum_name(row.ad_group_ad.status),
                "adType": ad_type,
                "adStrength": ad_strength,
                "impressions": integer(row.metrics.impressions),
                "clicks": integer(row.metrics.clicks),
                "cost": round(micros(row.metrics.cost_micros), 2),
                "conversions": round(number(row.metrics.conversions), 2),
            }
        )
    common_type = max(type_counts, key=type_counts.get) if type_counts else "Not captured"
    common_strength = max(strength_counts, key=strength_counts.get) if strength_counts else "Not captured"
    creative = {
        "adType": common_type,
        "visibleStrength": common_strength,
        "activeRows": sum(1 for row in ad_rows if number(row.get("cost")) or integer(row.get("clicks"))),
        "sharedLandingPath": "Captured from landing page report",
        "primaryMessage": "Creative text is intentionally not stored in the reporting cache.",
        "adStrengthCounts": dict(strength_counts),
    }
    return ad_group_by_campaign, creative, ad_rows[:40]


def period_comparison(
    current_campaigns: list[dict[str, Any]],
    previous_rows: list[Any],
    window: dict[str, Any],
    tenant_prefixes: dict[str, str] | None = None,
) -> dict[str, Any]:
    previous_campaigns = [campaign_row(row, {}, tenant_prefixes) for row in previous_rows]
    current_totals = summarize_campaigns(current_campaigns)
    previous_totals = summarize_campaigns(previous_campaigns)
    previous_by_campaign = {row["campaign"]: row for row in previous_campaigns}
    changes = []
    for row in current_campaigns:
        previous = previous_by_campaign.get(row["campaign"], {})
        cost_delta = number(row.get("cost")) - number(previous.get("cost"))
        previous_cost = number(previous.get("cost"))
        changes.append(
            {
                "campaign": row["campaign"],
                "costDelta": round(cost_delta, 2),
                "percentDelta": ratio(cost_delta, previous_cost) if previous_cost else 0,
                "status": "Spend up" if cost_delta > 0 else "Spend down" if cost_delta < 0 else "Flat",
            }
        )
    changes.sort(key=lambda item: abs(number(item["costDelta"])), reverse=True)
    return {
        "previousRange": window["previous_range"],
        "impressionsDelta": current_totals["impressions"] - previous_totals["impressions"],
        "costDelta": round(current_totals["cost"] - previous_totals["cost"], 2),
        "conversionsDelta": round(current_totals["conversions"] - previous_totals["conversions"], 2),
        "biggestChanges": changes[:10],
        "googleInsight": "API-derived comparison against the immediately preceding window; Google Ads UI insight cards may use different comparison ranges.",
    }


def diagnostics(campaigns: list[dict[str, Any]], creative: dict[str, Any], issues: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if any(issue.get("source") == "Google Ads API" for issue in issues):
        rows.append({"label": "API query coverage", "status": "Partial", "detail": "One or more optional Google Ads reports failed; available reports were still cached."})
    active = [row for row in campaigns if number(row.get("cost")) or integer(row.get("clicks"))]
    if active:
        avg_optimization = sum(number(row.get("optimizationScore")) for row in active) / len(active)
        rows.append({"label": "Optimization score", "status": f"{avg_optimization:.1%}", "detail": "Average optimization score across active-cost campaigns in the selected window."})
    limited = [row for row in active if "Limited" in str(row.get("status"))]
    rows.append({"label": "Campaign serving", "status": f"{len(active)} active-cost campaigns", "detail": f"{len(limited)} active-cost campaigns explicitly reported limited status from the API status field."})
    rows.append({"label": "Ad strength", "status": str(creative.get("visibleStrength", "Not captured")), "detail": f"{creative.get('activeRows', 0)} active ad rows were captured from the API report."})
    rows.append({"label": "Naming controls", "status": "Watch", "detail": "Campaign and ad group are stored separately so tenant/market naming mismatches can be flagged without manual UI review."})
    return rows


def build_client_context(local_config: dict[str, Any]) -> tuple[dict[str, str], list[str], str | None]:
    config_file_path = env_value(local_config.get("config_file_env") or "GOOGLE_ADS_CONFIGURATION_FILE_PATH")
    if not config_file_path:
        configured_path = str(local_config.get("config_file_path") or "").strip()
        if configured_path and Path(configured_path).exists():
            config_file_path = configured_path
    customer_id, customer_id_source = env_or_config(local_config, "customer_id", "GOOGLE_ADS_CUSTOMER_ID")
    login_customer_id, _ = env_or_config(local_config, "login_customer_id", "GOOGLE_ADS_LOGIN_CUSTOMER_ID")
    credentials = {"customer_id": clean_customer_id(customer_id), "login_customer_id": login_customer_id}
    missing = []
    if not credentials["customer_id"]:
        missing.append(customer_id_source)
    if config_file_path:
        return credentials, missing, config_file_path
    for key, env_name in (
        ("developer_token", "GOOGLE_ADS_DEVELOPER_TOKEN"),
        ("client_id", "GOOGLE_ADS_CLIENT_ID"),
        ("client_secret", "GOOGLE_ADS_CLIENT_SECRET"),
        ("refresh_token", "GOOGLE_ADS_REFRESH_TOKEN"),
    ):
        value, source = env_or_config(local_config, key, env_name)
        credentials[key] = value
        if not value:
            missing.append(source)
    oauth_credentials_path = Path(str(local_config.get("oauth_credentials_path") or ""))
    oauth_client_path = Path(str(local_config.get("oauth_client_path") or ""))
    if oauth_credentials_path.exists() and oauth_client_path.exists() and (not credentials.get("client_id") or not credentials.get("client_secret") or not credentials.get("refresh_token")):
        try:
            oauth_credentials = json.loads(oauth_credentials_path.read_text(encoding="utf-8"))
            oauth_client = json.loads(oauth_client_path.read_text(encoding="utf-8"))
            installed = oauth_client.get("installed", {})
            credentials["refresh_token"] = credentials.get("refresh_token") or str(oauth_credentials.get("refresh_token") or "")
            credentials["client_id"] = credentials.get("client_id") or str(installed.get("client_id") or "")
            credentials["client_secret"] = credentials.get("client_secret") or str(installed.get("client_secret") or "")
            missing = [item for item in missing if item not in {"GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN"}]
            for key, source in (("client_id", "oauth client file"), ("client_secret", "oauth client file"), ("refresh_token", "oauth credentials file")):
                if not credentials.get(key) and source not in missing:
                    missing.append(source)
        except Exception:
            pass
    return credentials, missing, None


def collect_google_ads(config: dict[str, Any]) -> dict[str, Any]:
    local_config, local_config_issues = load_local_google_ads_config(config.get("google_ads", {}) or {})
    attempted_at = now_iso()
    window = date_window(local_config)
    enabled = bool(local_config.get("enabled", False))
    base = {
        "available": False,
        "data_available": False,
        "refresh_status": "disabled" if not enabled else "not_configured",
        "source": "Google Ads API",
        "dateRange": window["date_range"],
        "timezone": window["timezone"],
        "last_attempted_refresh_at": attempted_at,
        "last_successful_refresh_at": None,
        "issues": local_config_issues,
    }
    if not enabled:
        return base

    credentials, missing, config_file_path = build_client_context(local_config)
    if missing:
        base["refresh_status"] = "config_missing"
        base["missing_setup"] = missing
        base["issues"].append(
            {
                "source": "Google Ads API",
                "severity": "warning",
                "message": f"Google Ads API refresh skipped; missing local setup: {', '.join(missing)}.",
            }
        )
        return base

    try:
        client = load_client(credentials, config_file_path)
    except ModuleNotFoundError as exc:
        base["refresh_status"] = "dependency_missing"
        base["issues"].append(
            {
                "source": "Google Ads API",
                "severity": "warning",
                "message": f"Google Ads API refresh skipped; Python package is not installed: {scrub_error(exc)}.",
            }
        )
        return base
    except Exception as exc:
        base["refresh_status"] = "auth_config_error"
        base["issues"].append(
            {
                "source": "Google Ads API",
                "severity": "warning",
                "message": f"Google Ads API client setup failed: {type(exc).__name__}: {scrub_error(exc)}",
            }
        )
        return base

    customer_id = credentials["customer_id"]
    issues: list[dict[str, Any]] = []
    customer_rows = query_rows(client, customer_id, customer_query(), "customer metadata", issues)
    ad_rows = query_rows(client, customer_id, ad_query(window["start"], window["end"]), "ad", issues)
    ad_group_by_campaign, creative, ad_report_rows = transform_ads(ad_rows)
    current_campaign_api_rows = query_rows(client, customer_id, campaign_query(window["start"], window["end"]), "campaign", issues)
    previous_campaign_api_rows = query_rows(client, customer_id, campaign_query(window["previous_start"], window["previous_end"]), "campaign previous period", issues)
    tenant_prefixes = tenant_prefixes_from_config(local_config)
    search_themes = search_themes_from_config(local_config)
    campaigns = [campaign_row(row, ad_group_by_campaign, tenant_prefixes) for row in current_campaign_api_rows]
    campaigns = [row for row in campaigns if row["status"].upper() != "REMOVED"]
    campaigns.sort(key=lambda item: number(item.get("cost")), reverse=True)
    active_campaigns = [row for row in campaigns if number(row.get("cost")) or integer(row.get("clicks")) or integer(row.get("impressions"))]
    totals = summarize_campaigns(campaigns)

    conversion_rows = transform_conversion_rows(query_rows(client, customer_id, conversion_query(window["start"], window["end"]), "conversion action", issues), local_config)
    application_milestones = sum(number(row.get("conversions")) for row in conversion_rows)
    if application_milestones:
        totals["conversions"] = round(application_milestones, 2)
        totals["conversionRate"] = ratio(application_milestones, totals.get("interactions") or totals.get("clicks"))
        totals["costPerConversion"] = round(ratio(totals.get("cost"), application_milestones), 2)

    search_terms, search_terms_total = transform_search_terms(query_rows(client, customer_id, search_term_query(window["start"], window["end"]), "search term", issues))
    keywords = transform_keywords(query_rows(client, customer_id, keyword_query(window["start"], window["end"]), "keyword", issues))
    devices = transform_device_rows(query_rows(client, customer_id, device_query(window["start"], window["end"]), "device", issues), tenant_prefixes)
    dayparts = transform_dayparts(query_rows(client, customer_id, daypart_query(window["start"], window["end"]), "daypart", issues))
    landing_pages = transform_landing_pages(query_rows(client, customer_id, landing_page_query(window["start"], window["end"]), "landing page", issues))
    auction_insights = transform_auction(query_rows(client, customer_id, auction_query(window["start"], window["end"]), "auction insight", issues))

    paused_markets = [row["campaign"] for row in campaigns if row["status"].lower().startswith("paused")]
    locations = [
        {
            "location": row["market"],
            "campaign": row["campaign"],
            "tenant": row["tenant"],
            "state": row["state"],
            "impressions": row["impressions"],
            "clicks": row["clicks"],
            "ctr": row["ctr"],
            "avgCpc": row["avgCpc"],
            "cost": row["cost"],
            "conversionRate": row["conversionRate"],
            "conversions": row["conversions"],
            "costPerConversion": row["costPerConversion"],
        }
        for row in active_campaigns
    ]

    account_name = "Google Ads account"
    account_timezone = window["timezone"]
    if customer_rows:
        account_name = str(customer_rows[0].customer.descriptive_name or account_name)
        account_timezone = str(customer_rows[0].customer.time_zone or account_timezone)

    return {
        **base,
        "available": True,
        "data_available": True,
        "refresh_status": "fresh" if not issues else "fresh_with_warnings",
        "dateRange": window["date_range"],
        "timezone": account_timezone,
        "last_successful_refresh_at": attempted_at,
        "account": {"name": account_name},
        "totals": totals,
        "searchTermsTotal": search_terms_total,
        "conversions": conversion_rows,
        "campaigns": active_campaigns[:40],
        "allCampaigns": campaigns[:200],
        "pausedMarkets": paused_markets[:100],
        "locations": locations[:40],
        "keywords": keywords,
        "searchTerms": search_terms,
        "devices": devices,
        "dayparts": dayparts,
        "landingPages": landing_pages,
        "auctionInsights": auction_insights,
        "periodComparison": period_comparison(campaigns, previous_campaign_api_rows, window, tenant_prefixes),
        "diagnostics": diagnostics(campaigns, creative, issues),
        "searchThemes": aggregate_search_themes(search_terms, search_themes),
        "creative": creative,
        "adRows": ad_report_rows,
        "issues": issues,
    }
