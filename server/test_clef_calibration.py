"""Exercise optional calibration without NumPy, a worker process or a live router."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import clef_calibration as cal
import clef_compact
from effort_bounds import DEFAULT_BOUNDS
from routing_policy import EFFORTS
from shadow_collector import collect_frame


def frame(cap="max", bounds=DEFAULT_BOUNDS):
    return {"state": {"task": "private task", "tool": "exec_command", "step": "tool_step",
                      "tool_result_tail": "private result", "effort_policy": {
                          "profile": clef_compact.PROFILE, "mode": "auto", "effort_cap": cap}},
            "questions": clef_compact.questions(bounds, cap), "bounds": bounds,
            "flash": {"model": "sol", "effort": "medium", "lease": "one_call"}, "flash_ms": 10}


def worker_for(request):
    answers = {}
    for key, question in request["questions"].items():
        choices = question["criteria"]
        answers[key] = {"choice": next(iter(choices)),
                        "probabilities": {x: 1 / len(choices) for x in choices}}
    worker = Mock()
    worker.infer.return_value = {"answers": answers, "tokens": 200, "bucket": 512,
                                 "head_ms": 1, "decoder_ms": 2, "model_ms": 3}
    return worker


def artifact(cap="max"):
    levels = EFFORTS[:EFFORTS.index(cap) + 1]
    source = frame(cap)
    p = {k: v["probabilities"] for k, v in worker_for(source).infer.return_value["answers"].items()}
    zeros = [0.] * len(cal.features(source["state"], p, levels))
    # Constant target Astra high, independent of the reference and raw choice.
    rows = [[8., *zeros]] + [[8. if level == "high" else -8., *zeros] for level in levels]
    return {"header": cal.header(cap), "tools": ["exec_command"],
            "weights": {step: copy.deepcopy(rows) for step in cal.STEPS}}


class ShadowCalibration(unittest.TestCase):
    def test_one_inference_no_flash_dependency_and_no_sensitive_metadata(self):
        config = cal.Calibration(artifact())
        source = frame()
        original = copy.deepcopy(source)
        worker = worker_for(source)
        row = collect_frame(worker, source, config)
        self.assertEqual(source, original)
        worker.infer.assert_called_once_with({k: source[k] for k in ("state", "questions")})
        self.assertEqual((row["flash"], row["text"], row["calibrated"]),
                         ("sol_medium", "sol_low", "astra_high"))
        self.assertEqual(row["calibration_status"], "scored")
        for word in ("private", "probabilities", "coefficients", "exec_command", "criteria"):
            self.assertNotIn(word, json.dumps(row))
        source["flash"].update(model="astra", effort="max")
        self.assertEqual(collect_frame(worker, source, config)["calibrated"], row["calibrated"])
        self.assertNotIn("calibrated", collect_frame(worker, source))

    def test_only_matching_effort_menu_is_scored(self):
        config = cal.Calibration(artifact())
        custom = {**DEFAULT_BOUNDS, "sol": {"min": "medium", "max": "max"}}
        split = frame(bounds=custom)
        split["flash"] = {"model": "sol", "sol_effort": "medium", "astra_effort": "low",
                          "lease": "one_call"}
        for source in (frame("xhigh"), split):
            row = collect_frame(worker_for(source), source, config)
            self.assertEqual(row["calibration_status"], "menu_mismatch")
            self.assertNotIn("calibrated", row)
        matched = cal.Calibration(artifact("xhigh"))
        self.assertEqual(collect_frame(worker_for(frame("xhigh")), frame("xhigh"), matched)
                         ["calibrated"], "astra_high")

    def test_abstention_and_missing_scores_preserve_pair(self):
        config = cal.Calibration(artifact())
        for changed in ({"tool": "new_tool"}, {"image": True}, {"tool_batch": ["a", "b"]},
                        {"step": "other"}):
            source = frame()
            source["state"].update(changed)
            row = collect_frame(worker_for(source), source, config)
            self.assertEqual(row["calibration_status"], "unsupported_state")
            self.assertNotIn("calibrated", row)
        worker = worker_for(frame())
        del worker.infer.return_value["answers"]["effort"]["probabilities"]
        row = collect_frame(worker, frame(), config)
        self.assertEqual(row["calibration_status"], "unavailable")
        self.assertEqual(row["status"], "paired")
        self.assertEqual(row["text"], "sol_low")

    def test_user_turn_cannot_lower_raw_effort(self):
        source = frame()
        worker = worker_for(source)
        worker.infer.return_value["answers"]["effort"]["choice"] = "max"
        config = cal.Calibration(artifact())
        self.assertEqual(collect_frame(worker, source, config)["calibrated"], "astra_high")
        source["state"]["step"] = "user_turn"
        self.assertEqual(collect_frame(worker, source, config)["calibrated"], "astra_max")

    def test_invalid_or_stale_parameters_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "parameters.json"
            path.write_text(json.dumps(artifact()))
            self.assertEqual(cal.Calibration.load(path).id, cal.Calibration(artifact()).id)
            for invalid in (float("nan"), "0.1", True):
                data = artifact()
                data["weights"]["user_turn"][0][0] = invalid
                with self.assertRaises(ValueError):
                    cal.Calibration(data)
            data = artifact()
            data["weights"]["user_turn"][0].pop()
            with self.assertRaises(ValueError):
                cal.Calibration(data)
            data = artifact()
            data["header"]["questions_sha256"] = "old"
            with self.assertRaises(ValueError):
                cal.Calibration(data)
            path.write_bytes(b" " * 65537)
            with self.assertRaises(ValueError):
                cal.Calibration.load(path)
