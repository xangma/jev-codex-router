"""Bounded, anonymous Explicit Edit import; no model calls or executable datasets."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


DATASET = "alexshpunt/explicit-edit-benchmark"
REVISION = "f692131c4d56f286390b74acee019954fc81f0d8"
INDEX_SHA256 = "8d9ae13fd8ca0ab0d8d395dbab6f9d42e04e81b39446f2362a52a03df87b25b9"
MODELS = ("gpt-6-luna", "gpt-6.1-sol")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
RECIPE_FIELDS = (
    "agentFamily", "agentVersion", "provider", "harnessFamily", "harnessVersion",
    "adapterVersion", "transport", "harnessKind", "thinking", "tools",
    "extensions", "rules", "runtimeFlags", "environment", "configurationLabels",
)
IDENTITY_FIELDS = (
    "profileId", "modelId", "harnessId", "model", "modelFamily", "modelVersion",
    "thinking", "provider", "agentFamily", "agentVersion", "harnessFamily",
    "harnessVersion", "adapterVersion", "transport", "harnessKind",
    "sourceCommit", "configurationHash",
)
ROUND_FIELDS = (
    "round", "exactPassed", "normalizedPassed", "timedOut", "providerFailure",
    "exitCode", "seconds", "costUsd", "inputTokens", "outputTokens",
    "cacheReadTokens", "cacheWriteTokens", "totalTokens", "toolCallsObserved",
)
HASH = re.compile(r"[0-9a-f]{64}\Z")
RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,180}\Z")


class ImportFailure(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    index_bytes: int = 4 * 1024 * 1024
    shard_bytes: int = 1024 * 1024
    expanded_bytes: int = 8 * 1024 * 1024
    total_download_bytes: int = 16 * 1024 * 1024
    total_expanded_bytes: int = 64 * 1024 * 1024
    runs: int = 200
    requests: int = 256
    rows: int = 5000
    line_bytes: int = 64 * 1024
    records: int = 64
    observations: int = 5000
    comparisons: int = 64
    matched_pairs: int = 5000
    report_bytes: int = 8 * 1024 * 1024
    seconds: int = 180


def require(condition, message):
    if not condition:
        raise ImportFailure(message)


def safe_json(data):
    def constant(_):
        raise ImportFailure("non-finite JSON number")

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    return json.loads(data, parse_constant=constant, object_pairs_hook=pairs)


def bounded_read(stream, cap, deadline=None):
    result = bytearray()
    while True:
        require(deadline is None or time.monotonic() < deadline, "import time limit exceeded")
        chunk = stream.read(min(65536, cap + 1 - len(result)))
        require(deadline is None or time.monotonic() < deadline, "import time limit exceeded")
        if not chunk:
            return bytes(result)
        result.extend(chunk)
        require(len(result) <= cap, "byte limit exceeded")


def decode_shard(blob, descriptor, limits):
    require(type(descriptor.get("bytes")) is int, "missing shard size")
    require(0 < descriptor["bytes"] <= limits.shard_bytes, "shard size exceeds cap")
    require(len(blob) == descriptor["bytes"], "shard size mismatch")
    require(HASH.fullmatch(descriptor.get("sha256", "")), "invalid shard hash")
    require(hashlib.sha256(blob).hexdigest() == descriptor["sha256"], "shard hash mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as source:
        expanded = bounded_read(source, limits.expanded_bytes)
    rows = []
    for line in expanded.splitlines():
        require(len(line) <= limits.line_bytes, "JSONL line exceeds cap")
        require(bool(line.strip()), "blank JSONL row")
        row = safe_json(line)
        require(isinstance(row, dict), "JSONL row must be an object")
        rows.append(row)
        require(len(rows) <= limits.rows, "JSONL row limit exceeded")
    return rows, len(expanded)


class PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        host = parsed.hostname or ""
        require(parsed.scheme == "https" and not parsed.username and not parsed.password
                and (host == "huggingface.co" or host.endswith(".huggingface.co")
                     or host.endswith(".hf.co")), "unexpected public download redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicClient:
    def __init__(self, revision=REVISION, limits=None, fetch=None, index_sha256=INDEX_SHA256):
        require(re.fullmatch(r"[0-9a-f]{40}", revision), "revision must be a full commit SHA")
        require(HASH.fullmatch(index_sha256), "invalid index hash")
        self.revision = revision
        self.index_sha256 = index_sha256
        self.limits = limits or Limits()
        self.base = f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/"
        self.opener = build_opener(PublicRedirects())
        self.fetch = fetch or self._fetch
        self.started = time.monotonic()
        self.download_bytes = 0
        self.expanded_bytes = 0
        self.files = []

    def _fetch(self, url, cap):
        request = Request(url, headers={"Accept": "application/octet-stream",
                                       "User-Agent": "clef-public-calibration/1"})
        timeout = max(0.1, min(20, self.limits.seconds - (time.monotonic() - self.started)))
        with self.opener.open(request, timeout=timeout) as response:
            require(response.status == 200, "unexpected download status")
            return bounded_read(response, cap, self.started + self.limits.seconds)

    def read(self, path, cap):
        require(time.monotonic() - self.started < self.limits.seconds, "import time limit exceeded")
        require(len(self.files) < self.limits.requests, "request limit exceeded")
        remaining = self.limits.total_download_bytes - self.download_bytes
        require(remaining > 0, "total download limit exceeded")
        blob = self.fetch(self.base + path, min(cap, remaining))
        require(isinstance(blob, bytes) and len(blob) <= min(cap, remaining), "download exceeds cap")
        self.download_bytes += len(blob)
        self.files.append({"path": path, "bytes": len(blob),
                           "sha256": hashlib.sha256(blob).hexdigest()})
        return blob

    def shard(self, run, kind):
        descriptor = run["files"][kind]
        path = descriptor.get("path")
        require(path == f"data/{kind}/{run['runId']}.jsonl.gz", "unexpected shard path")
        require(type(descriptor.get("bytes")) is int
                and 0 < descriptor["bytes"] <= self.limits.shard_bytes, "invalid shard size")
        remaining = self.limits.total_expanded_bytes - self.expanded_bytes
        require(remaining > 0, "total expansion limit exceeded")
        bounds = replace(self.limits, expanded_bytes=min(remaining, self.limits.expanded_bytes))
        rows, expanded = decode_shard(self.read(path, descriptor["bytes"]), descriptor, bounds)
        self.expanded_bytes += expanded
        require(self.expanded_bytes <= self.limits.total_expanded_bytes, "total expansion limit exceeded")
        require(all(row.get("runId") == run["runId"] for row in rows), "shard run identity mismatch")
        return rows


def validate_metadata(value, depth=0):
    require(depth <= 4, "metadata nesting limit exceeded")
    if isinstance(value, str):
        require(len(value) <= 512, "metadata string exceeds cap")
    elif isinstance(value, list):
        require(len(value) <= 64, "metadata list exceeds cap")
        for item in value:
            validate_metadata(item, depth + 1)
    elif isinstance(value, dict):
        require(len(value) <= 32, "metadata object exceeds cap")
        for key, item in value.items():
            validate_metadata(key, depth + 1)
            validate_metadata(item, depth + 1)
    else:
        require(value is None or isinstance(value, (bool, int, float)), "invalid metadata value")
        require(not isinstance(value, float) or math.isfinite(value), "non-finite metadata")


def pick(row, fields):
    result = {field: row.get(field) for field in fields}
    validate_metadata(result)
    return result


def harness_definition(run, profile):
    definitions = run.get("definitions", {}).get("harnesses", [])
    harnesses = [entry for entry in definitions if entry.get("id") == profile["harnessId"]]
    require(len(harnesses) <= 1, "ambiguous harness definition")
    return pick(harnesses[0], ("id", "version", "sourceHash")) if harnesses else None


def recipe_key(run, profile, configuration):
    require(all(field in configuration for field in RECIPE_FIELDS), "incomplete configuration recipe")
    require(all(profile.get(field) == configuration.get(field) for field in
                IDENTITY_FIELDS if field in configuration), "profile/configuration mismatch")
    require(profile.get("modelFamily") in MODELS, "unexpected selected model")
    require(profile.get("thinking") in EFFORTS, "unknown selected effort")
    require(all(isinstance(profile.get(field), str) and profile[field] for field in
                ("model", "modelVersion", "provider", "agentFamily", "agentVersion",
                 "harnessFamily", "harnessVersion", "adapterVersion")), "incomplete profile identity")
    for field in ("taskSetSha256", "verifierSha256"):
        require(HASH.fullmatch(run.get(field, "")), "missing benchmark identity hash")
    require(isinstance(run.get("contract"), str) and bool(run["contract"]), "missing benchmark contract")
    require(all(type(configuration[field]) is list for field in
                ("tools", "extensions", "rules", "runtimeFlags", "environment", "configurationLabels")),
            "invalid recipe lists")
    harness = harness_definition(run, profile)
    # The pinned exporter also uses model-specific configuration digests as sourceHash.
    if harness and harness["sourceHash"] == profile["configurationHash"]:
        harness.pop("sourceHash")
    key = {"contract": run["contract"], "taskSetSha256": run["taskSetSha256"],
           "verifierSha256": run["verifierSha256"], "sourceCommit": profile.get("sourceCommit"),
           "harnessDefinition": harness, "recipe": pick(configuration, RECIPE_FIELDS)}
    return key


def observations(run, profile, trials, rounds):
    selected = [trial for trial in trials if trial.get("profileId") == profile["profileId"]]
    by_trial = defaultdict(list)
    for row in rounds:
        by_trial[row.get("trialId")].append(row)
    result = []
    seen = set()
    for trial in selected:
        trial_id = trial.get("trialId")
        require(isinstance(trial_id, str) and trial_id not in seen, "duplicate/invalid trial identity")
        seen.add(trial_id)
        require(trial.get("modelId") == profile["modelId"]
                and trial.get("harnessId") == profile["harnessId"], "trial/profile mismatch")
        require(isinstance(trial.get("taskId"), str) and bool(trial["taskId"]), "missing task identity")
        require(HASH.fullmatch(trial.get("fixtureSha256", "")), "invalid fixture hash")
        require(all(trial.get(field) is None or type(trial[field]) is bool
                    for field in ("firstExactPassed", "finalExactPassed")), "invalid pass outcome")
        require(trial.get("infrastructureFailure") is None
                or isinstance(trial["infrastructureFailure"], str), "invalid infrastructure failure")
        telemetry = sorted(by_trial[trial_id], key=lambda row: row.get("round", -1))
        require(type(trial.get("rounds")) is int and trial["rounds"] == len(telemetry),
                "incomplete trial rounds")
        require([row.get("round") for row in telemetry] == list(range(len(telemetry))),
                "duplicate/missing round identity")
        for row in telemetry:
            require(row.get("providerFailure") is None or isinstance(row["providerFailure"], str),
                    "invalid provider failure")
            for field in ("seconds", "costUsd", "inputTokens", "outputTokens",
                          "cacheReadTokens", "cacheWriteTokens", "totalTokens"):
                value = row.get(field)
                require(value is None or (type(value) in (int, float)
                        and math.isfinite(value) and value >= 0), "invalid round metric")
        item = pick(trial, ("trialId", "taskId", "fixtureSha256", "firstExactPassed",
                           "finalExactPassed", "infrastructureFailure"))
        item["metrics"] = [pick(row, ROUND_FIELDS) for row in telemetry]
        result.append(item)
    return result


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compare(records, limits=None):
    limits = limits or Limits()
    require(len(records) <= limits.records, "selected record limit exceeded")
    pair_count = 0
    groups = defaultdict(lambda: defaultdict(list))
    for record in records:
        groups[canonical(record["equivalence"])][record["identity"]["modelFamily"]].append(record)
    comparisons = []
    for key, models in sorted(groups.items()):
        if not all(model in models for model in MODELS):
            continue
        for luna in models[MODELS[0]]:
            for sol in models[MODELS[1]]:
                def index(record):
                    result = {}
                    for trial in record["trials"]:
                        identity = (trial["taskId"], trial["fixtureSha256"])
                        require(identity not in result, "ambiguous repeated task/fixture")
                        result[identity] = trial
                    return result

                left, right = index(luna), index(sol)
                matched = sorted(left.keys() & right.keys())
                if not matched:
                    continue
                pair_count += len(matched)
                require(pair_count <= limits.matched_pairs, "matched pair limit exceeded")
                require(len(comparisons) < limits.comparisons, "comparison limit exceeded")
                pairs = []
                for identity in matched:
                    a, b = left[identity], right[identity]
                    pairs.append({"taskId": identity[0], "fixtureSha256": identity[1],
                                  "lunaTrialId": a["trialId"], "solTrialId": b["trialId"],
                                  "infrastructureFailure": {MODELS[0]: a["infrastructureFailure"],
                                                            MODELS[1]: b["infrastructureFailure"]},
                                  "first": {MODELS[0]: a["firstExactPassed"], MODELS[1]: b["firstExactPassed"]},
                                  "final": {MODELS[0]: a["finalExactPassed"], MODELS[1]: b["finalExactPassed"]}})
                clean = [pair for pair in pairs if all(value is None for value in
                         pair["infrastructureFailure"].values())]
                outcomes = {}
                for stage in ("first", "final"):
                    scored = [pair for pair in clean if all(type(value) is bool
                              for value in pair[stage].values())]
                    outcomes[stage] = {"paired_denominator": len(scored),
                                       "missing_outcomes": len(clean) - len(scored),
                                       "passes": {model: sum(pair[stage][model] for pair in scored)
                                                  for model in MODELS}}
                comparisons.append({"equivalence": json.loads(key), "lunaRunId": luna["runId"],
                                    "solRunId": sol["runId"], "matched_tasks": len(pairs),
                                    "unmatched_trials": {MODELS[0]: len(left) - len(pairs),
                                                         MODELS[1]: len(right) - len(pairs)},
                                    "infrastructure_failure_pairs": len(pairs) - len(clean),
                                    "outcomes": outcomes, "pairs": pairs})
    return comparisons


def import_public(client):
    index_blob = client.read("dataset-index.json", client.limits.index_bytes)
    require(hashlib.sha256(index_blob).hexdigest() == client.index_sha256, "index hash mismatch")
    index = safe_json(index_blob)
    require(index.get("schemaVersion") == 1, "unsupported dataset index schema")
    runs = index.get("runs")
    require(isinstance(runs, list) and 0 < len(runs) <= client.limits.runs, "run limit exceeded")
    seen = set()
    records = []
    profile_count = 0
    observation_count = 0
    for run in runs:
        run_id = run.get("runId", "")
        require(RUN_ID.fullmatch(run_id) and run_id not in seen, "invalid/duplicate run identity")
        seen.add(run_id)
        profiles = client.shard(run, "profiles")
        profile_count += len(profiles)
        selected = [profile for profile in profiles if profile.get("modelFamily") in MODELS]
        if not selected:
            continue
        configurations = client.shard(run, "configurations")
        trials, rounds = client.shard(run, "trials"), client.shard(run, "rounds")
        for profile in selected:
            matches = [config for config in configurations if
                       config.get("configurationHash") == profile.get("configurationHash")]
            require(len(matches) == 1 and HASH.fullmatch(profile.get("configurationHash", "")),
                    "missing/ambiguous configuration")
            equivalence = recipe_key(run, profile, matches[0])
            provenance = pick(run, ("contract", "taskSetSha256", "verifierSha256", "manifestSha256"))
            provenance["harnessDefinition"] = harness_definition(run, profile)
            # Completeness can contain larger source structures; keep the documented counters.
            provenance["completeness"] = pick(run.get("completeness", {}),
                ("eofClassification", "unknownDifferences", "toolCallCoverage", "unobservedToolCallRounds"))
            require(len(records) < client.limits.records, "selected record limit exceeded")
            outcomes = observations(run, profile, trials, rounds)
            observation_count += len(outcomes)
            require(observation_count <= client.limits.observations, "selected observation limit exceeded")
            records.append({"runId": run_id, "identity": pick(profile, IDENTITY_FIELDS),
                            "configurationId": matches[0].get("configurationId"),
                            "equivalence": equivalence, "provenance": provenance,
                            "trials": outcomes})
    comparisons = compare(records, client.limits)
    coverage = Counter((r["identity"]["modelFamily"], r["identity"]["thinking"],
                        r["identity"]["provider"], r["identity"]["harnessFamily"],
                        r["identity"]["harnessVersion"], r["identity"]["agentVersion"]) for r in records)
    sol_efforts = {r["identity"]["thinking"] for r in records if r["identity"]["modelFamily"] == MODELS[1]}
    codex_models = {r["identity"]["modelFamily"] for r in records
                    if r["identity"]["harnessFamily"] == "codex-cli-default"}
    return {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
            "dataset": DATASET, "revision": client.revision, "license": "cc-by-4.0",
            "license_source": client.base + "README.md",
            "scope": "Public recorded outcomes only; no model calls, training or routing changes.",
            "provenance": {"index_sha256": hashlib.sha256(index_blob).hexdigest(),
                           "files": client.files, "runs_scanned": len(runs),
                           "profiles_scanned": profile_count, "download_bytes": client.download_bytes,
                           "selected_observations": observation_count,
                           "expanded_shard_bytes": client.expanded_bytes, "limits": vars(client.limits)},
            "coverage": [{"model": k[0], "effort": k[1], "provider": k[2], "harness": k[3],
                          "harness_version": k[4], "agent_version": k[5], "runs": count}
                         for k, count in sorted(coverage.items())],
            "gaps": {"sol_missing_higher_efforts": [effort for effort in EFFORTS[1:]
                                                   if effort not in sol_efforts],
                     "models_without_codex_cli_coverage": [model for model in MODELS if model not in codex_models]},
            "limitations": ["Recorded aliases are preserved; serving model snapshots are unverified.",
                            "Equivalent recorded recipes do not prove identical hidden environment state.",
                            "Harness hashes equal to configuration hashes are provenance, not code identity.",
                            "Luna low is outside Clef default effort bounds.",
                            "Exact edits do not establish general coding or routing quality.",
                            "Nullable metrics remain null; historical costs are not Codex quota savings.",
                            "Infrastructure failure pairs are retained and excluded from pass denominators.",
                            "Repeated matched runs are separate comparisons, not independent tasks."],
            "records": records, "comparisons": comparisons}


def output_path(value):
    path = Path(value).expanduser().absolute()
    require(not os.path.lexists(path), "output already exists; refusing overwrite")
    path = path.resolve()
    require(path.parent.is_dir(), "output parent must already exist")
    source_repo = Path(__file__).resolve().parents[1]
    require(not path.is_relative_to(source_repo), "output must be outside the repository")
    require(not any((parent / ".git").exists() for parent in path.parents),
            "output must be outside repositories")
    return path


def write_report(path, report, limits=None):
    path = output_path(path)
    data = (json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    require(len(data) <= (limits or Limits()).report_bytes, "report size exceeds cap")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as destination:
            os.fchmod(destination.fileno(), 0o600)
            destination.write(data)
    except BaseException:
        path.unlink()
        raise
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        path = output_path(args.output)
        report = import_public(PublicClient())
        write_report(path, report)
    except Exception as error:
        detail = str(error) if isinstance(error, ImportFailure) else type(error).__name__
        parser.exit(1, f"Public import failed: {detail}\n")
    print(json.dumps({"output": str(path), "revision": report["revision"],
                      "selected_runs": len(report["records"]),
                      "comparisons": len(report["comparisons"]), "gaps": report["gaps"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
