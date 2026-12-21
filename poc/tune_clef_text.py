"""Run bounded prompt comparisons on the local Core ML worker, using frozen Flash results."""
import argparse
from collections import Counter
from pathlib import Path
import random
import statistics
import time

from bench_clef_shadow import compact_text
from calibrate_clef import digest, output_outside_repository, private_json
from clef_text_references import PROFILES, TASKS, payload, read, reference, setup
from clef_text_fixtures import EFFORT_CHECK
from clef_text_prompts import (DECISIONS, SCALE, choices, depth_question,
                               focused_depth, prompt, tier_question)
from shadow_collector import Worker
from routing_policy import _validated_choice


FOCUSED = ("split-hazard", "split-consequences", "split-depth")
VARIANTS = ("direct", "short", "contrast", "explicit", "verbs", "minimal",
            "split-intent", "split-complexity", "split-direct",
            "boundary", "fixed", "simple", "budget", "scope", *DECISIONS, *SCALE)


# Frozen on the development split before measuring validation or fresh tasks.
SELECTED = {"auto": "skill", "local": "routine", "wide": "boundary"}
BASELINE = {"auto": "compact", "local": "original", "wide": "compact"}


def infer(worker, data, variant):
    requests = []
    tokens = 0

    def ask(body):
        nonlocal tokens
        reply = worker.infer(body)
        if "error" in reply:
            raise ValueError(reply["error"])
        requests.append(body)
        tokens += reply["tokens"]
        route, _, _ = _validated_choice(reply["answers"], "route", choices(body))
        lease, _, _ = _validated_choice(reply["answers"], "lease", body["questions"]["lease"]["criteria"])
        return route, lease

    start = time.perf_counter()
    if variant.startswith("split-"):
        style = variant.removeprefix("split-")
        if variant in FOCUSED:
            tier, lease = ask(tier_question(data, "complexity"))
            depth = focused_depth(data, tier, style)
        else:
            tier, lease = ask(tier_question(data, style))
            depth = depth_question(data, tier)
        levels = choices(depth)
        effort = next(iter(levels)) if len(levels) == 1 else ask(depth)[0]
        route = f"{tier}_{effort}"
    else:
        if variant == "original":
            body = data
        elif variant == "compact":
            body = compact_text(data)
        else:
            body = prompt(data, variant)
        if set(choices(body)) != set(choices(data)):
            raise ValueError("Route options changed")
        route, lease = ask(body)
    ms = round((time.perf_counter() - start) * 1000, 2)
    if route not in choices(data):
        raise ValueError("Ineligible route")
    return {"text": route, "text_lease": lease, "text_ms": ms, "passes": len(requests),
            "tokens": tokens, "text_input_hash": digest(requests)}


def group(rows):
    same = [r for r in rows if r["flash"].split("_")[0] == r["text"].split("_")[0]]
    both_sol = [r for r in same if r["flash"].startswith("sol_")]
    return {"n": len(rows), "model": len(same),
            "effort": sum(r["flash"].split("_")[1] == r["text"].split("_")[1] for r in rows),
            "both": sum(r["flash"] == r["text"] for r in rows),
            "miss_sol": sum(r["flash"].startswith("sol_") for r in rows) - len(both_sol),
            "same_sol": len(both_sol),
            "exact_sol": sum(r["flash"] == r["text"] for r in both_sol),
            "lease": sum(r["flash_lease"] == r["text_lease"] for r in rows),
            "ms": round(statistics.median(r["text_ms"] for r in rows), 2),
            "tokens": round(statistics.median(r["tokens"] for r in rows)),
            "pairs": dict(Counter(r["flash"]+"->"+r["text"] for r in rows))}


def run(args):
    tasks = EFFORT_CHECK if args.splits == ["effort"] else TASKS
    plan, executor = setup(tasks)
    if digest(plan) != digest(read(args.refs/"plan.json")):
        raise ValueError("Profile changed")
    root = output_outside_repository(args.output)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    jobs = []
    for profile in args.profiles:
        for case in tasks:
            if case["split"] not in args.splits:
                continue
            data = payload(profile, case, plan, executor)
            ref = reference(read(args.refs/profile/(case["id"]+".json")), case, data)
            if args.evaluate:
                variants = [SELECTED[profile]]
                if case["split"] == "fresh":
                    variants.append(BASELINE[profile])
            else:
                variants = args.variants
            jobs.extend((profile, variant, data, ref) for variant in variants)
    random.Random(173).shuffle(jobs)
    groups = {}
    with Worker() as worker:
        private_json(root/"plan.json", {
            **plan, "worker": worker.ready, "variants": args.variants,
            "selected": SELECTED if args.evaluate else None,
            "baseline": BASELINE if args.evaluate else None,
            "splits": args.splits, "tested": args.profiles})
        warmed = set()
        for profile, variant, data, _ in jobs:
            if (profile, variant) not in warmed:
                infer(worker, data, variant)
                warmed.add((profile, variant))
        for profile, variant, data, ref in jobs:
            row = {**ref, **infer(worker, data, variant), "profile": profile, "variant": variant}
            groups.setdefault((profile, variant, ref["split"]), []).append(row)
    summary = {}
    for key, rows in sorted(groups.items()):
        name = "/".join(key)
        summary[name] = result = group(rows)
        private_json(root / ("-".join(key) + ".json"), rows)
        print(name, *(f"{k}={v}" for k, v in result.items() if k not in ("pairs", "lease")), flush=True)
    private_json(root/"summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--variants", nargs="+", choices=(*VARIANTS, *FOCUSED, "original", "compact"))
    mode.add_argument("--evaluate", action="store_true", help="Frozen winners and fresh baselines")
    parser.add_argument("--profiles", nargs="+", choices=PROFILES, default=list(PROFILES))
    parser.add_argument("--splits", nargs="+", choices=("development", "validation", "fresh", "effort"))
    args = parser.parse_args()
    if args.evaluate and args.splits:
        parser.error("--evaluate uses validation and fresh cases")
    args.splits = args.splits or (["validation", "fresh"] if args.evaluate else ["development"])
    args.variants = args.variants or []
    if "effort" in args.splits and (args.splits != ["effort"] or args.profiles != ["wide"]):
        parser.error("Use --splits effort --profiles wide with the corresponding reference run")
    if any(len(set(items)) != len(items) for items in (args.variants, args.profiles, args.splits)):
        parser.error("Repeated variants, profiles or splits would double-count cases")
    if "compact" in args.variants and "local" in args.profiles:
        parser.error("The earlier compact prompt supports native profiles only")
    run(args)
