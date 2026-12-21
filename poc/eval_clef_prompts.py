#!/usr/bin/env python3
"""Matched local System One prompt experiment; never edits live routing.

Calls the local classifier directly, bypassing the adapter's exact-result cache.
No executor calls, hosted requests, live feedback writes or prompt overrides.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import random
import statistics
import time
import urllib.parse
import urllib.request

from calibration_routes import local_json, request_for_case
from calibrate_clef import digest, output_outside_repository, private_json
from clef_prompt_cases import CASES
import jev_server as jev
from effort_bounds import validate_bounds


INSTRUCTIONS = (
    "Choose the least costly sufficient model and reasoning effort for the remaining task. "
    "Use the latest request, proposal and unresolved verification. Prefer Sol for routine "
    "work and Astra for architecture, significant risks or hard investigations. "
    "Honor the listed floors and the shared effort ceiling {cap}."
)

MODEL_CRITERIA = {
    "sol": "Sol handles routine implementation, diagnosis, explanations and reporting.",
    "astra": "Astra handles difficult investigations, architecture, independent review and risk.",
}
EFFORT_CRITERIA = {
    "low": "Mechanical work with no unresolved interpretation.",
    "medium": "Bounded interpretation or straightforward implementation.",
    "high": "Several interacting considerations or substantial debugging.",
    "xhigh": "Extended difficult reasoning or coupled recovery risks.",
    "max": "Deepest reasoning budget. Select only if needed or required by the configured floor; "
           "a high floor does not imply a difficult task or a different model.",
}
VARIANTS = ("baseline", "instructions", "compact")


def questions(variant, bounds, cap):
    result = copy.deepcopy(jev.clef_questions("auto", cap, bounds))
    if variant not in VARIANTS:
        raise ValueError("Unknown prompt variant")
    if variant in ("instructions", "compact"):
        result["route"]["instructions"] = INSTRUCTIONS.format(cap=cap)
    if variant == "compact":
        result["route"]["criteria"] = {
            pair: MODEL_CRITERIA[name] + " Effort " + effort + ": " + EFFORT_CRITERIA[effort]
            for pair in result["route"]["criteria"]
            for name, effort in [pair.split("_", 1)]
        }
    return result


def endpoint_arg(value):
    parsed = urllib.parse.urlsplit(value)
    try:
        valid = (parsed.scheme == "http" and ipaddress.ip_address(parsed.hostname).is_loopback
                 and parsed.port and parsed.path == "/v1/systemone"
                 and not parsed.username and not parsed.password
                 and not parsed.query and not parsed.fragment)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise argparse.ArgumentTypeError("Use an HTTP loopback IP /v1/systemone endpoint")
    return value


def local_request(opener, url, key, body=None):
    request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + key,
                                              "Content-Type": "application/json"})
    with opener.open(request, timeout=90) as response:
        return json.load(response)


def summarize(rows):
    result = {}
    for variant in sorted({row["variant"] for row in rows}):
        sample = [row for row in rows if row["variant"] == variant]
        ids = {row["id"] for row in sample if "id" in row}
        result[variant] = {
            "requests": len(sample), "errors": sum("error_type" in row for row in sample),
            "unique_cases": len(ids),
            "repeat_disagreements": sum(len({row.get("choice", "error") for row in sample
                                             if row["id"] == identifier}) > 1 for identifier in ids),
            "matched_expectation": sum(row.get("matched", False) for row in sample),
            "unnecessary_astra": sum(row.get("model") == jev.ASTRA and row["expected"] == "sol" for row in sample),
            "missed_astra": sum(row.get("model") == jev.SOL and row["expected"] == "astra" for row in sample),
            "routes": dict(Counter(row.get("choice", "error") for row in sample)),
            "median_ms": round(statistics.median(row["ms"] for row in sample)),
            "input_tokens": sum(row.get("input_tokens") or 0 for row in sample),
        }
    return result


def select_cases(split, identifiers=None):
    cases = [case for case in CASES if case["split"] == split]
    if identifiers:
        if not set(identifiers).issubset({case["id"] for case in cases}):
            raise ValueError("Requested cases must belong to the selected split")
        cases = [case for case in cases if case["id"] in identifiers]
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "validation"), required=True)
    parser.add_argument("--case-ids", nargs="+", help="Optional focused subset within the selected split")
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--sol-cap", choices=jev.EFFORTS, default="medium")
    parser.add_argument("--bounds", choices=("live", "defaults"), default="live")
    parser.add_argument("--seed", type=int, default=712)
    parser.add_argument("--endpoint", type=endpoint_arg, default="http://127.0.0.1:8082/v1/systemone")
    parser.add_argument("--model", default="clef-flash")
    parser.add_argument("--key-file", type=Path, default=Path.home()/".codex/codex-router/clef-api.key")
    args = parser.parse_args(argv)
    if args.repeats < 1 or len(set(args.variants)) != len(args.variants):
        parser.error("Use positive repeats and unique variants")
    destination = output_outside_repository(args.output)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ["CLEF_API_KEY_FILE"] = str(args.key_file)
    key = jev.load_clef_key()
    if not key:
        raise ValueError("Protected local classifier credential unavailable")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), jev._NoDecisionRedirect())
    models = local_request(opener, args.endpoint.replace("/v1/systemone", "/v1/models"), key)
    if not any(row.get("id") == args.model for row in models.get("data", [])):
        raise ValueError("Classifier alias unavailable")
    health = local_json("GET", "/health")
    if health.get("decision_provider") != "clef":
        raise ValueError("Live profile is not Clef")
    bounds = (validate_bounds(health["effort_bounds"]) if args.bounds == "live" else
              validate_bounds({}))
    cases = select_cases(args.split, args.case_ids)
    prompts = {variant: questions(variant, bounds, args.sol_cap) for variant in args.variants}
    jobs = [(case, variant, repeat) for case in cases for variant in args.variants
            for repeat in range(args.repeats)]
    random.Random(args.seed).shuffle(jobs)
    plan = {"version": "clef-prompt-v1", "pid": os.getpid(), "cases": cases,
            "started_utc": datetime.now(timezone.utc).isoformat(),
            "source_sha256": {str(path.relative_to(Path(__file__).resolve().parents[1])):
                              hashlib.sha256(path.read_bytes()).hexdigest() for path in
                              [Path(__file__).resolve(), Path(jev.__file__).resolve(),
                               Path(__file__).with_name("clef_prompt_cases.py").resolve()]},
            "fixture_sha256": digest(CASES), "prompts": prompts, "bounds": bounds,
            "sol_cap": args.sol_cap, "repeats": args.repeats, "seed": args.seed,
            "classifier": args.model, "endpoint": args.endpoint,
            "cache_bypassed": True, "live_routing_changed": False,
            "note": "Synthetic policy-boundary agreement, not executor quality, savings or calibrated probabilities."}
    private_json(destination/"plan.json", plan)
    rows = []
    with open(destination/"rows.jsonl", "x", opener=lambda p,f: os.open(p,f,0o600)) as log:
        for index, (case, variant, repeat) in enumerate(jobs):
            body = request_for_case(case, bounds, args.sol_cap)
            payload = {"model": args.model, "state": body["state"], "questions": prompts[variant]}
            row = {"id": case["id"], "expected": case["expected"], "variant": variant, "repeat": repeat,
                   "state_sha256": digest(body["state"]), "request_sha256": digest(payload)}
            start = time.monotonic()
            try:
                response = local_request(opener, args.endpoint, key, payload)
                decision = jev.provider_decision(response["answers"], "clef", "auto", args.sol_cap, bounds)
                row.update(model=decision["model"], effort=decision["effort"],
                           matched=decision["model"] == {"astra": jev.ASTRA, "sol": jev.SOL}[case["expected"]],
                           choice=response["answers"]["route"]["choice"], answers=response["answers"],
                           input_tokens=(response.get("usage") or {}).get("input_tokens"))
            except Exception as error:
                row["error_type"] = type(error).__name__
            row["ms"] = round((time.monotonic()-start)*1000)
            log.write(json.dumps(row)+"\n")
            log.flush()
            rows.append(row)
            print(json.dumps({"completed": index+1, "total": len(jobs), **{k:row[k] for k in
                             ("id", "variant", "repeat", "ms")}, "choice": row.get("choice"),
                             "matched": row.get("matched"), "error_type": row.get("error_type")}), flush=True)
    report = {"summary": summarize(rows), "fixture_sha256": plan["fixture_sha256"],
              "note": plan["note"]}
    private_json(destination/"report.json", report)
    print(json.dumps(report), flush=True)
    return int(any("error_type" in row for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
