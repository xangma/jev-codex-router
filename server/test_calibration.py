import contextlib
import io
import json
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))
import calibrate_clef as calibration
from routing_policy import LUNA  # Historical receipts only
import calibration_routes as routes
from calibration_fixtures import CASES


def row(case="a", model=LUNA, effort="low", repeat=0, success=True, cost=0.01):
    return {"case_id": case, "model": model, "effort": effort, "repeat": repeat,
            "success": success, "status": "finished", "api_equivalent_usd": cost}


class CalibrationTests(unittest.TestCase):
    def fake_codex(self, directory, terminal="completed", delay=0):
        path = directory / "fake-codex"
        path.write_text("#!/usr/bin/env python3\nimport json, pathlib, subprocess, sys, time\n"
                        "if '--version' in sys.argv:\n    print('fake-codex 1')\n    sys.exit(0)\n"
                        "if 'sandbox' in sys.argv:\n    sys.exit(subprocess.run(sys.argv[sys.argv.index('--') + 1:]).returncode)\n"
                        f"time.sleep({delay})\n"
                        "workspace = pathlib.Path(sys.argv[sys.argv.index('-C') + 1])\n"
                        "target = workspace / 'greeting.py'\n"
                        "target.write_text(target.read_text().replace('usr', 'user'))\n"
                        f"print(json.dumps({{'type': 'turn.{terminal}', 'usage': {{'input_tokens': 20, 'cached_input_tokens': 10, 'output_tokens': 5}}}}))\n")
        path.chmod(0o700)
        return path

    def test_unfixed_fixtures_all_fail_independent_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for case in CASES:
                with self.subTest(case=case["id"]):
                    target = Path(tmp) / case["id"]
                    target.mkdir()
                    workspace = target / "workspace"
                    calibration.materialize(case, workspace)
                    self.assertFalse(calibration.verify(case, workspace, target))
                    self.assertNotEqual((target / "check.py").parent, workspace)
                    self.assertEqual((target / "verification.log").stat().st_mode & 0o777, 0o600)

    def test_correct_edit_passes_checker(self):
        case = CASES[0]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            workspace = target / "workspace"
            calibration.materialize(case, workspace)
            path = workspace / "greeting.py"
            path.write_text(path.read_text().replace("usr", "user"))
            self.assertTrue(calibration.verify(case, workspace, target))

    def test_all_checkers_accept_contract_conforming_implementations(self):
        references = {
            "rename": "def greet(user):\n    return 'Hello, ' + user\ndef example():\n    return greet(user='Ada')\n",
            "duration": """import re
def parse_duration(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+:[0-9]{2}(?::[0-9]{2})?', value):
        raise ValueError('format')
    parts = list(map(int, value.split(':')))
    if any(part >= 60 for part in parts[1:]):
        raise ValueError('range')
    total = 0
    for part in parts:
        total = total * 60 + part
    return total
""",
            "dry_run_followup": """import json
from pathlib import Path
def publish(raw, target, dry_run=False):
    value = json.loads(raw)
    if not dry_run:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw)
    return value
""",
            "pagination": """def page(rows, cursor=None, limit=2):
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError('limit')
    if limit <= 0:
        raise ValueError('limit')
    key = lambda row: (row['timestamp'], row['id'])
    selected = [row for row in sorted(rows, key=key) if cursor is None or key(row) > cursor][:limit]
    return selected, key(selected[-1]) if selected else cursor
""",
            "recovery_graph": """def can_recover(actions, available, goal):
    resources = set(available)
    while True:
        before = set(resources)
        for action in actions:
            if all(item in resources for item in action['requires']):
                resources.update(action['provides'])
        if before == resources:
            return goal in resources
""",
            "atomic_batch": """def apply_batch(store, updates):
    staged = []
    for key, value in updates:
        if not isinstance(key, str) or not key:
            raise ValueError('key')
        staged.append((key, value))
    store.update(staged)
    return len(staged)
""",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for case in CASES:
                with self.subTest(case=case["id"]):
                    target = Path(tmp) / case["id"]
                    target.mkdir()
                    workspace = target / "workspace"
                    calibration.materialize(case, workspace)
                    (workspace / next(iter(case["files"]))).write_text(references[case["id"]])
                    self.assertTrue(calibration.verify(case, workspace, target))

    def test_plan_never_executes_or_creates_output(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(calibration.subprocess, "Popen") as spawn:
            target = Path(tmp) / "run"
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(calibration.main(["plan", "--output", str(target)]), 0)
            self.assertEqual(json.loads(output.getvalue())["runs"], 18)
            spawn.assert_not_called()
            self.assertFalse(target.exists())

    def test_live_consent_and_run_budget_required(self):
        for args in [["run"], ["run", "--live", "--max-runs", "1"], ["plan", "--cases", "nope"]]:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    calibration.main(args)

    def test_only_active_native_executors_can_be_scheduled(self):
        self.assertEqual(calibration.DEFAULT_PAIRS, [
            ("gpt-6.2-sol", "low"), ("gpt-6.2-sol", "high"), ("gpt-6.3-astra", "high")])
        for model in ("gpt-6-luna", "jev/auto", "gpt-6.2-astra"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                calibration.main(["plan", "--pairs", model + ":low"])
            with self.assertRaises(ValueError):
                calibration.command("codex", Path("/fixture"), model, "low")

    def test_native_sandbox_command_excludes_auto_and_user_config(self):
        command = calibration.command("codex", Path("/fixture"), calibration.SOL, "xhigh")
        self.assertIn("--ignore-user-config", command)
        self.assertIn("--ephemeral", command)
        self.assertIn("workspace-write", command)
        self.assertIn("sandbox_workspace_write.network_access=false", command)
        self.assertIn('model_provider="openai"', command)
        self.assertIn('model_reasoning_effort="xhigh"', command)
        self.assertNotIn("jev/auto", command)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
        with patch.dict(calibration.os.environ, {"OPENAI_API_KEY": "fake", "CODEX_API_KEY": "fake", "OPENAI_BASE_URL": "https://invalid"}):
            env = calibration.native_environment()
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("CODEX_API_KEY", env)
            self.assertNotIn("OPENAI_BASE_URL", env)

    def test_followup_preserves_task_and_proposal(self):
        prompt = calibration.prompt(CASES[2])
        self.assertIn("Invalid JSON", prompt)
        self.assertIn("guarded write_text", prompt)
        self.assertIn("Please finish", prompt)

    def test_usage_does_not_assume_missing_cache_is_zero(self):
        for usage in [{"input_tokens": 20, "output_tokens": 5},
                      {"input_tokens": 20, "cached_input_tokens": 21, "output_tokens": 5},
                      {"input_tokens": True, "cached_input_tokens": 0, "output_tokens": 5}]:
            metrics = calibration.usage_from_events(json.dumps({"type": "turn.completed", "usage": usage}))
            self.assertEqual(metrics["completed_turns"], 1)
            self.assertIsNone(metrics["usage"])

    def test_usage_and_failed_tool_count(self):
        usage = {"input_tokens": 20, "cached_input_tokens": 10, "output_tokens": 5}
        events = "\n".join(json.dumps(event) for event in [
            {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 1}},
            {"type": "turn.completed", "usage": usage}])
        metrics = calibration.usage_from_events(events)
        self.assertEqual(metrics["usage"], usage)
        self.assertEqual(metrics["failed_commands"], 1)
        self.assertAlmostEqual(calibration.api_cost(LUNA, usage), 0.0000036)

    def test_pilot_or_partial_matrix_never_produces_winner(self):
        pairs = [(LUNA, "low"), (calibration.SOL, "xhigh")]
        for rows in [[row()], [row(), row(model=calibration.SOL, effort="xhigh")]]:
            result = calibration.summarize(rows, pairs)["cases"][0]
            self.assertFalse(result["matched_minimum_repeats"])
            self.assertIsNone(result["observed_cheapest_successful_pair"])

    def test_complete_matrix_uses_actual_success_and_observed_cost(self):
        pairs = [(LUNA, "low"), (calibration.SOL, "xhigh")]
        rows = [row(repeat=i, success=i != 1) for i in range(3)]
        rows += [row(model=calibration.SOL, effort="xhigh", repeat=i, cost=0.1) for i in range(3)]
        result = calibration.summarize(rows, pairs)["cases"][0]
        self.assertTrue(result["matched_minimum_repeats"])
        self.assertEqual(result["observed_cheapest_successful_pair"], {"model": calibration.SOL, "effort": "xhigh"})
        rows[4]["api_equivalent_usd"] = None
        self.assertIsNone(calibration.summarize(rows, pairs)["cases"][0]["observed_cheapest_successful_pair"])

    def test_private_plan_cannot_overwrite_existing_campaign(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            calibration.private_json(path, {"a": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                calibration.private_json(path, {"a": 2})

    def test_route_check_uses_canonical_context_and_obeys_cap(self):
        bounds = {"astra": {"min": "low", "max": "max"}, "sol": {"min": "low", "max": "max"}}
        request = routes.request_for_case(CASES[4], bounds, "high")
        self.assertEqual(request["required_decision_provider"], "clef")
        self.assertIn("normal access", request["state"]["task"])
        self.assertIn("snapshot", request["state"]["previous_proposal"])
        self.assertNotIn("sol_xhigh", request["questions"]["route"]["criteria"])
        self.assertIn("astra_low", request["questions"]["route"]["criteria"])
        self.assertEqual(bounds["astra"]["min"], "low")

    def test_local_ask_sends_protected_credential_only_to_loopback(self):
        connection = MagicMock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = b'{"answers":{}}'
        with patch.object(routes.http.client, "HTTPConnection", return_value=connection) as connect, \
             patch.object(routes.jev, "local_secret", return_value="synthetic-credential"):
            self.assertEqual(routes.local_json("POST", "/ask", {"state": {}}), {"answers": {}})
        connect.assert_called_once_with("127.0.0.1", 4319, timeout=90)
        self.assertEqual(connection.request.call_args.args[3]["Authorization"], "Bearer synthetic-credential")
        connection.close.assert_called_once()

    def test_local_ask_fails_closed_without_credentials(self):
        connection = MagicMock()
        with patch.object(routes.http.client, "HTTPConnection", return_value=connection), \
             patch.object(routes.jev, "local_secret", return_value=""), self.assertRaises(ValueError):
            routes.local_json("POST", "/ask", {"state": {}})
        connection.request.assert_not_called()
        connection.close.assert_called_once()

    def test_unmeasured_route_not_mapped_to_nearest_tested_pair(self):
        result = routes.outcomes_for_route([row()], "a", calibration.SOL, "high")
        self.assertEqual(result["coverage"], "unmeasured_pair")
        self.assertEqual(result["observed_runs"], 0)

    def test_duplicate_repeats_cannot_inflate_evidence(self):
        with self.assertRaises(ValueError):
            calibration.summarize([row(), row(), row()], [(LUNA, "low")])

    def test_checker_recheck_cannot_change_task_or_original_result(self):
        case = CASES[0]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plan = {"fixture_sha256": calibration.digest([case]), "campaign_sha256": "campaign",
                    "cases": [case["id"]], "pairs": [[LUNA, "low"]]}
            calibration.private_json(directory / "plan.json", plan)
            calibration.private_json(directory / "fixtures.json", [case])
            target = directory / f"{case['id']}-{LUNA}-low-0"
            target.mkdir()
            calibration.materialize(case, target / "workspace")
            result = {**row(case=case["id"], success=False), "campaign_sha256": "campaign",
                      "completed": True, "behavioral_pass": False}
            calibration.private_json(target / "result.json", result)
            changed = {**case, "input": [{"role": "user", "content": "A different task"}]}
            with patch.object(calibration, "CASES", [changed]), self.assertRaises(ValueError):
                calibration.recheck(directory)
            path = target / "workspace" / "greeting.py"
            path.write_text(path.read_text().replace("usr", "user"))
            with contextlib.redirect_stdout(io.StringIO()):
                calibration.recheck(directory)
            audit = json.loads(next(directory.glob("recheck-*/audit.json")).read_text())
            self.assertTrue(audit["rows"][0]["success"])
            self.assertFalse(audit["rows"][0]["original_success"])
            self.assertEqual(json.loads((target / "result.json").read_text()), result)

    def test_fake_cli_runs_whole_workflow_and_records_private_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            fake = self.fake_codex(directory)
            output = directory / "campaign"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(calibration.main(["run", "--live", "--cases", "rename", "--pairs",
                    f"{calibration.ASTRA}:low", "--max-runs", "1", "--codex", str(fake), "--output", str(output)]), 0)
            plan, rows = calibration.campaign_rows(output)
            self.assertEqual(plan["codex_version"], "fake-codex 1")
            self.assertTrue(rows[0]["success"])
            self.assertIsNone(rows[0]["account_quota_cost"])
            self.assertTrue((output / "fixtures.json").exists())
            for path in [output / "plan.json", next(output.glob("*/result.json")), next(output.glob("*/events.jsonl"))]:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_correct_artifact_without_completed_turn_is_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            fake = self.fake_codex(directory, terminal="failed")
            result = calibration.run_one(CASES[0], calibration.ASTRA, "low", 0, directory / "run", str(fake), 5)
            self.assertTrue(result["behavioral_pass"])
            self.assertFalse(result["completed"])
            self.assertFalse(result["success"])

    def test_timeout_stops_executor_and_never_counts_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            fake = self.fake_codex(directory, delay=10)
            result = calibration.run_one(CASES[0], calibration.ASTRA, "low", 0, directory / "run", str(fake), 0.1)
            self.assertEqual(result["status"], "timeout")
            self.assertFalse(result["success"])

    def test_artifacts_cannot_be_written_into_a_git_checkout(self):
        with self.assertRaises(ValueError):
            calibration.output_outside_repository(calibration.ROOT / "private-results")

    def test_grader_launch_error_is_not_a_behavioral_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            workspace = directory / "workspace"
            calibration.materialize(CASES[0], workspace)
            refusal = calibration.subprocess.CompletedProcess([], 2, stdout="", stderr="launcher error")
            with patch.object(calibration.subprocess, "run", return_value=refusal):
                outcome = calibration.verification_outcome(CASES[0], workspace, directory, "codex")
            self.assertEqual(outcome, {"passed": False, "status": "execution_error"})

    def test_early_process_exit_cannot_pass_checker(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            workspace = directory / "workspace"
            calibration.materialize(CASES[0], workspace)
            (workspace / "greeting.py").write_text("raise SystemExit(0)\n")
            outcome = calibration.verification_outcome(CASES[0], workspace, directory)
            self.assertFalse(outcome["passed"])
            self.assertEqual(outcome["status"], "failed")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("codex"), "Requires macOS Codex sandbox")
    def test_actual_sandbox_accepts_positive_control_and_blocks_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            workspace = directory / "workspace"
            calibration.materialize(CASES[0], workspace)
            path = workspace / "greeting.py"
            path.write_text(path.read_text().replace("usr", "user"))
            case = {**CASES[0], "checks": CASES[0]["checks"] + """
import socket
try:
    connection = socket.create_connection(('127.0.0.1', 4319), timeout=1)
except OSError as error:
    assert error.errno in (1, 13), repr(error)
else:
    connection.close()
    raise AssertionError('grader network was not blocked')
"""}
            self.assertEqual(calibration.verification_outcome(case, workspace, directory, "codex"),
                             {"passed": True, "status": "passed"})


if __name__ == "__main__":
    unittest.main()
