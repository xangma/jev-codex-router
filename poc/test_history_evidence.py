"""Private session scans and effort comparisons using synthetic records only."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import history_evidence as history


SOL, ASTRA = history.ACTIVE
SINCE = history.timestamp("2025-01-01T00:00:00Z")
UNTIL = history.timestamp("2025-01-02T00:00:00Z")
SALT = b"x" * 32


def line(kind, **fields):
    return json.dumps(dict(timestamp=SINCE.isoformat(), type=kind, payload=fields)) + "\n"


def header(**kwargs):
    return line("session_meta", id="private-thread", source="cli", **kwargs)


def turn(key, effort="high", model=ASTRA, reported=ASTRA, trigger="composer",
         end="task_complete", extra="", user=True):
    started = line("event_msg", type="task_started", turn_id=key, turn_attribution={"turn_trigger": trigger})
    context = line("turn_context", turn_id=key, model=model, effort=effort, cwd="/private")
    message = line("response_item", type="message", role="user", content=["private content"]) if user else ""
    usage = line("token_usage_record", turn_id=key, model=reported, turn_token_usage={"output_tokens": 27})
    return started + context + message + extra + usage + line("event_msg", type=end, turn_id=key)


def check(code):
    return (line("response_item", type="function_call", name="exec_command", call_id="private-id",
                 arguments=json.dumps({"cmd": "python3 -B -m unittest private_tests"})) +
            line("response_item", type="function_call_output", call_id="private-id",
                 output=json.dumps(dict(exit_code=code, output="private output"))))


class HistoryEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.live = self.home / "sessions"
        self.live.mkdir()

    def snapshot(self, body):
        (self.live / "first.jsonl").write_text(header() + body)
        return history.scan(self.home, SINCE, UNTIL, SALT)

    def test_pseudonyms_and_adjacent_checks(self):
        snapshot = self.snapshot(turn("private-a", "medium", extra=check(1)) + turn("private-b", extra=check(0)))
        self.assertNotIn("private", json.dumps(snapshot))
        result = history.summarize([snapshot])
        self.assertEqual(result["repeated_checks"], {"effort_change fail -> pass": 1})
        self.assertEqual(result["transitions"]["effort_change"], {"pairs": 1, "both_checked": 1})
        self.assertEqual(result["models"][ASTRA]["efforts"]["high"]["median_output_tokens"], 27)

    def test_skip_non_user_and_incomplete_or_mixed_turns(self):
        for n, attrs in enumerate([{"parent_thread_id": "x"}, {"thread_source": "automation"},
                                   {"forked_from_id": "x"}, {"originator": "codex_exec"}]):
            (self.live / f"{n}.jsonl").write_text(header(**attrs) + turn("other"))
        mixed = line("turn_context", turn_id="mixed", model=ASTRA, effort="low")
        snap = self.snapshot(turn("a") + turn("abort", end="turn_aborted") +
                             turn("bot", trigger="automation") + turn("missing", user=False) +
                             turn("mixed", extra=mixed) + turn("b", "max") + turn("partial", end="pending"))
        self.assertEqual([t["previous"] for t in snap["turns"]], [None, None])
        self.assertEqual(snap["diagnostics"]["non_user_files"], 4)

    def test_separate_versions_auto_mismatches_and_unconfirmed_model(self):
        result = history.summarize([self.snapshot(
            turn("a", model=SOL, reported=None) + turn("b", model="jev/auto") +
            turn("c", model="gpt-6.1-sol") + turn("d", reported=SOL) + turn("e"))])
        self.assertEqual(result["current_turns"], 2)
        self.assertEqual(result["models"][SOL]["usage_model"], {"missing": 1})
        self.assertEqual(result["excluded"], dict(auto=1, other_models=1, ambiguous=1))
        self.assertEqual(result["transitions"]["model_change"]["pairs"], 0)

    def test_interrupted_records_and_time_boundaries(self):
        interrupted = turn("a") + '{"type":"event_msg","payload":{"type":"task_started"' + "\n"
        outside = turn("c").replace(SINCE.isoformat(), UNTIL.isoformat())
        snap = self.snapshot(interrupted + turn("b", "medium") + outside)
        self.assertEqual(snap["diagnostics"]["malformed"], 1)
        self.assertEqual([t["previous"] for t in snap["turns"]], [None, None])
        with self.assertRaises(ValueError):
            history.timestamp("2025-01-01")

    def test_duplicate_conflict_and_scope(self):
        first = self.snapshot(turn("a") + turn("b"))
        self.assertEqual(history.summarize([first, first])["duplicate_rows"], 2)
        other = self.snapshot(turn("a", "max"))
        result = history.summarize([first, other])
        self.assertEqual((result["conflicting_ids"], result["current_turns"]), (1, 1))
        for field in ("since", "until", "scope"):
            with self.assertRaises(ValueError):
                history.summarize([first, {**other, field: "other"}])

    @unittest.skipUnless(shutil.which("zstd"), "zstd CLI needed to create synthetic fixture")
    def test_archived_resume_is_a_separate_segment(self):
        archived = self.home / "archived_sessions"
        archived.mkdir()
        raw = (header() + turn("a", "low", SOL, SOL)).encode()
        (archived / "old.jsonl.zst").write_bytes(subprocess.check_output(["zstd", "-cq"], input=raw))
        snap = self.snapshot(turn("b"))
        self.assertEqual(snap["diagnostics"]["compressed"], 1)
        self.assertEqual([t["previous"] for t in snap["turns"]], [None, None])
        self.assertEqual(history.summarize([snap])["current_turns"], 2)

    def test_reject_uncertain_check_results(self):
        def detect(cmd, text):
            return history.check({"name": "exec_command", "arguments": json.dumps({"cmd": cmd})},
                                 text, "/work", SALT)
        for cmd, text in (("pytest", "tests passed"), ("pytest", "Ran 0 tests in 0.3s\nOK"),
                          ("pytest", "permission denied\n1 failed in 1.0s"),
                          ("pytest | tail", {"exit_code": 0}), ("echo pytest", "1 passed in 0.5s"),
                          ("ruff check .", "1 passed in 0.5s")):
            self.assertIsNone(detect(cmd, text))
        self.assertEqual(detect("pytest", "1 failed, 2 passed in 0.4s")[-2:], ["summary", "fail"])
        self.assertEqual(detect("pytest", [{"text": "1 passed in 0.4s"}])[-2:], ["summary", "pass"])


if __name__ == "__main__":
    unittest.main()
