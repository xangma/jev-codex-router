#!/usr/bin/env python3
"""Pair classic and compact native Auto on loopback Flash. No executor requests."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import random
import statistics
import time
import urllib.request

from calibration_routes import local_json, request_for_case
from calibrate_clef import digest, output_outside_repository, private_json
from clef_prompt_cases import CASES
from eval_clef_prompts import endpoint_arg, local_request
import clef_compact
import jev_server as jev
from adaptive_feedback import FeedbackStore
from effort_bounds import migrate_bounds


def measure(opener, endpoint, key, data, bounds, cap, compact):
    state, questions = data["state"], data["questions"]
    if compact:
        state = clef_compact.compact_state(state)
        questions = clef_compact.questions(bounds, cap)
    request = {"model": "clef-flash", "state": state, "questions": questions}
    start = time.perf_counter()
    result = local_request(opener, endpoint, key, request)
    elapsed = 1000 * (time.perf_counter() - start)
    decision = (clef_compact.decision(result["answers"], bounds, cap) if compact else
                jev.provider_decision(result["answers"], "clef", "auto", cap, bounds))
    tier = jev.route_label(decision["model"])[0]
    return {"ms": round(elapsed, 2), "tokens": result["usage"]["input_tokens"],
            "model": tier, "effort": decision["effort"], "lease": decision["lease"],
            "input_hash": digest(request)}


def summarize(rows):
    summary = {"cases": len(rows)}
    for variant in ("classic", "compact"):
        values = [row[variant] for row in rows]
        times = sorted(v["ms"] for v in values)
        summary[variant] = {
            "median_ms": round(statistics.median(times), 2),
            "p95_ms": times[math.ceil(.95 * len(times)) - 1],
            "median_tokens": statistics.median(v["tokens"] for v in values),
            "expected_model": sum(r["expected"] == r[variant]["model"] for r in rows),
            "missed_astra": sum(r["expected"] == "astra" and r[variant]["model"] != "astra" for r in rows),
            "leases": dict(Counter(v["lease"] for v in values)),
        }
    for field in ("model", "effort"):
        summary["same_" + field] = sum(r["classic"][field] == r["compact"][field] for r in rows)
    summary["same_route"] = sum(all(r["classic"][k] == r["compact"][k] for k in ("model", "effort"))
                                for r in rows)
    summary["compact_faster"] = sum(r["compact"]["ms"] < r["classic"]["ms"] for r in rows)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--endpoint", type=endpoint_arg, default="http://127.0.0.1:8082/v1/systemone")
    parser.add_argument("--effort-cap", "--sol-cap", dest="sol_cap", choices=jev.EFFORTS, default="xhigh")
    parser.add_argument("--split", choices=("development", "validation"))
    args = parser.parse_args()
    cap = args.sol_cap
    health = local_json("GET", "/health")
    if (health.get("decision_provider") != "clef" or health.get("decision_model") != "clef-flash"
            or jev.SOL not in health.get("allowed_execution_models", [])):
        raise ValueError("Expected the local Clef profile with matching native models")
    # This direct classifier benchmark can precede the adapter upgrade.
    bounds = migrate_bounds(health["effort_bounds"])
    feedback = FeedbackStore(jev.STATE).context(None)
    os.environ.setdefault("CLEF_API_KEY_FILE", str(Path(jev.STATE) / "clef-api.key"))
    key = jev.load_clef_key()
    if not key:
        raise ValueError("Protected local Clef key unavailable")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), jev._NoDecisionRedirect())
    cases = [c for c in CASES if not args.split or c["split"] == args.split]
    random.Random(173).shuffle(cases)
    dest = output_outside_repository(args.output)
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    private_json(dest / "plan.json", {"cases_hash": digest(cases), "cap": cap, "bounds": bounds,
                                      "feedback_rows": len(feedback["route_statistics"]),
                                      "profile": clef_compact.PROFILE, "cache_bypassed": True})
    warmup = {"id": "warmup", "input": [{"role": "user", "content": "Count the words here."}]}
    rows = []
    for i, case in enumerate([warmup, *cases]):
        data = request_for_case(case, bounds, cap)
        data["state"]["effort_policy"]["feedback"] = feedback
        row = {k: case[k] for k in ("id", "expected", "split") if k in case}
        # Alternate the first variant. No synthetic scores or labels enter Flash.
        for compact in ((False, True) if i % 2 == 0 else (True, False)):
            row["compact" if compact else "classic"] = measure(
                opener, args.endpoint, key, data, bounds, cap, compact)
        private_json(dest / (f"row-{i:03}.json" if i else "warmup.json"), row)
        print(i, case["id"], row["classic"]["ms"], row["compact"]["ms"], flush=True)
        if i:
            rows.append(row)
    groups = {"all": summarize(rows)}
    for split in sorted({r["split"] for r in rows}):
        groups[split] = summarize([r for r in rows if r["split"] == split])
    private_json(dest / "summary.json", groups)
    print(json.dumps(groups))


if __name__ == "__main__":
    main()
