"""Replay synthetic Flash decisions against Core ML without any executor calls."""
import argparse
from collections import defaultdict
from pathlib import Path
import random

from bench_clef_shadow import summarize
from calibrate_clef import digest, output_outside_repository, private_json
from clef_text_fixtures import EFFORT_CHECK
from clef_text_prompts import DEPTH_VARIANTS, prompt
from clef_text_references import (MEDIUM_CHECK, NATIVE_CAPS, PROFILES, TASKS,
                                  payload, read, reference, setup)
from shadow_collector import Worker, compare


def inputs(directory, profiles, cases, splits):
    plan, executor = setup(cases, profiles)
    if digest(plan) != digest(read(directory / "plan.json")):
        raise ValueError("Current settings and frozen references differ")
    for profile, (mode, cap) in profiles.items():
        if mode != "auto" or (profiles == PROFILES and cases == EFFORT_CHECK and profile != "wide"):
            continue
        for case in cases:
            if case["split"] not in splits:
                continue
            data = payload(profile, case, plan, executor)
            ref = reference(read(directory / profile / (case["id"] + ".json")), case, data)
            yield cap, data, ref


def run(directory, output, stage):
    if stage in ("development", "depth"):
        source = inputs(directory / "native-caps", NATIVE_CAPS, TASKS + EFFORT_CHECK, ["development"])
        names = ("boundary", "skill") if stage == "development" else DEPTH_VARIANTS
        jobs = [(cap, prompt(data, name), ref, name) for cap, data, ref in source for name in names]
    else:
        if stage == "native":
            source = inputs(directory / "native-caps", NATIVE_CAPS, TASKS + EFFORT_CHECK,
                            ["validation", "fresh", "effort"])
        elif stage == "medium":
            source = inputs(directory / "medium-check", MEDIUM_CHECK, EFFORT_CHECK, ["effort"])
        else:
            source = list(inputs(directory / "refs", PROFILES, TASKS, ["validation", "fresh"]))
            source.extend(inputs(directory / "effort-refs", PROFILES, EFFORT_CHECK, ["effort"]))
        jobs = []
        for cap, data, ref in source:
            name, candidate = "native-boundary", prompt(data, "boundary")
            jobs.append((cap, candidate, ref, name))
    random.Random(317).shuffle(jobs)
    root = output_outside_repository(output)
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    groups = defaultdict(list)
    with Worker() as worker:
        private_json(root / "plan.json", {"worker": worker.ready, "stage": stage, "n": len(jobs)})
        warmed = set()
        for cap, data, ref, name in jobs:
            labels = {"route": ref["flash"], "lease": ref["flash_lease"]}
            if (cap, name) not in warmed:
                compare(worker, data, labels, ref["flash_ms"])
                warmed.add((cap, name))
            result = compare(worker, data, labels, ref["flash_ms"])
            if result["status"] != "paired" or "text_route_probability" not in result:
                raise ValueError("Unpaired or unscored synthetic comparison")
            row = dict(ref, **result, prompt=name, sol_effort_cap=cap, text_input_hash=digest([data]))
            groups[(cap, name, ref["split"])].append(row)
    summary = {}
    for group, rows in sorted(groups.items()):
        name = "-".join(group)
        private_json(root / (name + ".json"), rows)
        summary[name] = s = summarize(rows)
        print(name, s["tier_agreement"], s["effort_agreement"], s["route_agreement"],
              "missed Sol", s["missed_flash_sol"], "at .50", s["confidence"]["0.5"])
    private_json(root / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refs-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stage", choices=["development", "depth", "existing", "native", "medium"], required=True)
    args = parser.parse_args()
    run(args.refs_root, args.output, args.stage)
