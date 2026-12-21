#!/usr/bin/env python3
"""Paired classifier-only replay. The native Flash decision is always authoritative."""
import argparse
import json
import math
import os
import random
import statistics
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from calibrate_clef import digest, output_outside_repository, private_json
from calibration_routes import local_json, request_for_case
from clef_prompt_cases import CASES
from eval_clef_prompts import EFFORT_CRITERIA, MODEL_CRITERIA, endpoint_arg, local_request
import jev_server as jev
from clef_calibration import agreements
from effort_bounds import validate_bounds
from shadow_collector import BINARY, LOG, Worker, compare


def confidence_report(paired):
    """How often would a high-scoring Text answer still disagree with Flash?"""
    scored = [r for r in paired if "text_route_probability" in r]
    if not scored:
        return {}
    result = {"scored": len(scored)}
    for cutoff in (.50, .60, .70, .90, .95):
        kept = [r for r in scored if r["text_route_probability"] >= cutoff]
        luna = [r for r in kept if r["text"] == "luna_max"]
        result[str(cutoff)] = {
            "cases": len(kept),
            "luna_max": len(luna),
            "luna_max_disagreements": sum(r["flash"] != "luna_max" for r in luna),
            "disagreements": sum(r["text"] != r["flash"] for r in kept),
            "missed_flash_sol": sum(r["flash"].startswith("sol_") and not r["text"].startswith("sol_")
                                    for r in kept),
        }
    return result


def summarize(rows):
    paired = [r for r in rows if r["status"] == "paired"]
    stats = {"cases": len(rows), "paired": len(paired),
             "status": dict(Counter(r["status"] for r in rows))}
    if not paired:
        return stats
    for field in ("flash", "text"):
        times = sorted(r[field + "_ms"] for r in paired)
        stats[field + "_ms"] = {
            "median": round(statistics.median(times), 2),
            "p95": times[math.ceil(.95 * len(times)) - 1]}
        if all(r.get("expected") for r in paired):
            stats[field + "_correct_tier"] = sum(
                r[field].split("_")[0] == r["expected"] for r in paired)
            stats[field + "_missed_sol"] = sum(
                r["expected"] == "sol" and not r[field].startswith("sol_") for r in paired)
    stats["tier_agreement"] = sum(r["flash"].split("_")[0] == r["text"].split("_")[0]
                                  for r in paired)
    stats["effort_agreement"] = sum(r["flash"].split("_")[1] == r["text"].split("_")[1]
                                    for r in paired)
    stats["route_agreement"] = sum(r["flash"] == r["text"] for r in paired)
    stats["lease_agreement"] = sum(r["flash_lease"] == r["text_lease"] for r in paired)
    stats["all_agreement"] = sum(r["flash"] == r["text"] and r["flash_lease"] == r["text_lease"]
                                 for r in paired)
    stats["tiers_flash_to_text"] = dict(Counter(
        r["flash"].split("_")[0] + "->" + r["text"].split("_")[0] for r in paired))
    stats["missed_flash_sol"] = sum(r["flash"].startswith("sol_") and not r["text"].startswith("sol_")
                                    for r in paired)
    stats["missed_flash_astra"] = sum(r["flash"].startswith("astra_") and not r["text"].startswith("astra_")
                                      for r in paired)
    confidence = confidence_report(paired)
    if confidence:
        stats["confidence"] = confidence
    return stats


def report_live(directory):
    """Read only the two bounded metadata logs. Skip incomplete final lines."""
    rows = []
    for name in (LOG + ".1", LOG):
        try:
            with (directory / name).open(encoding="utf-8") as stream:
                for line in stream:
                    if line.endswith("\n"):
                        rows.append(json.loads(line))
        except FileNotFoundError:
            continue
    result = {"all": summarize(rows)}
    for mode in jev.CLEF_ALL_MODES:
        subset = [row for row in rows if row.get("mode") == mode]
        if subset:
            result[mode] = summarize(subset)
    groups = {}
    for row in rows:
        group = "/".join(row.get(k, "unknown") for k in ("mode", "sol_effort_cap", "prompt"))
        groups.setdefault(group, []).append(row)
    result["by_prompt"] = {k: summarize(v) for k, v in sorted(groups.items())}
    runs = {}
    for row in rows:
        if "calibration_id" in row and row["status"] == "paired":
            runs.setdefault(row["calibration_id"], []).append(row)
    result["by_calibration"] = {}
    for key, entries in runs.items():
        # Use the raw choice for skipped frames, as in the offline benchmark.
        reference = [r["flash"].split("_") for r in entries]
        timing = [r["calibration_ms"] for r in entries if "calibration_ms" in r]
        result["by_calibration"][key] = {
            "status": dict(Counter(r["calibration_status"] for r in entries)),
            "median_ms": statistics.median(timing) if timing else None,
            "text": agreements(reference, (r["text"].split("_") for r in entries)),
            "calibrated": agreements(reference, (r.get("calibrated", r["text"]).split("_")
                                                   for r in entries))}
    return result


def request(case, bounds, cap, executor):
    base = request_for_case(case, bounds, cap)
    if executor:
        base["state"]["effort_policy"].update(
            mode="auto-local", preference=jev.CLEF_ALL_MODES["auto-local"]["preference"],
            local_executor=executor, astra_efforts=[])
        base["questions"] = jev.clef_questions("auto-local", cap, bounds, executor)
    return {k: base[k] for k in ("state", "questions")}


def compact_text(data):
    """Diagnostic only. Same state and allowed choices, shorter descriptions."""
    options = data["questions"]["route"]["criteria"]
    criteria = {}
    for option in options:
        tier, effort = option.split("_", 1)
        criteria[option] = MODEL_CRITERIA[tier] + " " + EFFORT_CRITERIA[effort]
    route = {"type": "choice", "instructions": (
        "Classify the remaining task, using the proposal for short replies. Pick the cheapest "
        "sufficient model and effort. Use the lowest sufficient effort."),
        "criteria": criteria}
    return {"state": data["state"], "questions": {"route": route, "lease": data["questions"]["lease"]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path)
    action.add_argument("--report-live", action="store_true", help="Read local metadata without any inference")
    parser.add_argument("--binary", type=Path, default=BINARY)
    parser.add_argument("--endpoint", type=endpoint_arg, default="http://127.0.0.1:8082/v1/systemone")
    parser.add_argument("--sol-cap", choices=jev.EFFORTS, default="medium")
    parser.add_argument("--mode", choices=["auto", "auto-local"], default="auto")
    parser.add_argument("--seed", type=int, default=173)
    parser.add_argument("--limit", type=int, choices=range(1, len(CASES)+1), default=len(CASES))
    parser.add_argument("--compact-text", action="store_true", help="Shorten only the Text route schema")
    args = parser.parse_args()
    if args.report_live:
        print(json.dumps(report_live(Path(jev.STATE)), indent=2))
        return 0
    if args.compact_text and args.mode != "auto":
        parser.error("The compact diagnostic applies to native Auto only")
    dest = output_outside_repository(args.output)
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    health = local_json("GET", "/health")
    if (health.get("decision_provider") != "clef" or health.get("decision_model") != "clef-flash"
            or health.get("allowed_execution_models") != [jev.SOL, jev.ASTRA]):
        raise ValueError("Expected the live local Clef profile with matching native models")
    bounds = validate_bounds(health["effort_bounds"])
    executor = jev.load_executor() if args.mode == "auto-local" else None
    if args.mode == "auto-local" and not (executor and health.get("local_executor_configured")):
        raise ValueError("Local executor profile unavailable")
    os.environ.setdefault("CLEF_API_KEY_FILE", str(Path(jev.STATE) / "clef-api.key"))
    key = jev.load_clef_key()
    if not key:
        raise ValueError("Local classifier key unavailable")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), jev._NoDecisionRedirect())
    cases = list(CASES)
    random.Random(args.seed).shuffle(cases)
    plan = {"started": datetime.now(timezone.utc).isoformat(), "mode": args.mode,
            "cap": args.sol_cap, "bounds": bounds, "seed": args.seed, "cases_hash": digest(CASES),
            "policy": health["policy_version"], "reference": "clef-flash",
            "candidate": "clef-text-0.6b-coreml", "warmup": 1, "cache_bypassed": True,
            "compact_text": args.compact_text}
    rows = []
    with Worker(args.binary) as worker:
        private_json(dest/"plan.json", {**plan, "worker": worker.ready})
        # Warm both with the actual schema, excluding this extra case from statistics.
        warmup = {"input": [{"role": "user", "content": "Count the words in this sentence."}]}
        for index, case in enumerate([warmup] + cases[:args.limit]):
            data = request(case, bounds, args.sol_cap, executor)
            ref = {"model": "clef-flash", **data}
            start = time.perf_counter()
            result = local_request(opener, args.endpoint, key, ref)
            latency = 1000 * (time.perf_counter() - start)
            jev.provider_decision(result["answers"], "clef", args.mode, args.sol_cap, bounds, executor)
            labels = {k: result["answers"][k]["choice"] for k in ("route", "lease")}
            candidate = compact_text(data) if args.compact_text else data
            row = compare(worker, candidate, labels, latency)
            row["text_input_hash"] = digest(candidate)
            row["flash_tokens"] = result.get("usage", {}).get("input_tokens")
            if not index:
                private_json(dest/"warmup.json", row)
                print("Excluded warmup", row, flush=True)
                continue
            row.update(id=case["id"], split=case["split"], input_hash=digest(data))
            if not executor:
                row["expected"] = case["expected"]
            private_json(dest/f"row-{index:03}.json", row)
            rows.append(row)
    summary = {"all": summarize(rows)}
    for split in ("development", "validation"):
        summary[split] = summarize([r for r in rows if r["split"] == split])
    private_json(dest/"summary.json", summary)
    print(json.dumps(summary, indent=2))
    return int(not summary["all"]["paired"] or any(
        r["status"] not in ("paired", "context_limit") for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
