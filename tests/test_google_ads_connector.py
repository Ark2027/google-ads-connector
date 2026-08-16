"""Unit tests for the pure transform and parsing logic.

These cover everything that does not require the Google Ads API: numeric
coercion, credential scrubbing, campaign name parsing, intent theming and
milestone mapping. Standard library only, so `python -m unittest` is enough.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from google_ads_connector import (  # noqa: E402
    DEFAULT_SEARCH_THEMES,
    aggregate_search_themes,
    campaign_context,
    clean_customer_id,
    date_window,
    display_url,
    integer,
    micros,
    milestone_stage,
    milestones_from_config,
    number,
    ratio,
    scrub_error,
    scrub_search_term,
    search_themes_from_config,
    tenant_prefixes_from_config,
    term_theme,
    title_from_url,
)


class NumericCoercionTests(unittest.TestCase):
    def test_number_survives_junk(self) -> None:
        self.assertEqual(number(None), 0.0)
        self.assertEqual(number("not a number"), 0.0)
        self.assertEqual(number("12.5"), 12.5)
        self.assertEqual(number(3), 3.0)

    def test_integer_rounds_rather_than_truncates(self) -> None:
        self.assertEqual(integer(2.6), 3)
        self.assertEqual(integer("2.4"), 2)
        self.assertEqual(integer(None), 0)

    def test_micros_converts_to_currency_units(self) -> None:
        self.assertEqual(micros(1_500_000), 1.5)
        self.assertEqual(micros(0), 0.0)
        self.assertEqual(micros(None), 0.0)

    def test_ratio_returns_zero_instead_of_dividing_by_zero(self) -> None:
        self.assertEqual(ratio(10, 0), 0.0)
        self.assertEqual(ratio(10, None), 0.0)
        self.assertEqual(ratio(5, 2), 2.5)


class CredentialScrubbingTests(unittest.TestCase):
    """The Google Ads API sometimes echoes credentials back inside error text."""

    def test_refresh_token_is_redacted(self) -> None:
        message = scrub_error(Exception("auth failed for 1//NOT_A_REAL_TOKEN_FOR_TESTS"))
        self.assertIn("[redacted-refresh-token]", message)
        self.assertNotIn("NOT_A_REAL_TOKEN", message)

    def test_access_token_is_redacted(self) -> None:
        message = scrub_error(Exception("bad grant ya29.NOT_A_REAL_TOKEN_FOR_TESTS"))
        self.assertIn("[redacted-access-token]", message)
        self.assertNotIn("NOT_A_REAL_TOKEN", message)

    def test_client_secret_is_redacted(self) -> None:
        message = scrub_error(Exception("client_secret=NOT_A_REAL_SECRET_FOR_TESTS"))
        self.assertIn("[redacted]", message)
        self.assertNotIn("NOT_A_REAL_SECRET", message)

    def test_message_is_truncated(self) -> None:
        self.assertLessEqual(len(scrub_error(Exception("x" * 5000))), 700)


class SearchTermPrivacyTests(unittest.TestCase):
    """Search-term reports contain literally what users typed into Google."""

    def test_email_in_search_term_is_redacted(self) -> None:
        self.assertEqual(scrub_search_term("loan for jane.doe@example.com"), "[redacted search term]")

    def test_phone_in_search_term_is_redacted(self) -> None:
        self.assertEqual(scrub_search_term("call me 512-555-0147"), "[redacted search term]")
        self.assertEqual(scrub_search_term("(512) 555 0147 loans"), "[redacted search term]")

    def test_ordinary_term_passes_through(self) -> None:
        self.assertEqual(scrub_search_term("  best business loan  "), "best business loan")

    def test_empty_term_is_safe(self) -> None:
        self.assertEqual(scrub_search_term(None), "")


class CampaignNameParsingTests(unittest.TestCase):
    def test_full_structured_name(self) -> None:
        context = campaign_context("NWP-Portland, OR")
        self.assertEqual(context["tenant"], "Northwest Partners")
        self.assertEqual(context["market"], "Portland, OR")
        self.assertEqual(context["state"], "OR")

    def test_unknown_prefix_passes_through_rather_than_failing(self) -> None:
        context = campaign_context("ZZZ-Somewhere, TX")
        self.assertEqual(context["tenant"], "ZZZ")
        self.assertEqual(context["state"], "TX")

    def test_state_inferred_from_spelled_out_name(self) -> None:
        context = campaign_context("GLC-Milwaukee Wisconsin")
        self.assertEqual(context["state"], "WI")

    def test_unstructured_name_degrades_gracefully(self) -> None:
        context = campaign_context("brand awareness")
        self.assertEqual(context["tenant"], "brand awareness")
        self.assertEqual(context["state"], "Unknown")

    def test_empty_name_never_raises(self) -> None:
        context = campaign_context("")
        self.assertEqual(context["tenant"], "Unknown")
        self.assertEqual(context["state"], "Unknown")

    def test_custom_prefixes_override_defaults(self) -> None:
        context = campaign_context("ACME-Denver, CO", {"ACME": "Acme Corporation"})
        self.assertEqual(context["tenant"], "Acme Corporation")


class MilestoneTests(unittest.TestCase):
    def test_deepest_matching_milestone_wins(self) -> None:
        label, depth = milestone_stage("completed_application_step")
        self.assertEqual(depth, 3)
        self.assertEqual(label, "Application milestone")

    def test_shallow_milestone(self) -> None:
        _, depth = milestone_stage("completed_signup")
        self.assertEqual(depth, 1)

    def test_unrecognised_action_falls_back(self) -> None:
        label, depth = milestone_stage("some_other_action")
        self.assertEqual(label, "Other tracked milestone")
        self.assertEqual(depth, 1)

    def test_custom_milestones_are_honoured(self) -> None:
        rules = ({"match": "demo_booked", "label": "Demo booked", "depth": 5},)
        label, depth = milestone_stage("demo_booked_v2", rules)
        self.assertEqual(label, "Demo booked")
        self.assertEqual(depth, 5)


class SearchThemeTests(unittest.TestCase):
    def test_price_intent_is_detected(self) -> None:
        self.assertEqual(term_theme("what is the pricing"), "Price intent")

    def test_comparison_intent_is_detected(self) -> None:
        self.assertEqual(term_theme("acme vs competitor"), "Comparison shopping")

    def test_unmatched_term_falls_back_to_general(self) -> None:
        self.assertEqual(term_theme("blue widgets"), "General intent")

    def test_aggregation_sums_and_sorts_by_cost(self) -> None:
        rows = aggregate_search_themes(
            [
                {"term": "cheap widgets", "clicks": 5, "cost": 10.0, "conversions": 1},
                {"term": "widget pricing", "clicks": 3, "cost": 20.0, "conversions": 2},
                {"term": "blue widgets", "clicks": 1, "cost": 1.0, "conversions": 0},
            ]
        )
        by_theme = {row["theme"]: row for row in rows}
        self.assertEqual(by_theme["Price intent"]["clicks"], 8)
        self.assertEqual(by_theme["Price intent"]["cost"], 30.0)
        self.assertEqual(by_theme["Price intent"]["conversions"], 3.0)
        # Sorted by spend, so the most expensive theme leads.
        self.assertEqual(rows[0]["theme"], "Price intent")

    def test_every_theme_carries_a_recommendation(self) -> None:
        rows = aggregate_search_themes([{"term": "widget pricing", "clicks": 1, "cost": 1, "conversions": 0}])
        self.assertTrue(rows[0]["read"])

    def test_examples_are_capped_at_three(self) -> None:
        rows = aggregate_search_themes(
            [{"term": f"pricing option {i}", "clicks": 1, "cost": 1, "conversions": 0} for i in range(10)]
        )
        self.assertLessEqual(len(rows[0]["examples"].split("; ")), 3)


class UrlLabellingTests(unittest.TestCase):
    def test_display_url_strips_scheme_and_query(self) -> None:
        self.assertEqual(display_url("https://example.com/pricing/?utm_source=x"), "example.com/pricing")

    def test_display_url_handles_blank(self) -> None:
        self.assertEqual(display_url(""), "Unknown")

    def test_titles_are_human_readable(self) -> None:
        self.assertEqual(title_from_url("https://example.com/pricing"), "Pricing page")
        self.assertEqual(title_from_url("https://example.com/about-us"), "About page")
        self.assertEqual(title_from_url("https://example.com/lp/spring"), "Primary campaign landing page")


class ConfigResolutionTests(unittest.TestCase):
    def test_defaults_used_when_config_is_empty(self) -> None:
        self.assertEqual(search_themes_from_config({}), DEFAULT_SEARCH_THEMES)
        self.assertIn("NWP", tenant_prefixes_from_config({}))

    def test_config_overrides_defaults(self) -> None:
        prefixes = tenant_prefixes_from_config({"tenant_prefixes": {"AAA": "Alpha"}})
        self.assertEqual(prefixes, {"AAA": "Alpha"})

    def test_malformed_config_falls_back_rather_than_crashing(self) -> None:
        self.assertEqual(tenant_prefixes_from_config({"tenant_prefixes": "nonsense"}), tenant_prefixes_from_config({}))
        self.assertEqual(milestones_from_config({"milestones": []}), milestones_from_config({}))

    def test_milestone_rules_without_match_are_dropped(self) -> None:
        rules = milestones_from_config({"milestones": [{"label": "no match key"}, {"match": "ok", "depth": 1}]})
        self.assertEqual(len(rules), 1)


class DateWindowTests(unittest.TestCase):
    def test_window_lengths_line_up(self) -> None:
        window = date_window({"lookback_days": 7, "end_offset_days": 1, "timezone": "UTC"})
        self.assertEqual(window["timezone"], "UTC")
        self.assertLess(window["start"], window["end"])
        # The previous window ends the day before the current one starts.
        self.assertLess(window["previous_end"], window["start"])

    def test_invalid_timezone_falls_back(self) -> None:
        window = date_window({"timezone": "Not/AZone"})
        self.assertEqual(window["timezone"], "America/Chicago")

    def test_lookback_is_clamped_to_at_least_one_day(self) -> None:
        window = date_window({"lookback_days": 0, "timezone": "UTC"})
        self.assertEqual(window["start"], window["end"])


class CustomerIdTests(unittest.TestCase):
    def test_formatting_is_stripped(self) -> None:
        self.assertEqual(clean_customer_id("123-456-7890"), "1234567890")
        self.assertEqual(clean_customer_id(""), "")


if __name__ == "__main__":
    unittest.main()
