"""No generation or network required."""

import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

import native_effort as n


class NativeEffort(unittest.TestCase):
    def test_native_menu_and_context(self):
        history = []
        n.remember(history, "Review the proof.", "The key premise is uncertain.")
        n.remember(history, "2", "Should we accept the claim?")
        with patch.object(
            n,
            "classify",
            return_value={
                "answers": {"effort": {"choice": "extended"}, "assessment": {"choice": "pending"}}
            },
        ) as decide:
            self.assertEqual(
                n.select(
                    "fixture",
                    ["basic", "normal", "extended", "full"],
                    "normal",
                    "Your view?",
                    history,
                    "normal",
                    "extended",
                ),
                "extended",
            )
            state, questions = decide.call_args.args
            self.assertIn("Review the proof", state["active_task"])
            self.assertEqual(state["previous_proposal"], "Should we accept the claim?")
            self.assertEqual(list(questions["effort"]["criteria"]), ["normal", "extended"])

    def test_fallback_and_fixed(self):
        with patch.object(n, "classify", side_effect=TimeoutError) as decide:
            for levels in [[], ["a"], ["a", "a"], ["z", "b"]]:
                self.assertIsNone(n.select("m", levels, "a", "hello"))
            self.assertEqual(n.select("m", ["a", "b"], "a", "hello", minimum="b"), "b")
            decide.assert_not_called()
            self.assertIsNone(n.select("m", ["a", "b"], "a", "hello"))
            decide.assert_called_once()
        with patch.object(n, "classify", return_value={"answers": {"effort": {"choice": "other"}}}):
            self.assertIsNone(n.select("m", ["a", "b"], "a", "hello"))

    def test_loopback_only(self):
        with (
            patch.object(n, "local_secret", return_value="fixture"),
            patch.object(n.http.client, "HTTPConnection") as http,
        ):
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"decision_provider":"jev"}'
            with self.assertRaises(ValueError):
                n.classify({}, {})
            http.assert_called_once_with("127.0.0.1", 4319, timeout=5)
            body = json.loads(http.return_value.request.call_args.args[2])
            self.assertEqual(body["required_decision_provider"], "clef")
            http.return_value.close.assert_called_once()

    def test_pinned_agy_variant(self):
        with patch.object(
            n,
            "inspect_agy",
            side_effect=[
                {"id": "model-2-b", "effort": "b"},
                {"adjustable": True, "current": "b", "available": ["a", "b"]},
            ],
        ):
            self.assertEqual(n.agy_inventory(["--model", "model-2-b"]), ("model-2-b", "b", []))

    def test_two_turns_same_conversation(self):
        result = subprocess.CompletedProcess(
            [], 0, json.dumps(dict(status="SUCCESS", conversation_id="session", response="Ready."))
        )
        with (
            patch.object(n, "agy_inventory", return_value=("family", "a", ["a", "b"])),
            patch("builtins.input", side_effect=["Original prompt", "Do it", "/exit"]),
            patch.object(
                n,
                "classify",
                side_effect=[
                    {"answers": {"effort": {"choice": "b"}}},
                    {"answers": {"effort": {"choice": "a"}, "assessment": {"choice": "other"}}},
                ],
            ) as decide,
            patch.object(subprocess, "run", return_value=result) as run,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(n.main("agy", []), 0)
            self.assertEqual(
                run.call_args_list[0].args[0],
                [
                    "agy",
                    "--model",
                    "family",
                    "--effort",
                    "b",
                    "-p",
                    "Original prompt",
                    "--output-format",
                    "json",
                ],
            )
            self.assertEqual(
                run.call_args.args[0],
                [
                    "agy",
                    "--conversation",
                    "session",
                    "--model",
                    "family",
                    "--effort",
                    "a",
                    "-p",
                    "Do it",
                    "--output-format",
                    "json",
                ],
            )
            self.assertEqual(decide.call_args.args[0]["previous_proposal"], "Ready.")

    def test_doctor_probes_classifier_even_with_fixed_range(self):
        with (
            patch.object(n, "agy_inventory", return_value=("family", "a", ["a", "b"])),
            patch.object(n, "classify", side_effect=TimeoutError) as classify,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(n.main("agy", ["--doctor", "--minimum", "b", "--maximum", "b"]), 1)
            classify.assert_called_once()

    def test_explicit_override(self):
        for client in ("agy", "claude"):
            with (
                patch.object(n.os, "execvp", side_effect=SystemExit) as launch,
                self.assertRaises(SystemExit),
            ):
                n.main(client, ["--effort=medium", "-p", "hello"])
            launch.assert_called_once_with(client, [client, "--effort=medium", "-p", "hello"])
