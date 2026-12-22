"""Exercise real adapter, wire, continuation, correction and joined grading with loopback fixtures."""
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))
import heldout_routing as bench
import heldout_transport as transport
import score_routing


@contextmanager
def edge():
    requests, decisions = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/systemone":
                choice = "astra_high" if decisions else "sol_medium"
                decisions.append(choice)
                answers = {"model": {"choice": choice.split("_")[0], "confidence": 1.0},
                           "effort": {"choice": choice.split("_")[1], "confidence": 1.0},
                           "lease": {"choice": "one_call", "confidence": 1.0}}
                if set(body["questions"]) == {"effort"}:
                    answers = {"effort": answers["effort"]}
                if set(body["questions"]) != set(answers):
                    self.send_error(400)
                    return
                data = json.dumps({"model": "fixture", "answers": answers}).encode()
                content = "application/json"
            else:
                requests.append(body)
                index = len(requests)
                name = "execute" if index == 1 else "finish"
                item = {"type": "function_call", "id": f"fc_{index}", "call_id": f"call_{index}", "name": name,
                        "arguments": json.dumps({"command": "pwd"} if index == 1 else {"summary": "Done"})}
                response = {"id": f"resp_{index}", "object": "response", "model": body["model"],
                            "reasoning": body["reasoning"], "output": [], "status": "in_progress"}
                events = [{"type": "response.created", "response": response},
                          {"type": "response.output_item.done", "output_index": 0, "item": item},
                          {"type": "response.completed", "response": {**response, "status": "completed", "output": [item],
                            "usage": {"input_tokens": 10, "output_tokens": 3, "cached_input_tokens": 4}}}]
                data = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
                content = "text/event-stream"
            self.send_response(200)
            self.send_header("Content-Type", content)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port, requests, decisions
        finally:
            server.shutdown()
            worker.join()


class Box:
    def __init__(self, *_):
        pass

    def start(self):
        pass

    def close(self):
        pass

    def exec(self, *_args, **_kwargs):
        return {"exit_code": 0, "output": "/app", "truncated": False, "timed_out": False}


class Comparison(unittest.TestCase):
    def test_adaptive_compares_same_model_at_catalog_ceiling_and_checks_revision(self):
        from test_adaptive_effort import catalog, configure
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            catalog(root, "future", ("quick", "medium", "high", "deepest"))
            configure(root, "future", max="high")
            profile = transport.adaptive_profile(root)
            self.assertEqual(transport.comparison_arms(profile)["fixed"], ("future", "high"))
            key = root / "caller-secret"
            key.write_text("fixture-secret")
            key.chmod(0o600)
            rows = []
            for arm in transport.comparison_arms(profile):
                with edge() as (port, requests, choices):
                    config = {"CLEF_MODEL": "fixture", "CLEF_ENDPOINT": f"http://127.0.0.1:{port}/v1/systemone",
                              "CLEF_API_KEY_FILE": str(key)}
                    with transport.endpoint(arm, root, gateway_port=port, classifier_env=config,
                                            profile=profile) as target:
                        calls = []
                        history = [bench.user_message("Run a check")]
                        for _ in range(2):
                            items, receipt = transport.request(target, {"input": history}, "scope", arm, 5, profile)
                            calls.append(receipt)
                            history.extend(items)
                            history.append({"type": "function_call_output", "call_id": items[0]["call_id"], "output": "done"})
                    self.assertEqual(len(choices), 1 if arm == "auto" else 0)
                    self.assertEqual([r["model"] for r in requests], ["future", "future"])
                    self.assertEqual({c["effort"] for c in calls}, {"medium" if arm == "auto" else "high"})
                    rows.append(dict(id=arm, arm=arm, case="same", repeat=1, first="PASS", eventual="PASS",
                                     calls=calls, elapsed_s=1, corrections=0))
            manifest = {"schedule": rows, "adaptive_effort": profile}
            unknown = score_routing.score(manifest, rows)
            self.assertIsNone(unknown["arms"]["auto"]["credits_per_verified_pass"])
            priced = score_routing.score(manifest, rows, [10, 1, 20])
            self.assertEqual(priced["arms"]["auto"]["cache_read_percent"], 40)
            self.assertEqual(priced["arms"]["fixed"]["credits_per_verified_pass"], 248 / 1e6)
            catalog(root, "future", ("quick", "medium", "high"), version="2")
            with self.assertRaises(transport.CheckError), transport.endpoint("fixed", root, profile=profile):
                self.fail("the comparison must be frozen again after a catalog change")

    def test_three_real_http_paths_through_tools_and_one_blind_correction(self):
        rows = []
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "instruction.md").write_text("Fix the human-readable date format.")
            (root / "caller-secret").write_text("fixture-secret")
            (root / "caller-secret").chmod(0o600)
            for arm, (model, effort) in transport.ARMS.items():
                with self.subTest(arm=arm), edge() as (port, requests, choices):
                    classifier = {"CLEF_MODEL": "fixture", "CLEF_ENDPOINT": f"http://127.0.0.1:{port}/v1/systemone",
                                  "CLEF_API_KEY_FILE": str(root / "caller-secret")}
                    with transport.endpoint(arm, root, gateway_port=port, classifier_env=classifier) as target:
                        if arm == "auto":
                            conn = http.client.HTTPConnection("127.0.0.1", target[0], timeout=3)
                            conn.request("GET", "/health")
                            health = json.load(conn.getresponse())
                            conn.close()
                            self.assertEqual(health["allowed_execution_models"], [transport.SOL, transport.ASTRA])
                        def send(payload, timeout):
                            return transport.request(target, payload, "fixture-key", arm, timeout)

                        grades = iter(("FAIL", "PASS"))
                        trial = {"id": arm, "case": "fixture", "repeat": 1, "arm": arm}
                        row = bench.run_trial({"task_dir": str(root)}, trial, root / arm, send, factory=Box,
                            capture=lambda *_: b"diff", verify=lambda *_: {"status": next(grades)})
                    self.assertEqual(row["infrastructure_error"], None)
                    self.assertEqual((row["first"], row["eventual"], row["corrections"]), ("FAIL", "PASS", 1))
                    self.assertEqual(len(requests), 3)
                    self.assertIn("function_call_output", [x.get("type") for x in requests[1]["input"]])
                    self.assertIn(bench.CORRECTION, json.dumps(requests[2]["input"]))
                    self.assertEqual({r["prompt_cache_key"] for r in requests}, {"fixture-key"})
                    if arm == "auto":
                        self.assertEqual(choices, ["sol_medium", "astra_high", "astra_high"])
                        self.assertEqual([c["model"] for c in row["calls"]], [transport.SOL, transport.ASTRA, transport.ASTRA])
                    else:
                        self.assertFalse(choices)
                        self.assertEqual({(c["model"], c["effort"]) for c in row["calls"]}, {(model, effort)})
                    rows.append(row)
        result = bench.report({"schedule": rows}, rows)
        self.assertEqual([p["eventual"] for p in result["paired_auto"]], ["tie", "tie"])
        self.assertEqual(result["paired_auto"][0]["auto_minus_fixed_input_tokens"], 0)

    def test_unknown_and_pending_are_distinct_from_a_quality_failure(self):
        trials = [{"id": a, "case": "fixture", "repeat": 1, "arm": a} for a in transport.ARMS]
        rows = [{**trials[0], "first": "FAIL", "eventual": "PASS", "elapsed_s": 4, "calls": []},
                {**trials[1], "first": "unknown", "eventual": "unknown", "elapsed_s": 1, "calls": []}]
        result = bench.report({"schedule": trials}, rows)
        self.assertEqual([p["eventual"] for p in result["paired_auto"]], ["unknown", "pending"])
        self.assertIsNone(bench.aggregate_usage([{"model": "a", "usage": {"input_tokens": 2}},
                                                {"model": "a", "usage": None}])["a"]["input_tokens"])

    def test_response_at_agent_deadline_grades_the_patch_and_keeps_missing_usage_unknown(self):
        schedule = [{"id": a, "case": "fixture", "repeat": 1, "arm": a} for a in transport.ARMS]
        receipt = {"model": transport.SOL, "effort": "high",
                   "usage": {"input_tokens": 50, "cached_input_tokens": 0, "output_tokens": 5}}
        for elapsed, expected in ((481, "PASS"), (10, "unknown")):
            with self.subTest(elapsed=elapsed), tempfile.TemporaryDirectory() as path:
                directory = Path(path)
                (directory / "instruction.md").write_text("Fix the provided issue.")
                clock = [0]
                def send(payload, timeout):
                    if clock[0] == 0:
                        clock[0] = 1
                        return [{"type": "function_call", "call_id": "c", "name": "execute",
                                 "arguments": '{"command":"pwd"}'}], receipt
                    clock[0] = elapsed
                    raise TimeoutError
                with patch.object(bench.time, "monotonic", side_effect=lambda: clock[0]):
                    row = bench.run_trial({"task_dir": path}, schedule[0], directory, send, factory=Box,
                                          capture=lambda *_: b"current patch", verify=lambda *_: {"status": "PASS"})
                self.assertEqual(row["eventual"], expected)
                self.assertEqual(row["requested_calls"], 2)
                self.assertEqual(len(row["calls"]), 1)
                self.assertEqual((directory / "attempt-1/patch.diff").exists(), expected == "PASS")
                scored = score_routing.score({"schedule": schedule}, [row])["trials"][0]
                self.assertGreater(scored["observed_credits"], 0)
                self.assertIsNone(scored["credits"])

    def test_credit_per_verified_pass_includes_failures_and_mixed_model_corrections(self):
        schedule = [{"id": f"{arm}-{rep}", "case": "fixture", "repeat": rep, "arm": arm}
                    for rep in (1, 2) for arm in ("auto", "luna", "sol")]
        usage = {"input_tokens": 100_000, "cached_input_tokens": 40_000, "output_tokens": 10_000}
        luna = {"model": "gpt-6-luna", "effort": "max", "usage": usage}
        sol = {"model": transport.SOL, "effort": "high", "usage": usage}
        rows = [{**t, "first": "FAIL", "eventual": "PASS" if t["repeat"] == 1 else "FAIL",
                 "elapsed_s": 14, "calls": {"auto": [luna, sol], "luna": [luna], "sol": [sol]}[t["arm"]]}
                for t in schedule]
        report = score_routing.score({"schedule": schedule}, rows)
        self.assertAlmostEqual(report["arms"]["auto"]["credits_per_verified_pass"], 2 * (0.285 + 5.6))
        self.assertAlmostEqual(report["paired_auto"][1]["auto_minus_fixed_credits"], 0.285)
        self.assertEqual(report["arms"]["auto"]["elapsed_seconds"], 28)
        rows[0]["infrastructure_error"] = "gateway HTTP 503"
        rows[1]["calls"] = [{**luna, "usage": {"input_tokens": 1}}]
        report = score_routing.score({"schedule": schedule}, rows[:-1])
        for arm in ("auto", "luna", "sol"):
            self.assertIsNone(report["arms"][arm]["credits_per_verified_pass"])
        self.assertIsNone(report["paired_auto"][0]["auto_minus_fixed_credits"])
        self.assertAlmostEqual(report["arms"]["auto"]["observed_credits"], 2 * (0.285 + 5.6))
        matched = report["matched_costs"]["luna"]
        self.assertEqual((matched["fully_priced_and_graded_pairs"], matched["scheduled_pairs"]), (1, 2))
        self.assertAlmostEqual(matched["auto"]["credits"], 0.285 + 5.6)
        self.assertIsNone(matched["auto"]["credits_per_verified_pass"])
        self.assertIsNone(report["matched_costs"]["sol"]["sol"]["credits"])

    def test_only_verifier_owned_missing_api_is_a_proven_build_failure(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            tests = root / "tests"
            tests.mkdir()
            logs = root / "logs"
            logs.mkdir()
            bench.swe.private_json(tests / "config.json", {"fail_to_pass": ["TestFeature"], "pass_to_pass": []})
            (tests / "test_patch.patch").write_text("+++ b/pkg/feature_test.go\n")
            bench.swe.private_json(logs / "output.json", {"tests": []})
            (logs / "reward.txt").write_text("0")
            checked = {"exit_code": 1, "timed_out": False}
            for source, expected in (("pkg/feature_test.go", "FAIL"), ("third_party/other_test.go", "unknown")):
                (logs / "run-script-stdout.txt").write_text(
                    f"{source}:10:3: undefined: Feature\nFAIL\texample/pkg [build failed]\n")
                grade = bench.swe.grade_evidence(root, logs, checked)
                self.assertEqual(grade["status"], expected)
                self.assertEqual(grade["missing"], ["TestFeature"])
            (logs / "run-script-stdout.txt").write_text("runtime: lfstack.push invalid packing\n")
            self.assertEqual(bench.swe.grade_evidence(root, logs, checked)["status"], "unknown")

    def test_missing_terminal_is_not_a_measurement(self):
        with self.assertRaisesRegex(ValueError, "terminal"):
            transport.read_stream(io.BytesIO(b'data: {"type":"response.created","response":{"model":"fixture"}}\n\n'))
