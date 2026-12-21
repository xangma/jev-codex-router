import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))
import calibrate_clef as calibration
from routing_policy import LUNA  # Historical receipts only

SESSION = "01234567-1234-1234-1234-123456789abc"


class ContinuationTests(unittest.TestCase):
    def test_resume_command_preserves_explicit_configuration(self):
        argv = calibration.command("codex", Path("/fixture"), calibration.SOL, "xhigh", True, SESSION)
        self.assertEqual(argv[-3:], ["resume", SESSION, "-"])
        self.assertNotIn("--ephemeral", argv)
        self.assertIn("workspace-write", argv)
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertIn("--ignore-user-config", argv)

    def test_thread_id_is_exact_and_unambiguous(self):
        event = json.dumps({"type": "thread.started", "thread_id": SESSION})
        self.assertEqual(calibration.thread_id(event), SESSION)
        for value in ["garbage", event + "\n" + event, json.dumps({"type": "thread.started", "thread_id": "--last"})]:
            self.assertIsNone(calibration.thread_id(value))

    def trial(self, tmp, second_id=SESSION, first_error=False, passes=False):
        directory = Path(tmp)
        auth = directory / "login"
        auth.mkdir()
        (auth / "auth.json").write_text("{}")
        case = {**calibration.SMOKE_CASES[0], "correction": "Please finish the original request."}
        calls = []

        def execute(argv, text, workspace, target, timeout, env):
            calls.append((argv, text, env))
            if len(calls) == 2 or passes:
                path = workspace / "greeting.py"
                path.write_text(path.read_text().replace("usr", "user"))
            terminal = "failed" if first_error else "completed"
            return "finished", "\n".join(json.dumps(event) for event in [
                {"type": "thread.started", "thread_id": SESSION if len(calls) == 1 else second_id},
                {"type": "turn." + terminal, "usage": {"input_tokens": 20, "cached_input_tokens": 10, "output_tokens": 5}},
            ])

        # Grader is still real; only executor and sandbox launcher are substituted.
        verifier = calibration.verification_outcome
        with patch.dict(calibration.os.environ, {"CODEX_HOME": str(auth)}), \
             patch.object(calibration, "execute", side_effect=execute), \
             patch.object(calibration, "verification_outcome", side_effect=lambda c, w, d, codex: verifier(c, w, d)):
            result = calibration.run_one(case, calibration.ASTRA, "low", 0, directory / "trial", "codex", 5, 1)
        return result, calls

    def test_failed_completed_task_is_resumed_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, calls = self.trial(tmp)
            self.assertFalse(result["first_pass_success"])
            self.assertTrue(result["success"])
            self.assertEqual(result["correction_turns"], 1)
            self.assertEqual(result["usage"]["input_tokens"], 40)
            self.assertEqual(calls[1][0][-3:], ["resume", SESSION, "-"])
            self.assertEqual(calls[1][1], "Please finish the original request.")
            self.assertNotIn("checks", calls[1][1])
            self.assertEqual(calls[0][2]["CODEX_HOME"], calls[1][2]["CODEX_HOME"])
            self.assertTrue((Path(tmp) / "trial/workspace-snapshot/greeting.py").exists())
            self.assertIn("usr", (Path(tmp) / "trial/workspace-snapshot/greeting.py").read_text())
            self.assertNotIn("usr", (Path(tmp) / "trial/turn-1/workspace-snapshot/greeting.py").read_text())

    def test_wrong_resumed_session_is_infrastructure_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.trial(tmp, second_id="11111111-1234-1234-1234-123456789abc")
            self.assertEqual(result["status"], "execution_error")
            self.assertFalse(result["success"])

    def test_no_correction_after_success_or_transport_error(self):
        for options in [{"passes": True}, {"first_error": True}]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                result, calls = self.trial(tmp, **options)
                self.assertEqual(len(calls), 1)
                self.assertEqual(result["correction_turns"], 0)
                if options.get("first_error"):
                    self.assertIsNone(result["usage"])
                    self.assertIsNone(result["api_equivalent_usd"])

    def test_error_after_completed_turn_does_not_make_total_cost_known(self):
        usage = {"input_tokens": 20, "cached_input_tokens": 10, "output_tokens": 5}
        events = "\n".join(json.dumps(item) for item in [
            {"type": "turn.completed", "usage": usage}, {"type": "turn.failed"}])
        self.assertIsNone(calibration.usage_from_events(events)["usage"])

    def test_budget_includes_possible_corrections(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            calibration.main(["plan", "--cases", "rename", "--max-runs", "3", "--max-corrections", "1", "--max-calls", "3"])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            calibration.main(["plan", "--cases", "rename", "--max-runs", "3", "--max-corrections", "1", "--max-calls", "6"])
        self.assertEqual(json.loads(output.getvalue())["max_executor_turns"], 6)

    def test_spoofed_marker_and_premature_exit_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            workspace = target / "workspace"
            calibration.materialize(calibration.SMOKE_CASES[0], workspace)
            (workspace / "greeting.py").write_text("print('__calibration_passed__')\nraise SystemExit(0)\n")
            case = {**calibration.SMOKE_CASES[0], "checks": "import greeting\nassert False\n"}
            self.assertFalse(calibration.verify(case, workspace, target))

    def test_reading_marker_does_not_allow_os_exit_to_skip_assertions(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            workspace = target / "workspace"
            calibration.materialize(calibration.SMOKE_CASES[0], workspace)
            (workspace / "greeting.py").write_text("import os,re,sys\nfrom pathlib import Path\n"
                "source=Path(sys.argv[0]).read_text()\n"
                "print(re.search(r'__calibration_passed_[a-f0-9]+__', source)[0], flush=True)\n"
                "os._exit(0)\n")
            case = {**calibration.SMOKE_CASES[0], "checks": "import greeting\nassert False\n"}
            self.assertFalse(calibration.verify(case, workspace, target))

    def test_snapshot_rejects_links_to_mutable_live_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "value.txt").write_text("before")
            (workspace / "alias").symlink_to("../workspace/value.txt")
            self.assertFalse(calibration.snapshot_workspace(workspace, root / "snapshot"))
            self.assertFalse((root / "snapshot").exists())
            (workspace / "alias").unlink()
            self.assertTrue(calibration.snapshot_workspace(workspace, root / "snapshot"))
            (workspace / "value.txt").write_text("after")
            self.assertEqual((root / "snapshot/value.txt").read_text(), "before")

    def test_grader_environment_excludes_unrelated_credentials(self):
        with patch.dict(calibration.os.environ, {"JEV_API_KEY": "fake", "AWS_SECRET_ACCESS_KEY": "fake", "HOME": "/home/test"}):
            env = calibration.native_environment()
            self.assertNotIn("JEV_API_KEY", env)
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
            self.assertEqual(env["HOME"], "/home/test")

    def test_recheck_updates_single_turn_without_snapshot_and_rejects_missing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = calibration.SMOKE_CASES[0]
            calibration.private_json(root / "plan.json", {"fixture_sha256": calibration.digest([case]),
                "campaign_sha256": "a", "cases": [case["id"]], "pairs": [[LUNA, "low"]], "max_corrections": 1})
            calibration.private_json(root / "fixtures.json", [case])
            target = root / f"rename-{LUNA}-low-0"
            target.mkdir()
            calibration.materialize(case, target / "workspace")
            path = target / "workspace/greeting.py"
            path.write_text(path.read_text().replace("usr", "user"))
            row = {"case_id": "rename", "model": LUNA, "effort": "low", "repeat": 0,
                "campaign_sha256": "a", "status": "finished", "completed": True, "behavioral_pass": False,
                "success": False, "first_pass_success": False, "turns": [{"turn": 0, "completed": True, "success": False}]}
            calibration.private_json(target / "result.json", row)
            with contextlib.redirect_stdout(io.StringIO()):
                calibration.recheck(root)
            audit = json.loads(next(root.glob("recheck-*/audit.json")).read_text())
            self.assertTrue(audit["rows"][0]["first_pass_success"])
            self.assertTrue(audit["rows"][0]["turns"][0]["success"])
            self.assertFalse(audit["rows"][0]["feedback_policy_aligned"])
            row["turns"].append({"turn": 1, "completed": True, "success": True})
            (target / "result.json").write_text(json.dumps(row))
            later = target / "turn-1"
            later.mkdir()
            calibration.materialize(case, later / "workspace-snapshot")
            published = list(root.glob("recheck-*/audit.json"))
            with self.assertRaises(ValueError):
                calibration.recheck(root)
            self.assertEqual(list(root.glob("recheck-*/audit.json")), published)

    def test_changed_feedback_prevents_eventual_success_winner(self):
        rows = [{"case_id": "a", "model": LUNA, "effort": "low", "repeat": i,
                 "success": True, "status": "finished", "api_equivalent_usd": 0.01,
                 "feedback_policy_aligned": False} for i in range(3)]
        summary = calibration.summarize(rows, [(LUNA, 'low')])['cases'][0]
        self.assertTrue(summary['matched_minimum_repeats'])
        self.assertFalse(summary['feedback_policy_aligned'])
        self.assertIsNone(summary['observed_cheapest_successful_pair'])


if __name__ == "__main__":
    unittest.main()
