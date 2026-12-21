"""Freeze initial Clef choices and match exact routes to first-pass workflow receipts."""
import argparse
import json
from pathlib import Path
import statistics
import urllib.request

import calibrate_clef as runner
import calibration_routes as routes
import clef_compact
from clef_calibration import Calibration
from effort_bounds import DEFAULT_BOUNDS
from public_effort_replay import classify
from routing_policy import MODEL_IDS
from shadow_collector import Worker


def dossier(case, cap):
    request = routes.request_for_case(case, DEFAULT_BOUNDS, cap)
    return clef_compact.compact_state(request["state"])


def suggestion(fit, state, text):
    model, effort = fit.predict(state, text["p"], text["effort"])
    return {"model": model, "effort": effort}


def freeze(fit, binary):
    """Only the compact user dossier and standard questions reach either classifier."""
    key = routes.jev.load_clef_key()
    if not key:
        raise ValueError("Set CLEF_API_KEY_FILE to the local protected key path")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), routes.jev._NoDecisionRedirect())
    pairs = {}
    with Worker(binary) as worker:
        for case in runner.WORKFLOW_CASES:
            state = dossier(case, fit.cap)
            pair = {v: classify(state, fit.cap, v, worker, opener, key) for v in ("flash", "text")}
            pair["calibrated"] = suggestion(fit, state, pair["text"])
            pairs[case["id"]] = pair
    return {"fixture_sha256": runner.digest(runner.WORKFLOW_CASES), "cap": fit.cap,
            "calibration_id": fit.id, "routes": pairs}


def validate(predictions, fit):
    if (predictions["fixture_sha256"] != runner.digest(runner.WORKFLOW_CASES)
            or predictions["cap"] != fit.cap or predictions["calibration_id"] != fit.id):
        raise ValueError("Different fixtures, effort ceiling or calibration")
    for case in runner.WORKFLOW_CASES:
        state = dossier(case, fit.cap)
        expected = runner.digest({"state": state, "questions": fit.questions})
        pair = predictions["routes"][case["id"]]
        for name in ("flash", "text"):
            row = pair[name]
            if (row["variant"] != name or row["key"] != runner.digest(state)
                    or row["input_hash"] != expected or row["model"] not in MODEL_IDS
                    or row["effort"] not in fit.levels):
                raise ValueError("Invalid prediction or mismatched dossier")
        if pair["calibrated"] != suggestion(fit, state, pair["text"]):
            raise ValueError("Calibrated route does not reproduce")


def receipts(directories):
    """Only comparable, single-turn trials. Never silently pool retries or duplicate trials."""
    trials = {}
    configuration = None
    for directory in directories:
        plan, _, rows = routes.load_campaign(directory)
        settings = [plan[k] for k in ("harness_sha256", "codex_version", "timeout_s", "platform", "python_version")]
        if (plan["suite"] != "workflows" or plan["max_corrections"] or plan["repeats"] != 1
                or plan["campaign_sha256"] != runner.digest({k: v for k, v in plan.items() if k != "campaign_sha256"})
                or (configuration is not None and settings != configuration)):
            raise ValueError("Incompatible workflow campaigns")
        configuration = settings
        for row in rows:
            key = row["case_id"], row["model"], row["effort"]
            if (key in trials or row["repeat"] != 0 or row["case_id"] not in plan["cases"]
                    or [row["model"], row["effort"]] not in plan["pairs"]):
                raise ValueError("Duplicate or unexpected trial")
            trials[key] = row
    return trials


def summarize(rows):
    known = [r for r in rows if r and r["status"] == "finished" and r["completed"]
             and r["verification_status"] in ("passed", "failed")]
    result = {"scheduled": len(rows), "graded": len(known),
              "passed": sum(r["success"] for r in known), "unknown": len(rows) - len(known)}
    # No incomplete cost or latency aggregates across unequal denominators.
    if known and len(known) == len(rows):
        result["median_seconds"] = statistics.median(r["latency_s"] for r in known)
        result["total_seconds"] = round(sum(r["latency_s"] for r in known), 3)
        if all(r["usage"] is not None for r in known):
            result["total_tokens"] = {k: sum(r["usage"][k] for r in known)
                                     for k in ("input_tokens", "cached_input_tokens", "output_tokens")}
    return result


def report(predictions, trials):
    """A shared route reuses one measured trial. A missing pair stays unknown."""
    cases = [case["id"] for case in runner.WORKFLOW_CASES if case["split"] == "validation"]
    fixed = {("sol", "medium"), ("sol", "high"), ("astra", "high")}
    policies = {f"{m}_{e}": [(k, MODEL_IDS[m], e) for k in cases] for m, e in sorted(fixed)}
    for name in ("flash", "text", "calibrated"):
        policies[name] = []
        for case in cases:
            route = predictions["routes"][case][name]
            policies[name].append((case, MODEL_IDS[route["model"]], route["effort"]))
    return {"prediction_sha256": runner.digest(predictions),
            "policies": {name: {"routes": keys, **summarize([trials.get(k) for k in keys])}
                         for name, keys in policies.items()},
            "trials": [{k: r[k] for k in ("case_id", "model", "effort", "status", "completed",
                                           "verification_status", "success", "latency_s", "usage",
                                           "campaign_sha256")} for key, r in sorted(trials.items())
                       if key[0] in cases]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("freeze").add_argument("--binary", type=Path, required=True)
    compare = actions.add_parser("report")
    compare.add_argument("--predictions", type=Path, required=True)
    compare.add_argument("campaigns", type=Path, nargs="+")
    args = parser.parse_args()
    out = runner.output_outside_repository(args.output)
    if out.exists():
        parser.error("Use a new output file")
    fit = Calibration.load(args.calibration)
    predictions = (freeze(fit, args.binary) if args.action == "freeze"
                   else json.loads(args.predictions.read_bytes()))
    validate(predictions, fit)
    result = predictions if args.action == "freeze" else report(predictions, receipts(args.campaigns))
    runner.private_json(out, result)


if __name__ == "__main__":
    main()
