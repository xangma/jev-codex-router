"""Offline controls for matched decisions, independent of Core ML."""
import json
import tempfile
import unittest
from pathlib import Path

import bench_clef_shadow as bench
import shadow_collector as collector


class BenchTests(unittest.TestCase):
    def test_calibration_groups_include_abstentions_as_unchanged(self):
        row = dict(status="paired", text="sol_low", flash="astra_high", text_ms=1, flash_ms=2,
                   text_lease="one_call", flash_lease="one_call", calibration_id="first",
                   calibration_status="unsupported_state")
        scored = dict(row, calibration_status="scored", calibrated="astra_high", calibration_ms=.1)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / bench.LOG).write_text("".join(json.dumps(r)+"\n" for r in (
                row, scored, dict(row, calibration_id="other"))))
            report = bench.report_live(root)
        self.assertEqual(report["all"]["tier_agreement"], 0)
        first = report["by_calibration"]["first"]
        self.assertEqual(first["status"], {"scored": 1, "unsupported_state": 1})
        self.assertEqual(first["text"]["severe"], 2)
        self.assertEqual(first["calibrated"]["severe"], 1)
        self.assertEqual(first["calibrated"]["caught_astra"], 1)
        self.assertEqual(first["calibrated"]["flash_astra"], 2)
        self.assertIsNone(report["by_calibration"]["other"]["median_ms"])

    def test_live_summary_handles_rotated_and_partial_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(bench.report_live(root)["all"]["cases"], 0)
            (root / (bench.LOG + ".1")).write_text('{"mode":"auto","status":"context_limit"}\n')
            (root / bench.LOG).write_text('{"status":"invalid_frame"}\n{')
            report = bench.report_live(root)
            self.assertEqual(report["auto"]["cases"], 1)
            self.assertEqual(report["all"]["cases"], 2)

    def test_report_groups_caps_versions_and_excludes_probes(self):
        legacy = dict(status="paired", mode="auto", flash="sol_medium", text="sol_low",
                      flash_ms=20, text_ms=10, flash_lease="user_turn", text_lease="one_call")
        new = dict(legacy, sol_effort_cap="medium", prompt="skill-v1",
                   text="luna_max", text_route_probability=.5)
        higher = dict(new, sol_effort_cap="high", text="sol_medium", text_route_probability=.8)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / bench.LOG).write_text("".join(json.dumps(r)+"\n" for r in (legacy, new, higher)))
            (root / collector.PROBE_LOG).write_text(json.dumps(new)+"\n")
            report = bench.report_live(root)
        self.assertEqual(set(report["by_prompt"]), {"auto/unknown/unknown", "auto/medium/skill-v1",
                                                    "auto/high/skill-v1"})
        summary = report["all"]
        self.assertEqual((summary["cases"], summary["effort_agreement"], summary["tier_agreement"]), (3, 1, 2))
        self.assertEqual(summary["missed_flash_sol"], 1)
        self.assertEqual(summary["confidence"]["scored"], 2)
        self.assertEqual(summary["confidence"]["0.5"], {
            "cases": 2, "disagreements": 1, "missed_flash_sol": 1,
            "luna_max": 1, "luna_max_disagreements": 1})
        self.assertEqual(summary["confidence"]["0.7"]["cases"], 1)
        self.assertNotIn("confidence", report["by_prompt"]["auto/unknown/unknown"])

    def test_native_joint_menu_matches_observer_allowlist(self):
        for cap in bench.jev.EFFORTS:
            data = bench.request(bench.CASES[2], bench.validate_bounds({}), cap, None)
            self.assertNotIn("luna", str(data).lower())
            offered = set(data["questions"]["route"]["criteria"])
            self.assertTrue(offered <= collector.ROUTES)
            self.assertFalse(any(k.startswith("luna_") for k in collector.ROUTES))

    def test_shorter_schema_does_not_change_eligibility_or_state(self):
        bounds = bench.validate_bounds({})
        for cap in bench.jev.EFFORTS:
            case = bench.CASES[0]
            body = bench.request(case, bounds, cap, None)
            original = bench.digest(body)
            text = bench.compact_text(body)
            self.assertEqual(bench.digest(body), original)
            self.assertEqual(body["state"], text["state"])
            for key in ("route", "lease"):
                self.assertEqual(set(body["questions"][key]["criteria"]),
                                 set(text["questions"][key]["criteria"]))
            changed = dict(case, id="unseen", expected="other", split="other")
            self.assertEqual(bench.request(changed, bounds, cap, None), body)

    def test_scoring_keeps_coverage_separate_from_paired_accuracy(self):
        skip = {"status": "context_limit"}
        a = dict(status="paired", flash="luna_max", text="sol_low", expected="luna",
                 flash_ms=20, text_ms=10, flash_lease="user_turn", text_lease="one_call")
        b = dict(a, flash="sol_medium", expected="sol", flash_ms=40)
        summary = bench.summarize([a, b, skip])
        self.assertEqual((summary["cases"], summary["paired"]), (3, 2))
        self.assertEqual(summary["tier_agreement"], 1)
        self.assertEqual(summary["route_agreement"], 0)
        self.assertEqual(summary["flash_correct_tier"], 2)
        self.assertEqual(summary["text_correct_tier"], 1)
        self.assertEqual(summary["flash_ms"], {"median": 30, "p95": 40})
        self.assertNotIn("text_correct_tier", bench.summarize([dict(b, expected=None)]))
        self.assertEqual(bench.summarize([skip])["paired"], 0)
