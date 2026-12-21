#!/usr/bin/env python3
"""Replay a measured compact Flash run on the ANE, without running Flash again."""
import argparse
from collections import Counter
import json
from pathlib import Path
import time

from bench_clef_latency import summarize
from calibrate_clef import digest, output_outside_repository, private_json
from calibration_routes import request_for_case
from clef_prompt_cases import CASES
import clef_compact
from routing_policy import MODEL_IDS
from shadow_collector import BINARY, Worker


def replay(worker, request, bounds, cap):
    start = time.perf_counter()
    result = worker.infer(request)
    elapsed = 1000 * (time.perf_counter() - start)
    if "error" in result:
        raise ValueError("Text could not score a benchmark input")
    answer = clef_compact.decision(result["answers"], bounds, cap)
    tier = next(name for name, model in MODEL_IDS.items() if model == answer["model"])
    return {"model": tier, "effort": answer["effort"], "lease": answer["lease"],
            "ms": round(elapsed, 2), "tokens": result["tokens"], "bucket": result["bucket"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=BINARY)
    args = parser.parse_args()
    plan = json.loads((args.pairs / "plan.json").read_text())
    bounds, cap = plan["bounds"], plan["cap"]
    cases = {c["id"]: c for c in CASES}
    pairs = [json.loads(p.read_text()) for p in sorted(args.pairs.glob("row-*.json"))]
    if not pairs or digest([cases[p["id"]] for p in pairs]) != plan["cases_hash"]:
        raise ValueError("Missing or changed fixture")
    dest = output_outside_repository(args.output)
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    rows = []
    with Worker(args.binary) as worker:
        private_json(dest / "worker.json", worker.ready)
        for i, pair in enumerate(pairs):
            data = request_for_case(cases[pair["id"]], bounds, cap)
            request = {"state": clef_compact.compact_state(data["state"]),
                       "questions": clef_compact.questions(bounds, cap)}
            if digest({"model": "clef-flash", **request}) != pair["compact"]["input_hash"]:
                raise ValueError("Different Flash decision input")
            if not i:
                replay(worker, request, bounds, cap)
            row = {**pair, "text": replay(worker, request, bounds, cap)}
            rows.append(row)
            private_json(dest / f"row-{i+1:03}.json", row)
    report = {}
    for reference in ("classic", "compact"):
        compared = summarize([dict(r, classic=r[reference], compact=r["text"]) for r in rows])
        report[reference] = {k: compared[k] for k in ("same_model", "same_effort", "same_route")}
    report["cases"] = len(rows)
    report["text"] = compared["compact"]
    report["max_tokens"] = max(r["text"]["tokens"] for r in rows)
    report["buckets"] = dict(Counter(r["text"]["bucket"] for r in rows))
    private_json(dest / "summary.json", report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
