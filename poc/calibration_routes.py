#!/usr/bin/env python3
"""Compare current Clef fixture decisions with measured executor outcomes offline."""
import argparse
import copy
import http.client
import json
from pathlib import Path
import sys

from calibrate_clef import CASES, ROOT, campaign_rows, digest, output_outside_repository, private_json, task_material

sys.path.insert(0, str(ROOT / "server"))
import jev_server as jev
from effort_bounds import allowed_efforts, validate_bounds


def local_json(method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", 4319, timeout=90)
    try:
        headers = {"Content-Type": "application/json"}
        if method == "POST":
            secret = jev.local_secret()
            if not secret:
                raise ValueError("Local Clef credential unavailable")
            headers["Authorization"] = "Bearer " + secret
        connection.request(method, path, json.dumps(body) if body is not None else None,
                           headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"Local Clef request failed (HTTP {response.status})")
        return json.loads(response.read(1024 * 1024))
    finally:
        connection.close()


def request_for_case(case, bounds, cap):
    payload = {"input": case["input"], "reasoning": {"effort": cap}}
    state = jev.decision_dossier(payload)
    state["effort_policy"] = {
        "mode": "auto", "preference": jev.CLEF_MODES["auto"]["preference"],
        "sol_effort_cap": cap, "effort_bounds": bounds,
        "astra_efforts": allowed_efforts(jev.ASTRA, bounds, cap), "local_executor": None,
        "local_eligible": True, "local_unavailable_reason": None,
        "context_k": jev._estimated_context_k(payload), "feedback": None,
    }
    return {"state": state, "questions": jev.clef_questions("auto", cap, bounds),
            "required_decision_provider": "clef"}


def load_campaign(directory, audit_path=None):
    plan, rows = campaign_rows(directory)
    cases = [case for case in CASES if case["id"] in plan["cases"]]
    if audit_path is not None:
        audit = json.loads(audit_path.read_text())
        original = json.loads((directory / "fixtures.json").read_text())
        if (digest(original) != plan["fixture_sha256"] or task_material(cases) != task_material(original)
                or audit["campaign_sha256"] != plan["campaign_sha256"]
                or audit["rechecked_fixture_sha256"] != digest(cases)):
            raise ValueError("Checker audit does not match this campaign")
        rows = audit["rows"]
    elif digest(cases) != plan["fixture_sha256"]:
        raise ValueError("Fixture changed; a matching independent checker audit is required")
    return plan, cases, rows


def outcomes_for_route(rows, case_id, model, effort):
    matched = [row for row in rows if (row["case_id"], row["model"], row["effort"]) == (case_id, model, effort)]
    return {"observed_runs": len(matched), "observed_successes": sum(row["success"] for row in matched),
            "coverage": "unmeasured_pair" if not matched else "pilot_only" if len(matched) < 3 else "observed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", type=Path, help="Explicit checker audit, preserving the original results")
    parser.add_argument("--sol-cap", choices=jev.EFFORTS, default="xhigh")
    args = parser.parse_args(argv)
    args.output = output_outside_repository(args.output)
    if args.output.exists():
        parser.error("Output already exists")
    plan, cases, rows = load_campaign(args.campaign, args.audit)
    health = local_json("GET", "/health")
    if health.get("decision_provider") != "clef" or health.get("policy_version") != jev.POLICY_VERSION:
        raise ValueError("Matching local Clef policy unavailable")
    bounds = copy.deepcopy(validate_bounds(health["effort_bounds"]))
    report = {"campaign_sha256": plan["campaign_sha256"], "policy_version": jev.POLICY_VERSION,
              "live_routing_changed": False, "offline_effort_bounds": bounds,
              "sol_effort_cap": args.sol_cap, "checker_audit": str(args.audit) if args.audit else None, "cases": [],
              "note": "Classification diagnostics, not executor success probabilities. Unmeasured choices remain unknown."}
    for case in cases:
        request = request_for_case(case, bounds, args.sol_cap)
        result = local_json("POST", "/ask", request)
        if result.get("decision_provider") != "clef":
            raise ValueError("Unexpected classifier")
        decision = jev.provider_decision(result["answers"], "clef", "auto", args.sol_cap, bounds)
        record = {"case_id": case["id"], "family": case["family"], "split": case["split"],
                  "model": decision["model"], "effort": decision["effort"],
                  "request_sha256": digest(request), "ms": result.get("ms"),
                  **outcomes_for_route(rows, case["id"], decision["model"], decision["effort"])}
        report["cases"].append(record)
        print(json.dumps(record), flush=True)
    private_json(args.output, report)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        print("Offline routing check failed; live settings were not changed", file=sys.stderr)
        raise SystemExit(1)
