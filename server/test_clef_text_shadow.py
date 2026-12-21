"""The optional worker is downstream of Flash. No test needs an Apple device."""
import copy
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import clef_text_shadow as tap
import jev_server as jev
import shadow_collector as collector


class Shadow(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.request = {"state": {"task": "do not log this", "effort_policy": {"mode": "auto"}}, "questions": jev.clef_questions(bounds=jev.load_bounds(self.directory / "empty"))}
        self.flash = {"route": "sol_medium", "lease": "one_call"}
        self.result = {"answers": {k: {"choice": v} for k, v in self.flash.items()}}
        self.worker = mock.Mock()
        self.worker.infer.return_value = {
            "answers": {"route": {"choice": "astra_medium"}, "lease": {"choice": "tool_chain"}},
            "tokens": 420, "bucket": 512, "head_ms": 1, "decoder_ms": 2, "model_ms": 3}

    def listen(self):
        server = self.enterContext(socket.socket(socket.AF_UNIX))
        server.bind(str(self.directory / tap.SOCKET))
        server.listen(1)
        server.settimeout(.2)
        return server

    def test_private_socket_with_minimal_projection(self):
        server = self.listen()
        tap.observe(self.directory, {**self.request, "credential": "excluded"}, self.result, 5)
        with server.accept()[0] as client, client.makefile("rb") as source:
            self.assertEqual(collector.read_record(source), {**self.request, "flash": self.flash, "flash_ms": 5})

    def test_large_request_survives_darwin_socket_buffer(self):
        server = self.listen()
        self.request["state"]["task"] = "x" * 48000
        tap.observe(self.directory, self.request, self.result, 1)
        with server.accept()[0] as client, client.makefile("rb") as source:
            self.assertEqual(collector.read_record(source)["state"], self.request["state"])

    def test_unsafe_observer_and_nonrouting_questions_are_ignored(self):
        tap.observe(self.directory, self.request, self.result, 1)
        server = self.listen()
        tap.observe(self.directory, {"questions": {"other": {}}}, self.result, 1)
        tap.observe(self.directory, {**self.request, "state": {**self.request["state"],
                                                   "task": "x" * tap.MAX_BYTES}}, self.result, 1)
        self.directory.chmod(0o755)
        tap.observe(self.directory, self.request, self.result, 1)
        with self.assertRaises(TimeoutError):
            server.accept()

    def test_exception_cannot_replace_reference_or_poison_cache(self):
        config = {"provider": "clef", "model": "clef-flash", "timeout": 2,
                  "endpoint": "http://127.0.0.1:8082/v1/systemone"}
        with mock.patch.object(jev, "load_clef_key", return_value="fixture"), \
             mock.patch.object(jev, "model_version", return_value="v1"), \
             mock.patch.object(jev, "CLEF_CACHE", jev.DecisionCache()), \
             mock.patch.object(jev.urllib.request, "build_opener") as opener, \
             mock.patch.object(tap, "observe", side_effect=RuntimeError) as observe:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(self.result).encode())
            for cached in (False, True):
                answer = jev.call_jev_routed(None, **self.request, config=config)
                self.assertEqual(answer["answers"], self.result["answers"])
                self.assertEqual(answer["decision_cache"]["hit"], cached)
            observe.assert_called_once()
            opener.return_value.open.assert_called_once()

    def test_disagreement_does_not_leak_input(self):
        row = collector.compare(self.worker, self.request, self.flash, 100)
        self.assertEqual((row["flash"], row["text"]), ("sol_medium", "astra_medium"))
        self.assertEqual((row["flash_lease"], row["text_lease"]), ("one_call", "tool_chain"))
        self.assertNotIn("do not log", json.dumps(row))
        self.assertNotIn("criteria", json.dumps(row))

    def test_compact_same_input_for_both_models_no_reference_or_counter_leak(self):
        from clef_compact import compact_state, questions, PROFILE
        source = self.native_frame("xhigh")
        bounds = source["state"]["effort_policy"]["effort_bounds"]
        source["state"]["effort_policy"]["feedback"] = {"route_statistics": [{"samples": 55}]}
        request = {"state": compact_state(source["state"]), "questions": questions(bounds, "xhigh")}
        labels = {"model": "sol", "effort": "xhigh", "lease": "one_call"}
        result = {"answers": {k: {"choice": v} for k, v in labels.items()}}
        server = self.listen()
        tap.observe(self.directory, request, result, 10, bounds=bounds)
        with server.accept()[0] as client, client.makefile("rb") as stream:
            frame = collector.read_record(stream)
        self.worker.infer.return_value["answers"] = {**result["answers"], "model": {"choice": "astra"}}
        row = collector.collect_frame(self.worker, frame)
        self.assertEqual(row["prompt"], PROFILE)
        self.assertEqual((row["flash"], row["text"]), ("sol_xhigh", "astra_xhigh"))
        self.worker.infer.assert_called_once_with(request)
        self.assertNotIn("route_statistics", json.dumps(request))
        self.assertNotIn("text_route_probability", row)
        self.assertNotIn("secret test text", json.dumps(row))
        frame["questions"]["model"]["criteria"]["other"] = "forged"
        with self.assertRaises(ValueError):
            collector.collect_frame(self.worker, frame)

    def native_frame(self, cap="medium"):
        bounds = jev.load_bounds(self.directory / "empty")
        return {"state": {"task": "secret test text", "effort_policy": {
                    "mode": "auto", "sol_effort_cap": cap, "effort_bounds": bounds}},
                "questions": jev.clef_questions("auto", cap, bounds),
                "flash": dict(self.flash), "flash_ms": 100.0}

    def test_collector_preserves_copy_and_scores_validated_choice(self):
        frame = self.native_frame()
        original = copy.deepcopy(frame)
        answer = self.worker.infer.return_value["answers"]["route"]
        answer.update(choice="astra_medium", probabilities={"sol_medium": .1, "sol_low": .1,
                                                         "astra_low": .1, "astra_medium": .7})
        row = collector.collect_frame(self.worker, frame)
        self.assertEqual(frame, original)
        body = self.worker.infer.call_args.args[0]
        self.assertEqual(set(body), {"state", "questions"})
        self.assertEqual(body["state"], original["state"])
        self.assertEqual(body["questions"]["lease"], original["questions"]["lease"])
        self.assertEqual(body["questions"]["route"], original["questions"]["route"])
        self.assertEqual((row["prompt"], row["sol_effort_cap"]), ("full", "medium"))
        self.assertEqual((row["flash"], row["text"]), ("sol_medium", "astra_medium"))
        self.assertEqual(row["text_route_probability"], .7)
        for forbidden in ("secret test text", "criteria", "task", "probabilities", "instructions"):
            self.assertNotIn(forbidden, json.dumps(row))
        answer["probabilities"]["astra_medium"] = float("nan")
        with self.assertRaises(ValueError):
            collector.collect_frame(self.worker, frame)

    def test_retired_or_unknown_menu_is_rejected_before_inference(self):
        for choice in ("luna_max", "other_low"):
            frame = self.native_frame()
            frame["questions"]["route"]["criteria"][choice] = "stale"
            with self.assertRaises(ValueError):
                collector.collect_frame(self.worker, frame)
            self.worker.infer.assert_not_called()

    def test_skips_remain_attributed_to_prompt(self):
        self.worker.infer.return_value = {"error": "context_limit"}
        row = collector.collect_frame(self.worker, self.native_frame())
        self.assertEqual(row["status"], "context_limit")
        self.assertEqual(row["prompt"], "full")
        self.assertNotIn("text_route_probability", row)

    def test_truncated_and_invalid_predictions_cannot_be_scored(self):
        with self.assertRaises(ValueError):
            collector.read_record(io.BytesIO(b'{"state": "partial"}'))
        self.worker.infer.return_value["answers"]["route"]["choice"] = "sol_max"
        with self.assertRaises(ValueError):
            collector.compare(self.worker, self.request, self.flash, 100)
        self.worker.infer.return_value = {"error": "context_limit"}
        row = collector.compare(self.worker, self.request, self.flash, 100)
        self.assertEqual(row["status"], "context_limit")
        self.assertNotIn("text", row)
