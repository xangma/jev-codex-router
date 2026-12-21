"""No Mac, network, credentials or private replay data required."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bench_clef_confidence as scores
import clef_text_references as refs
from bench_clef_shadow import jev


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        health = {"decision_provider": "clef", "decision_model": "clef-flash",
                  "allowed_execution_models": [jev.SOL, jev.ASTRA], "policy_version": "fixture",
                  "effort_bounds": refs.validate_bounds({})}
        self.enterContext(patch.object(refs, "local_json", return_value=health))
        self.enterContext(patch.object(jev, "load_executor", side_effect=AssertionError))
        self.enterContext(patch.object(jev, "load_clef_key", return_value="fixture"))
        self.enterContext(patch.dict(refs.os.environ, {}))
        self.call = self.enterContext(patch.object(refs, "local_request", return_value={"answers": {
            "route": {"choice": "sol_low"}, "lease": {"choice": "one_call"}}}))

    def test_intermediate_caps_resume_without_inference(self):
        cases = [refs.TASKS[0], refs.TASKS[-1]]
        with patch("builtins.print"):
            for _ in range(2):
                refs.collect(self.folder, {}, cases, refs.NATIVE_CAPS)
        self.assertEqual(self.call.call_count, 4)
        jobs = list(scores.inputs(self.folder, refs.NATIVE_CAPS, cases, ["fresh"]))
        self.assertEqual({r[0] for r in jobs}, {"high", "xhigh"})
        for cap, data, ref in jobs:
            self.assertEqual(ref["split"], "fresh")
            self.assertEqual(data["state"]["effort_policy"]["sol_effort_cap"], cap)
            self.assertNotIn("flash", data["state"])
        with self.assertRaises(ValueError):
            list(scores.inputs(self.folder, refs.MEDIUM_CHECK, cases, ["fresh"]))

    def test_depth_choices_preserve_menus(self):
        plan, executor = refs.setup(refs.TASKS, refs.NATIVE_CAPS)
        for cap in refs.NATIVE_CAPS:
            data = refs.payload(cap, refs.TASKS[0], plan, executor)
            for variant in scores.DEPTH_VARIANTS:
                candidate = scores.prompt(data, variant)
                self.assertEqual(candidate["state"], data["state"])
                self.assertEqual(candidate["questions"]["lease"], data["questions"]["lease"])
                self.assertEqual(set(candidate["questions"]["route"]["criteria"]),
                                 set(data["questions"]["route"]["criteria"]))

    def test_rejects_changed_payload_under_same_id(self):
        cases = [refs.TASKS[0]]
        with patch("builtins.print"):
            refs.collect(self.folder, {}, cases, refs.MEDIUM_CHECK)
        row = refs.read(self.folder / "auto" / (cases[0]["id"] + ".json"))
        changed = dict(cases[0], input=[{"role": "user", "content": "different"}])
        data = refs.payload("auto", changed, *refs.setup(cases, refs.MEDIUM_CHECK))
        with self.assertRaises(ValueError):
            refs.reference(row, changed, data)
