"""Offline checks for matching frozen predictions to exact workflow trials."""
import copy
import unittest
from unittest.mock import Mock, patch

import paired_outcomes as paired
from calibrate_clef import ASTRA, SOL, WORKFLOW_CASES, digest


def trial(case, model=SOL, effort="high", **overrides):
    value = dict(case_id=case, model=model, effort=effort, status="finished", completed=True,
                 verification_status="passed", success=True, latency_s=2.5, repeat=0,
                 usage=dict(input_tokens=90, output_tokens=10, cached_input_tokens=20),
                 campaign_sha256="test")
    return {**value, **overrides}


class PairedOutcomes(unittest.TestCase):
    def setUp(self):
        self.cases = [case["id"] for case in WORKFLOW_CASES if case["split"] == "validation"]
        self.fit = Mock(cap="max", id="test", levels=["low", "medium", "high"], questions={})
        self.fit.predict.return_value = ("sol", "medium")

    def test_freeze_uses_only_dossier_then_verifies_same_prompt_and_fit(self):
        def classify(state, cap, name, *args):
            self.assertEqual(state["step"], "user_turn")
            self.assertTrue({"checks", "files", "split", "flash", "calibrated"}.isdisjoint(state))
            return dict(key=digest(state), variant=name, model="sol", effort="high", p={},
                        input_hash=digest(dict(state=state, questions={})))

        with patch.object(paired, "Worker"), patch.object(paired.routes.jev, "load_clef_key", return_value="fixture"), \
             patch.object(paired, "classify", side_effect=classify) as classifier:
            plan = paired.freeze(self.fit, "unused")
        self.assertEqual(classifier.call_count, 2 * len(WORKFLOW_CASES))
        paired.validate(plan, self.fit)
        for field, replacement in (("fixture_sha256", "changed"), ("calibration_id", "unknown")):
            with self.assertRaises(ValueError):
                paired.validate({**plan, field: replacement}, self.fit)
        for name, key in (("flash", "input_hash"), ("text", "key"), ("calibrated", "model")):
            changed = copy.deepcopy(plan)
            changed["routes"][self.cases[0]][name][key] = "other"
            with self.assertRaises(ValueError):
                paired.validate(changed, self.fit)

    def test_shared_routes_do_not_duplicate_trials_or_invent_missing_efforts(self):
        predictions = {"routes": {case: {name: {"model": "sol", "effort": effort}
                       for name, effort in [("flash", "high"), ("text", "low"), ("calibrated", "high")]}
                       for case in self.cases}}
        trials = {(case, SOL, "high"): trial(case) for case in self.cases}
        result = paired.report(predictions, trials)
        self.assertEqual(len(result["trials"]), len(self.cases))
        stats = result["policies"]
        self.assertEqual(stats["flash"], stats["calibrated"])
        self.assertEqual(stats["flash"]["total_tokens"]["output_tokens"], 10 * len(self.cases))
        for name in ("text", "astra_high", "sol_medium"):
            self.assertEqual(stats[name]["unknown"], len(self.cases))
            self.assertNotIn("total_seconds", stats[name])

    def test_infrastructure_errors_and_missing_usage_stay_unknown(self):
        failed = trial("a", success=False, verification_status="failed", usage=None)
        passed = trial("b")
        stats = paired.summarize([failed, passed])
        self.assertEqual((stats["passed"], stats["graded"]), (1, 2))
        self.assertNotIn("total_tokens", stats)
        for field in (dict(status="timeout"), dict(verification_status="execution_error"),
                      dict(completed=False)):
            stats = paired.summarize([trial("a", **field), passed])
            self.assertEqual((stats["passed"], stats["graded"], stats["unknown"]), (1, 1, 1))
            self.assertNotIn("median_seconds", stats)

    def test_rejects_duplicate_unplanned_and_mixed_receipts(self):
        plan = dict(harness_sha256="a", codex_version="v", timeout_s=60, platform="Linux",
                    python_version="3", suite="workflows", max_corrections=0, repeats=1,
                    cases=["a"], pairs=[[SOL, "high"]])
        plan["campaign_sha256"] = digest(plan)
        with patch.object(paired.routes, "load_campaign") as load:
            load.return_value = plan, [], [trial("a")]
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                paired.receipts(["one", "one"])
            load.return_value = plan, [], [trial("a", model=ASTRA)]
            with self.assertRaisesRegex(ValueError, "unexpected"):
                paired.receipts(["one"])
            load.return_value = {**plan, "timeout_s": 30}, [], [trial("a")]
            with self.assertRaisesRegex(ValueError, "Incompatible"):
                paired.receipts(["one"])
