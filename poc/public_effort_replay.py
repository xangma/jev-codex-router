"""Classify blind public inputs on the local Mac. Never invoke an executor."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import time
import urllib.request

from calibration_routes import jev
from calibrate_clef import digest, output_outside_repository
import clef_compact
from effort_bounds import DEFAULT_BOUNDS
from eval_clef_prompts import local_request
from shadow_collector import Worker

ENDPOINT = "http://127.0.0.1:8082/v1/systemone"
VARIANTS = ("flash", "text", "ordered", "next")
BINARY_BOUNDS = {model: {"min": "medium", "max": "high"} for model in DEFAULT_BOUNDS}
ORDERED = {
    "low": "Straightforward or already solved. Execute, transform or summarize.",
    "medium": "Some choices in a bounded task.",
    "high": "Complex implementation or debugging.",
    "xhigh": "Resolve high risks, coupled failures, architecture or independent final review.",
    "max": "Exhaustive analysis of exceptionally difficult coupled risks.",
}
NEXT = {
    "low": "The next action is already known. Run it, wait, copy or report.",
    "medium": "Apply a known approach. Interpret results or implement a bounded change.",
    "high": "Work out a solution. Diagnose a new failure, design or compare approaches.",
    "xhigh": "Resolve interacting failures, major risks, difficult design or final review.",
    "max": "Exceptional unresolved risks requiring exhaustive analysis.",
}


def questions(cap, variant):
    result = clef_compact.questions(BINARY_BOUNDS if variant == "binary" else DEFAULT_BOUNDS, cap)
    effort = result["effort"]
    if variant in ("ordered", "next"):
        labels = NEXT if variant == "next" else ORDERED
        effort["criteria"] = {k: labels[k] for k in effort["criteria"]}
    if variant == "next":
        effort["instructions"] = "How much reasoning is needed for the next action given the latest result?"
    return result


def classify(state, cap, variant, worker, opener, key):
    body = {"state": state, "questions": questions(cap, variant)}
    start = time.perf_counter()
    if variant == "flash":
        result = local_request(opener, ENDPOINT, key, {"model": "clef-flash", **body})
        tokens = result["usage"]["input_tokens"]
    else:
        result = worker.infer(body)
        if "error" in result:
            raise ValueError("Text inference failed: " + result["error"])
        tokens = result["tokens"]
    ms = round((time.perf_counter() - start) * 1000, 2)
    answers = result["answers"]
    clef_compact.decision(answers, BINARY_BOUNDS if variant == "binary" else DEFAULT_BOUNDS, cap)
    return {"key": digest(state), "input_hash": digest(body), "variant": variant,
            "ms": ms, "tokens": tokens, "bucket": result.get("bucket"),
            **{k: answers[k]["choice"] for k in body["questions"]},
            "p": {k: answers[k].get("probabilities") for k in body["questions"]}}


def run(source, dest, variants, binary, limit):
    plan = json.loads(source.read_bytes())
    if plan["profile"] != clef_compact.PROFILE or plan["cap"] not in ("xhigh", "max"):
        raise ValueError("Wrong policy")
    cap = plan["cap"]
    flash = variants == ["flash"]
    if not flash and ("flash" in variants or not binary):
        raise ValueError("Run Flash independently from the Text worker")
    key = jev.load_clef_key() if flash else None
    if flash and not key:
        raise ValueError("Set CLEF_API_KEY_FILE to the local protected key path")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), jev._NoDecisionRedirect())
    seen = set()
    if dest.exists():
        for line in dest.read_text().splitlines():
            row = json.loads(line)
            seen.add((row["variant"], row["key"]))
    print("pid", os.getpid(), "profile", plan["profile"], "cap", cap, "variants", variants,
          "completed", len(seen), flush=True)
    with (nullcontext() if flash else Worker(binary)) as worker:
        if not flash:
            print(worker.ready, flush=True)
        warm = dict(plan["states"][0], task="Print OK.", step="user_turn")
        warm = {k: warm[k] for k in ("task", "step", "effort_policy")}
        classify(warm, cap, variants[0], worker, opener, key)
        with open(dest, "a", opener=lambda p, f: os.open(p, f, 0o600)) as handle:
            start = time.monotonic()
            for n, state in enumerate(plan["states"][:limit], 1):
                # Rotate order to avoid systematically warming one variant on the other.
                i = n % len(variants)
                for variant in variants[i:] + variants[:i]:
                    if (variant, digest(state)) in seen:
                        continue
                    row = classify(state, cap, variant, worker, opener, key)
                    print(json.dumps(row, allow_nan=False), file=handle, flush=True)
                if n % 50 == 0:
                    print(n, "inputs", round(time.monotonic() - start, 1), "s", flush=True)
            print("Finished", len(plan["states"][:limit]), "inputs", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("variants", nargs="+", choices=(*VARIANTS, "binary"))
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    run(args.inputs, output_outside_repository(args.output), args.variants, args.binary, args.limit)
