"""Usage reporting must preserve missing data and price each attempt only once."""
import json
import unittest

import jev_server as j
import report_routing as report


class Usage(unittest.TestCase):
    def test_sol_upgrade_keeps_both_models_in_native_statistics_and_prices(self):
        entries = [{"attempts": [
            {"model": model, "speed": "default", "usage": {
                "input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 10,
            }} for model in ("gpt-6-sol", "gpt-6.1-sol")
        ]}]
        self.assertEqual(report.measured_usage(entries)["native_attempts"], 2)
        cache = report.prompt_cache_usage(entries)
        self.assertEqual(set(cache["by_model"]), {"gpt-6-sol", "gpt-6.1-sol"})
        self.assertEqual(report.measured_usage(entries)["priced_attempts"], 2)
        cached_only = {"input": 1_000_000, "cached": 1_000_000, "output": 0}
        self.assertEqual(report.turn_cost("gpt-6.1-sol", mix=cached_only), 0.10)
        self.assertEqual(report.turn_cost("gpt-6-sol", mix=cached_only), 0.20)

    def test_terminal_error_diagnostics_never_record_arbitrary_upstream_text(self):
        for raw, expected in (("server_is_overloaded", "server_is_overloaded"),
                              ("private-text-in-code", "other"),
                              ({"private": "value"}, "other"), (None, None)):
            marker = j.SummaryMarker("")
            marker.feed(("data: " + json.dumps({"type": "response.failed", "response": {
                "error": {"code": raw, "message": "private-body"},
            }}) + "\n\n").encode())
            self.assertEqual(marker.terminal_error_code, expected)
            self.assertEqual(marker.terminal_source, "upstream")
            marker.fail_transport("upstream stream interrupted")
            self.assertEqual(marker.terminal_error_code, "server_error")
            self.assertEqual(marker.terminal_source, "local_transport")

    def test_current_terra_attempt_has_its_own_native_credit_rate(self):
        result = report.measured_usage([{"attempts": [{
            "model": "gpt-6.1-terra", "speed": "default",
            "usage": {"input_tokens": 1000, "cached_input_tokens": 500, "output_tokens": 10},
        }]}])
        self.assertEqual(result["native_attempts"], 1)
        self.assertEqual(result["unknown_attempts"], 0)
        self.assertEqual(result["priced_attempts"], 1)
        self.assertEqual(result["routed_credits"], 0.014375)

    def test_fragmented_terminal_event_captures_only_token_counters(self):
        raw_usage = {"input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120,
                     "input_tokens_details": {"cached_tokens": 900},
                     "output_tokens_details": {"reasoning_tokens": 100},
                     "private_field": "must not enter telemetry"}
        raw = ("data: " + json.dumps({"type": "response.completed",
               "response": {"id": "r", "usage": raw_usage}}) + "\n\n").encode()
        marker = j.SummaryMarker("")
        for at in range(0, len(raw), 13):
            marker.feed(raw[at:at + 13])
        marker.flush()
        self.assertEqual(marker.terminal_type, "response.completed")
        self.assertEqual(marker.usage, {
            "input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120,
            "cached_input_tokens": 900, "reasoning_tokens": 100,
        })

    def test_missing_usage_is_not_a_free_call(self):
        self.assertIsNone(j.usage_counts(None))
        self.assertIsNone(j.usage_counts({"input_tokens": True, "output_tokens": -1}))
        self.assertIsNone(report.token_credits(j.LUNA, {"input_tokens": 1000, "output_tokens": 1}))

    def test_reasoning_is_not_billed_twice(self):
        usage = {"input_tokens": 1_000_000, "cached_input_tokens": 800_000,
                 "output_tokens": 100_000, "reasoning_tokens": 90_000}
        self.assertEqual(report.token_credits(report.LEGACY_SOL, usage), 78.0)
        self.assertEqual(report.token_credits(report.LEGACY_LUNA, usage), 4.4)
        self.assertEqual(report.token_credits(j.SOL, usage), 37.0)
        self.assertEqual(report.token_credits(j.LUNA, usage), 1.95)
        written = {**usage, "cache_write_input_tokens": 200_000}
        self.assertEqual(report.token_credits("gpt-6.2-sol", written), 37.0)
        self.assertEqual(report.token_credits("gpt-6.2-astra", written), 148.0)
        self.assertEqual(report.token_credits("gpt-6-astra", written), 195.0)
        self.assertEqual(report.turn_cost("gpt-6-astra"), 10.0)
        self.assertEqual(report.turn_cost("gpt-6.2-sol"), 2.0)
        self.assertEqual(report.turn_cost("gpt-6.2-astra"), 8.0)
        self.assertIsNone(report.token_credits("gpt-6.2-sol", {**usage, "cached_input_tokens": 1_000_001}))

    def test_retries_count_and_external_fallback_does_not_inflate_native_savings(self):
        usage = {"input_tokens": 1_000_000, "cached_input_tokens": 0, "output_tokens": 0}
        entries = [{"attempts": [
            {"model": report.LEGACY_LUNA, "speed": "default", "status": 500, "usage": usage},
            {"model": report.LEGACY_SOL, "speed": "default", "status": 200, "usage": usage},
            {"model": j.ASTRA, "speed": "default", "status": 429, "usage": None},
            {"model": "external", "speed": "default", "status": 200, "usage": usage},
        ]}, {"model": j.LUNA}]
        result = report.measured_usage(entries)
        self.assertEqual(result["native_attempts"], 3)
        self.assertEqual(result["priced_attempts"], 2)
        self.assertEqual(result["unknown_attempts"], 1)
        self.assertEqual(result["legacy_calls_without_attempts"], 1)
        self.assertEqual(result["routed_credits"], 105.0)
        self.assertEqual(result["all_sol_credits"], 100.0)
        self.assertEqual(result["all_sol_baseline_model"], "gpt-6.2-sol")
        self.assertEqual(result["all_astra_baseline_model"], "gpt-6.2-astra")
        self.assertEqual(result["all_astra_credits"], 400.0)

    def test_current_and_historical_fast_calls_keep_their_api_surcharge(self):
        short_context = {"input": 1_000_000, "cached": 0, "output": 0}
        self.assertEqual(report.turn_cost(j.LUNA, mix=short_context), 0.1)
        self.assertEqual(report.turn_cost(j.SOL, mix=short_context), 2.0)
        self.assertEqual(report.turn_cost(j.LUNA), 0.1)
        self.assertEqual(report.turn_cost(j.SOL), 2.0)
        for model in (j.LUNA, j.SOL, report.LEGACY_LUNA, report.LEGACY_TERRA,
                      report.LEGACY_SOL, report.ASTRA_62):
            self.assertAlmostEqual(report.turn_cost(model, speed="priority"),
                                   2 * report.turn_cost(model, speed="default"))
            self.assertAlmostEqual(report.turn_cost(model, speed="fast"),
                                   2 * report.turn_cost(model, speed="default"))

    def test_current_astra_is_native_but_not_priced_as_the_old_generation(self):
        self.assertIsNone(report.turn_cost(j.ASTRA))
        measured = report.measured_usage([{"attempts": [{"model": j.ASTRA, "speed": "default"}]}])
        self.assertEqual((measured["native_attempts"], measured["unknown_attempts"]), (1, 1))
        self.assertEqual(measured["all_astra_baseline_model"], report.ASTRA_62)

    def test_report_cost_is_only_a_synthetic_rate_index(self):
        from datetime import datetime
        entry = {"_at": datetime(2026, 9, 24), "model": j.LUNA, "tier": "luna"}
        result = report.summarize(
            [entry], 7,
            {"lines": 1, "out_of_window": 0, "undated": 0, "unparsable": 0},
            "local-log", backtest_path="/missing-local-backtest.json",
        )
        self.assertEqual(result["cost"]["units_per_reference_call"][j.LUNA], 1.0)
        self.assertEqual(result["cost"]["routed_rate_index_units"], 1.0)
        self.assertNotIn("savings_vs_astra_pct", result["cost"])
        self.assertEqual(result["measured_usage"]["legacy_calls_without_attempts"], 1)

    def test_prompt_cache_is_measured_per_session_and_model(self):
        entries = [
            {"cache_scope": "session-a", "native": j.LUNA, "attempts": [{
                "model": j.LUNA,
                "usage": {"input_tokens": 1000, "cached_input_tokens": 800,
                          "cache_write_input_tokens": 100},
            }]},
            {"cache_scope": "session-a", "native": j.SOL, "attempts": [{
                "model": j.SOL,
                "usage": {"input_tokens": 2000, "cached_input_tokens": 0},
            }]},
            {"cache_scope": "session-a", "native": j.LUNA, "attempts": [{
                "model": j.LUNA,
                "usage": {"input_tokens": 3000, "cached_input_tokens": 2400},
            }]},
            {"cache_scope": "session-b", "native": j.ASTRA, "attempts": [{
                "model": j.ASTRA, "usage": None,
            }]},
        ]
        cache = report.prompt_cache_usage(entries)
        self.assertEqual(cache["tracked_sessions"], 2)
        self.assertEqual(cache["route_switches"], 2)
        self.assertEqual(cache["model_revisits"], 1)
        self.assertEqual(cache["switch_cache"]["observed"], 2)
        self.assertEqual(cache["switch_cache"]["hit_attempts"], 1)
        self.assertEqual(cache["switch_cache"]["cached_share_pct"], 48.0)
        self.assertEqual(cache["revisit_cache"]["observed"], 1)
        self.assertEqual(cache["revisit_cache"]["hit_attempts"], 1)
        self.assertEqual(cache["revisit_cache"]["cached_share_pct"], 80.0)
        self.assertEqual(cache["observed_attempts"], 3)
        self.assertEqual(cache["unknown_attempts"], 1)
        self.assertEqual(cache["hit_attempts"], 2)
        self.assertEqual(cache["cached_share_pct"], 53.3)
        self.assertEqual(cache["cache_write_input_tokens"], 100)
        self.assertEqual(cache["write_observed_attempts"], 1)
        self.assertEqual(cache["by_model"][j.LUNA]["sessions"], 1)
        self.assertEqual(cache["by_model"][j.LUNA]["hit_rate_pct"], 100.0)
        self.assertEqual(cache["by_model"][j.SOL]["cached_share_pct"], 0.0)

    def test_compact_stats_keep_served_routes_separate_from_cache_attempts(self):
        from datetime import datetime
        fallback = "opencode-go/deepseek-v4.1-flash"
        entries = [
            {"_at": datetime(2026, 9, 29), "model": j.LUNA,
             "attempts": [{"model": j.LUNA, "usage": {
                 "input_tokens": 1000, "cached_input_tokens": 800}}]},
            {"_at": datetime(2026, 9, 29), "model": j.SOL,
             "attempts": [{"model": j.LUNA, "usage": None},
                          {"model": j.SOL, "usage": {
                              "input_tokens": 2000, "cached_input_tokens": 0}}]},
            {"_at": datetime(2026, 9, 29), "model": fallback,
             "attempts": [{"model": j.ASTRA, "usage": {
                 "input_tokens": 500, "cached_input_tokens": 100}},
                          {"model": fallback, "usage": None}]},
        ]
        rep = report.summarize(
            entries, 7, {"lines": 3, "out_of_window": 0, "undated": 0,
                         "unparsable": 0}, "local-log", backtest_path="/missing-backtest",
            policy=report.POLICY_VERSION,
        )
        stats = report.model_cache_stats(rep)
        rows = {row["model"]: row for row in stats["models"]}
        self.assertEqual(rows[j.LUNA]["served_turns"], 1)
        self.assertEqual(rows[j.LUNA]["cache_observed_attempts"], 1)
        self.assertEqual(rows[j.LUNA]["cache_unknown_attempts"], 1)
        self.assertEqual(rows[j.LUNA]["cached_input_share_pct"], 80.0)
        self.assertEqual(rows[j.SOL]["served_share_pct"], 33.3)
        self.assertEqual(rows[j.ASTRA]["served_turns"], 0)
        self.assertIsNone(rows[fallback]["cache_observed_attempts"])
        self.assertEqual(stats["cache_total"]["cached_share_pct"], 25.7)
        self.assertIn("800/1 000", report.render_stats(stats))

    def test_route_leases_are_reported(self):
        usage = {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 10}
        entries = [
            {
                "cache_scope": "a", "decision_source": "jev",
                "lease": "user_turn", "jev_usage": {"input_tokens": 120},
                "status": 200, "native": j.LUNA,
                "attempts": [{"model": j.LUNA, "speed": "default", "usage": usage}],
            },
            {
                "cache_scope": "a", "decision_source": "lease",
                "lease": "user_turn", "lease_hit": True, "status": 200, "native": j.LUNA,
                "attempts": [{"model": j.LUNA, "speed": "default", "usage": usage}],
            },
            {
                "cache_scope": "b", "decision_source": "jev",
                "lease": "one_call", "jev_usage": {"inputTokens": 140},
                "status": 200, "native": j.SOL,
                "attempts": [{"model": j.SOL, "speed": "default", "usage": usage}],
            },
        ]
        efficiency = report.routing_efficiency(entries)
        self.assertEqual(efficiency["jev_decisions"], 2)
        self.assertEqual(efficiency["lease_hits"], 1)
        self.assertEqual(efficiency["decision_calls_avoided_pct"], 33.3)
        self.assertEqual(efficiency["observed_jev_input_tokens"], 260)

    def test_explicitly_unscoped_calls_are_not_counted_as_cache_sessions(self):
        entry = {
            "cache_scope": "task-fallback", "cache_key_present": False,
            "native": j.LUNA,
            "attempts": [{
                "model": j.LUNA,
                "usage": {"input_tokens": 100, "cached_input_tokens": 0},
            }],
        }
        cache = report.prompt_cache_usage([entry])
        self.assertEqual(cache["tracked_sessions"], 0)


if __name__ == "__main__":
    unittest.main()
