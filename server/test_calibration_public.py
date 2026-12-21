"""Synthetic public importer tests: no network, models or private data."""

from contextlib import redirect_stderr
from dataclasses import replace
import gzip
import hashlib
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))
import calibration_public as public


def fixture():
    blobs = {}
    runs = []
    for number, model in enumerate(public.MODELS):
        run_id = f"run-{number}"
        profile = {"runId": run_id, "profileId": "pi", "modelId": model, "harnessId": "pi",
                   "model": f"openai-codex/{model}", "modelFamily": model, "modelVersion": model,
                   "thinking": "low", "provider": "openai-codex", "agentFamily": "pi",
                   "agentVersion": "0.87.1", "harnessFamily": "pi-default", "harnessVersion": "0.87.1",
                   "adapterVersion": "1", "transport": "harness-native", "harnessKind": "pi-default",
                   "sourceCommit": None, "configurationHash": str(number + 1) * 64}
        config = {key: profile[key] for key in profile if key not in ("profileId", "modelId", "harnessId", "sourceCommit")}
        config.update(configurationId="pi/default", tools=["default"], extensions=[], rules=[],
                      runtimeFlags=["thinking=low"], environment=[], configurationLabels=["harness/pi-default"])
        trial = {"runId": run_id, "trialId": "task__pi", "profileId": "pi", "modelId": model,
                 "harnessId": "pi", "taskId": "task", "fixtureSha256": "f" * 64,
                 "firstExactPassed": bool(number), "finalExactPassed": True,
                 "infrastructureFailure": None, "rounds": 1}
        round_row = {"runId": run_id, "trialId": "task__pi", "roundId": "task__pi::0", "round": 0,
                     "exactPassed": bool(number), "normalizedPassed": True, "timedOut": False,
                     "providerFailure": None, "exitCode": 0, "seconds": 1.25,
                     "costUsd": None, "inputTokens": None, "outputTokens": 10,
                     "cacheReadTokens": None, "cacheWriteTokens": 0, "totalTokens": None,
                     "toolCallsObserved": True, "prompt": "must not be exported"}
        run = {"runId": run_id, "contract": "explicit-edit-v1", "taskSetSha256": "a" * 64,
               "verifierSha256": "b" * 64, "manifestSha256": "c" * 64,
               "completeness": {"eofClassification": "complete", "unknownDifferences": 0},
               "definitions": {"harnesses": [{"id": "pi", "version": "0.87.1", "sourceHash": "d" * 64}]},
               "files": {}}
        for kind, rows in (("profiles", [profile]), ("configurations", [config]),
                           ("trials", [trial]), ("rounds", [round_row])):
            data = gzip.compress(("\n".join(json.dumps(row) for row in rows) + "\n").encode())
            path = f"data/{kind}/{run_id}.jsonl.gz"
            blobs[path] = data
            run["files"][kind] = {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        runs.append(run)
    blobs["dataset-index.json"] = json.dumps({"schemaVersion": 1, "runs": runs}).encode()
    return blobs


def mutate(blobs, run_number, kind, callback):
    index = json.loads(blobs["dataset-index.json"])
    file = index["runs"][run_number]["files"][kind]
    rows = [json.loads(line) for line in gzip.decompress(blobs[file["path"]]).splitlines()]
    callback(rows)
    data = gzip.compress(("\n".join(json.dumps(row) for row in rows) + "\n").encode())
    blobs[file["path"]] = data
    file.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    blobs["dataset-index.json"] = json.dumps(index).encode()


def run_import(blobs, limits=None):
    calls = []

    def fetch(url, cap):
        calls.append(url)
        path = url.split(f"/{public.REVISION}/", 1)[1]
        return blobs[path]

    client = public.PublicClient(fetch=fetch, limits=limits,
        index_sha256=hashlib.sha256(blobs["dataset-index.json"]).hexdigest())
    return public.import_public(client), calls


class PublicImportTests(unittest.TestCase):
    def test_matched_outcomes_identity_null_metrics_and_whitelist(self):
        report, calls = run_import(fixture())
        self.assertEqual(len(report["comparisons"]), 1)
        comparison = report["comparisons"][0]
        self.assertEqual(comparison["outcomes"]["first"]["passes"], dict(zip(public.MODELS, (0, 1))))
        self.assertEqual(comparison["outcomes"]["final"]["paired_denominator"], 1)
        record = report["records"][0]
        self.assertEqual(record["identity"]["model"], "openai-codex/gpt-6-luna")
        self.assertEqual(record["trials"][0]["fixtureSha256"], "f" * 64)
        self.assertIsNone(record["trials"][0]["metrics"][0]["costUsd"])
        self.assertIsNone(record["trials"][0]["metrics"][0]["totalTokens"])
        self.assertNotIn("must not be exported", json.dumps(report))
        self.assertTrue(all(url.startswith("https://huggingface.co/") for url in calls))
        self.assertEqual(report["gaps"]["models_without_codex_cli_coverage"], list(public.MODELS))
        self.assertIn("high", report["gaps"]["sol_missing_higher_efforts"])

    def test_mismatched_recipes_do_not_pair(self):
        for field, value in (("thinking", "high"), ("provider", "other"),
                             ("harnessFamily", "codex-cli-default"), ("harnessVersion", "9"),
                             ("agentVersion", "9"), ("adapterVersion", "9"), ("transport", "other")):
            with self.subTest(field=field):
                blobs = fixture()
                for kind in ("profiles", "configurations"):
                    mutate(blobs, 1, kind, lambda rows: rows[0].update({field: value}))
                self.assertEqual(run_import(blobs)[0]["comparisons"], [])
        blobs = fixture()
        mutate(blobs, 1, "configurations", lambda rows: rows[0].update(tools=["bash"]))
        self.assertEqual(run_import(blobs)[0]["comparisons"], [])

    def test_mismatched_tasks_fixtures_and_benchmark_hashes_do_not_pair(self):
        for field, value in (("taskId", "other"), ("fixtureSha256", "e" * 64)):
            blobs = fixture()
            mutate(blobs, 1, "trials", lambda rows: rows[0].update({field: value}))
            self.assertEqual(run_import(blobs)[0]["comparisons"], [])
        for field in ("taskSetSha256", "verifierSha256"):
            blobs = fixture()
            index = json.loads(blobs["dataset-index.json"])
            index["runs"][1][field] = "e" * 64
            blobs["dataset-index.json"] = json.dumps(index).encode()
            self.assertEqual(run_import(blobs)[0]["comparisons"], [])

    def test_configuration_digest_alias_is_provenance_not_model_equivalence(self):
        blobs = fixture()
        index = json.loads(blobs["dataset-index.json"])
        for number, run in enumerate(index["runs"]):
            run["definitions"]["harnesses"][0]["sourceHash"] = str(number + 1) * 64
        blobs["dataset-index.json"] = json.dumps(index).encode()
        report, _ = run_import(blobs)
        self.assertEqual(len(report["comparisons"]), 1)
        self.assertNotIn("sourceHash", report["comparisons"][0]["equivalence"]["harnessDefinition"])
        self.assertEqual(report["records"][0]["provenance"]["harnessDefinition"]["sourceHash"], "1" * 64)
        index["runs"][1]["definitions"]["harnesses"][0]["sourceHash"] = "e" * 64
        blobs["dataset-index.json"] = json.dumps(index).encode()
        self.assertEqual(run_import(blobs)[0]["comparisons"], [])

    def test_other_model_is_not_imported(self):
        blobs = fixture()
        mutate(blobs, 1, "profiles", lambda rows: rows[0].update(modelFamily="gpt-6-astra"))
        report, calls = run_import(blobs)
        self.assertEqual(len(report["records"]), 1)
        self.assertEqual(report["comparisons"], [])
        self.assertFalse(any("configurations/run-1" in url for url in calls))

    def test_infrastructure_failure_is_retained_and_not_scored(self):
        blobs = fixture()
        mutate(blobs, 0, "trials", lambda rows: rows[0].update(infrastructureFailure="provider_timeout"))
        report, _ = run_import(blobs)
        comparison = report["comparisons"][0]
        self.assertEqual(comparison["infrastructure_failure_pairs"], 1)
        self.assertEqual(comparison["outcomes"]["final"]["paired_denominator"], 0)
        self.assertEqual(comparison["pairs"][0]["infrastructureFailure"][public.MODELS[0]], "provider_timeout")

    def test_missing_outcome_is_not_a_failure_or_success(self):
        blobs = fixture()
        mutate(blobs, 0, "trials", lambda rows: rows[0].update(firstExactPassed=None))
        comparison = run_import(blobs)[0]["comparisons"][0]
        self.assertEqual(comparison["outcomes"]["first"]["paired_denominator"], 0)
        self.assertEqual(comparison["outcomes"]["first"]["missing_outcomes"], 1)

    def test_hash_size_identity_and_round_errors_fail_closed(self):
        with self.assertRaisesRegex(public.ImportFailure, "index hash mismatch"):
            public.import_public(public.PublicClient(fetch=lambda url, cap: b"{}"))
        blobs = fixture()
        index = json.loads(blobs["dataset-index.json"])
        index["runs"][0]["files"]["profiles"]["sha256"] = "0" * 64
        blobs["dataset-index.json"] = json.dumps(index).encode()
        with self.assertRaisesRegex(public.ImportFailure, "hash mismatch"):
            run_import(blobs)
        for kind, field, value in (("trials", "modelId", "wrong"), ("rounds", "round", 2),
                                   ("profiles", "runId", "wrong"), ("trials", "rounds", 2)):
            with self.subTest(kind=kind, field=field):
                blobs = fixture()
                mutate(blobs, 0, kind, lambda rows: rows[0].update({field: value}))
                with self.assertRaises(public.ImportFailure):
                    run_import(blobs)

    def test_gzip_expansion_line_row_and_truncation_bounds(self):
        limits = public.Limits()
        for content, changed, pattern in ((b'{"v":"' + b'x' * 10000 + b'"}\n', {"expanded_bytes": 100}, "byte limit"),
                                          (b'{"v":"' + b'x' * 100 + b'"}\n', {"line_bytes": 20}, "line exceeds"),
                                          (b'{}\n{}\n', {"rows": 1}, "row limit")):
            blob = gzip.compress(content)
            descriptor = {"bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
            with self.assertRaisesRegex(public.ImportFailure, pattern):
                public.decode_shard(blob, descriptor, replace(limits, **changed))
        blob = gzip.compress(b'{}\n')[:-4]
        descriptor = {"bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        with self.assertRaises(EOFError):
            public.decode_shard(blob, descriptor, limits)
        self.assertEqual(public.bounded_read(io.BytesIO(b"123"), 3), b"123")
        with self.assertRaises(public.ImportFailure):
            public.bounded_read(io.BytesIO(b"1234"), 3)

    def test_request_download_expansion_and_path_caps(self):
        for changed in ({"requests": 1}, {"total_download_bytes": 20}, {"total_expanded_bytes": 10},
                        {"runs": 1}, {"records": 1}, {"observations": 1},
                        {"comparisons": 0}, {"matched_pairs": 0}):
            with self.subTest(changed=changed), self.assertRaises(public.ImportFailure):
                run_import(fixture(), replace(public.Limits(), **changed))
        blobs = fixture()
        index = json.loads(blobs["dataset-index.json"])
        index["runs"][0]["files"]["profiles"]["path"] = "../../private.jsonl.gz"
        blobs["dataset-index.json"] = json.dumps(index).encode()
        with self.assertRaisesRegex(public.ImportFailure, "shard path"):
            run_import(blobs)

    def test_invalid_json_and_incomplete_recipe(self):
        for data in (b'{"a":1,"a":2}', b'{"a":NaN}'):
            with self.assertRaises(public.ImportFailure):
                public.safe_json(data)
        for kind, field in (("trials", "infrastructureFailure"), ("rounds", "providerFailure")):
            blobs = fixture()
            mutate(blobs, 0, kind, lambda rows: rows[0].update({field: {"prompt": "untrusted"}}))
            with self.assertRaises(public.ImportFailure):
                run_import(blobs)
        blobs = fixture()
        mutate(blobs, 1, "configurations", lambda rows: rows[0].pop("tools"))
        with self.assertRaisesRegex(public.ImportFailure, "incomplete configuration"):
            run_import(blobs)

    def test_output_is_private_external_exclusive_and_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            public.write_report(path, {"ok": True})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaisesRegex(public.ImportFailure, "overwrite"):
                public.write_report(path, {"ok": False})
            self.assertEqual(json.loads(path.read_text()), {"ok": True})
            with self.assertRaisesRegex(public.ImportFailure, "report size"):
                public.write_report(Path(directory) / "large.json", {"long": "x" * 100},
                                    replace(public.Limits(), report_bytes=10))
            link = Path(directory) / "link.json"
            link.symlink_to(Path(directory) / "missing.json")
            with self.assertRaises(public.ImportFailure):
                public.write_report(link, {})
            repo = Path(directory) / "repository"
            repo.mkdir()
            (repo / ".git").mkdir()
            with self.assertRaisesRegex(public.ImportFailure, "outside repositories"):
                public.output_path(repo / "report.json")
        with self.assertRaises(public.ImportFailure):
            public.output_path(Path(public.__file__).resolve().parent / "report.json")

    def test_cli_requires_output_and_checks_it_before_network(self):
        with patch.object(public, "PublicClient") as client, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                public.main([])
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "existing.json"
                path.write_text("existing")
                with self.assertRaises(SystemExit):
                    public.main(["--output", str(path)])
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
