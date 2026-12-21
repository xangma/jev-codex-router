"""Checks for experimental controls and scoring; no inference required."""
import copy
import secrets
import unittest
from urllib.parse import urlunsplit

import eval_clef_prompts as experiment


class ExperimentControls(unittest.TestCase):
    def test_baseline_matches_the_live_joint_builder(self):
        for cap in experiment.jev.EFFORTS:
            for floor in ("medium", "max"):
                bounds = {"astra": {"min": floor, "max": "max"},
                          "sol": {"min": "low", "max": "max"}}
                live = experiment.jev.clef_questions("auto", cap, bounds)
                self.assertEqual(experiment.questions("baseline", bounds, cap), live)

    def test_variants_preserve_eligible_pairs_and_lease(self):
        for cap in experiment.jev.EFFORTS:
            bounds = {"astra": {"min": "max", "max": "max"},
                      "sol": {"min": "low", "max": "high"}}
            original = experiment.jev.clef_questions("auto", cap, bounds)
            saved = copy.deepcopy(original)
            for variant in experiment.VARIANTS:
                candidate = experiment.questions(variant, bounds, cap)
                self.assertEqual(candidate["lease"], original["lease"])
                self.assertEqual(set(candidate["route"]["criteria"]), set(original["route"]["criteria"]))
                self.assertEqual(candidate["route"]["type"], original["route"]["type"])
            self.assertEqual(experiment.jev.clef_questions("auto", cap, bounds), saved)

    def test_labels_do_not_enter_classifier_state(self):
        bounds = {"astra": {"min": "medium", "max": "max"},
                  "sol": {"min": "low", "max": "max"}}
        for case in experiment.CASES:
            other = {**case, "id": "other", "expected": "other", "split": "other"}
            self.assertEqual(experiment.request_for_case(case, bounds, "medium"),
                             experiment.request_for_case(other, bounds, "medium"))

    def test_split_has_fixed_tier_counts_and_unique_cases(self):
        self.assertEqual(len({row["id"] for row in experiment.CASES}), len(experiment.CASES))
        for split in ("development", "validation"):
            rows = [row for row in experiment.CASES if row["split"] == split]
            self.assertEqual(len(rows), 16)
            self.assertEqual(sum(row["expected"] == "astra" for row in rows), 7)

    def test_endpoint_rejects_remote_redirect_and_credential_urls(self):
        private = urlunsplit(("http", f"user:{secrets.token_hex()}@127.0.0.1:8082", "/v1/systemone", "", ""))
        for url in ("http://example.com/v1/systemone", private,
                    "http://127.0.0.1:8082/v1/systemone?key=secret", "http://127.0.0.1:8082/other"):
            with self.subTest(url=url), self.assertRaises(experiment.argparse.ArgumentTypeError):
                experiment.endpoint_arg(url)
        self.assertEqual(experiment.endpoint_arg("http://127.0.0.1:8082/v1/systemone"),
                         "http://127.0.0.1:8082/v1/systemone")

    def test_focused_subset_cannot_silently_cross_splits_or_drop_unknown_ids(self):
        self.assertEqual([row["id"] for row in experiment.select_cases("development", ["literal_reply"])],
                         ["literal_reply"])
        for identifiers in (["literal_translation"], ["literal_reply", "misspelled"]):
            with self.assertRaises(ValueError):
                experiment.select_cases("development", identifiers)

    def test_scoring_counts_errors_and_both_misroute_directions(self):
        rows = [
            {"variant": "baseline", "model": experiment.jev.SOL, "expected": "sol", "matched": True,
             "choice": "sol_max", "ms": 10, "input_tokens": 30},
            {"variant": "baseline", "model": experiment.jev.ASTRA, "expected": "sol", "matched": False,
             "choice": "astra_medium", "ms": 20},
            {"variant": "baseline", "model": experiment.jev.SOL, "expected": "astra", "matched": False,
             "choice": "sol_max", "ms": 30},
            {"variant": "baseline", "expected": "astra", "error_type": "TimeoutError", "ms": 40},
        ]
        result = experiment.summarize(rows)["baseline"]
        self.assertEqual([result[key] for key in ("requests", "errors", "matched_expectation",
                                                  "unnecessary_astra", "missed_astra")], [4, 1, 1, 1, 1])
        self.assertEqual(result["median_ms"], 25)
        self.assertEqual(result["input_tokens"], 30)


if __name__ == "__main__":
    unittest.main()
