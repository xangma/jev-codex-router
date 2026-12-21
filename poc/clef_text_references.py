"""Freeze Flash decisions for synthetic prompt experiments. No executor calls."""
import argparse
import json
import os
import random
import time
import urllib.request
from pathlib import Path

from bench_clef_shadow import request
from calibrate_clef import digest, output_outside_repository, private_json
from calibration_routes import local_json
from clef_prompt_cases import CASES
from effort_bounds import validate_bounds
from eval_clef_prompts import local_request
import jev_server as jev
from clef_text_fixtures import EFFORT_CHECK, FRESH

PROFILES = {"auto": ("auto", "medium"), "local": ("auto-local", "medium"),
            "wide": ("auto", "max")}
MEDIUM_CHECK = {"auto": PROFILES["auto"]}
NATIVE_CAPS = {cap: ("auto", cap) for cap in ("xhigh", "high")}
TASKS = CASES + FRESH


def setup(tasks=TASKS, profiles=PROFILES):
    health = local_json("GET", "/health")
    if (health.get("decision_provider") != "clef" or health.get("decision_model") != "clef-flash"
            or health.get("allowed_execution_models") != [jev.SOL, jev.ASTRA]):
        raise ValueError("Expected matching local Clef Flash profile")
    bounds = validate_bounds(health["effort_bounds"])
    executor = jev.load_executor() if "local" in profiles else None
    if "local" in profiles and (not executor or not health.get("local_executor_configured")):
        raise ValueError("Local executor profile unavailable")
    plan = {"policy": health["policy_version"], "bounds": bounds, "profiles": profiles,
            "cases_hash": digest(tasks), "executor_hash": digest(executor)}
    return plan, executor


def payload(profile, case, plan, executor):
    mode, cap = plan.get("profiles", PROFILES)[profile]
    return request(case, plan["bounds"], cap, executor if mode == "auto-local" else None)


def read(path):
    return json.loads(path.read_text())


def reference(row, case, data):
    if (row["id"] != case["id"] or row["split"] != case["split"]
            or row["input_hash"] != digest(data)
            or row["flash"] not in data["questions"]["route"]["criteria"]
            or row["flash_lease"] not in data["questions"]["lease"]["criteria"]):
        raise ValueError("Flash reference does not match the current request")
    return {key: row[key] for key in ("id", "split", "input_hash", "flash", "flash_lease", "flash_ms")}


def collect(dest, reuse, tasks=TASKS, profiles=PROFILES):
    plan, executor = setup(tasks, profiles)
    os.environ.setdefault("CLEF_API_KEY_FILE", str(Path(jev.STATE) / "clef-api.key"))
    key = jev.load_clef_key()
    if not key:
        raise ValueError("Missing local classifier key")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), jev._NoDecisionRedirect())
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (dest/"plan.json").exists():
        if digest(read(dest/"plan.json")) != digest(plan):
            raise ValueError("Settings changed since collection started")
    else:
        private_json(dest/"plan.json", plan)
    rng = random.Random(173)
    # Keep the original wide-only effort run compatible with its saved plan.
    if profiles == PROFILES and tasks == EFFORT_CHECK:
        profiles = ("wide",)
    sources = {}
    for profile in profiles:
        mode, cap = plan["profiles"][profile]
        cached = {}
        if reuse.get(profile):
            root = reuse[profile]
            old = read(root/"plan.json")
            if (old["mode"], old["cap"], old["policy"], old["cases_hash"], old["reference"]) != (
                    mode, cap, plan["policy"], digest(CASES), "clef-flash"):
                raise ValueError("Cannot reuse different Flash profile")
            cached = {r["id"]: r for r in map(read, root.glob("row-*.json"))}
        sources[profile] = cached
    for split in dict.fromkeys(c["split"] for c in tasks):
        for profile in profiles:
            mode, cap = plan["profiles"][profile]
            cached = sources[profile]
            batch = [c for c in tasks if c["split"] == split]
            rng.shuffle(batch)
            for case in batch:
                data = payload(profile, case, plan, executor)
                path = dest / profile / (case["id"] + ".json")
                if path.exists():
                    reference(read(path), case, data)
                    continue
                if case["id"] in cached:
                    row = reference(cached[case["id"]], case, data)
                    row["source"] = "reused"
                else:
                    start = time.perf_counter()
                    result = local_request(opener, "http://127.0.0.1:8082/v1/systemone",
                                           key, {"model": "clef-flash", **data})
                    ms = 1000 * (time.perf_counter() - start)
                    answers = result["answers"]
                    jev.provider_decision(answers, "clef", mode, cap, plan["bounds"],
                                          executor if profile == "local" else None)
                    row = {"id": case["id"], "split": split, "input_hash": digest(data),
                           "flash": answers["route"]["choice"], "flash_lease": answers["lease"]["choice"],
                           "flash_ms": round(ms, 2), "source": "new"}
                private_json(path, row)
            print(profile, split, len(batch), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reuse-auto", type=Path, help="Prior matched native Flash run")
    parser.add_argument("--reuse-local", type=Path, help="Prior matched Auto Local Flash run")
    run = parser.add_mutually_exclusive_group()
    run.add_argument("--native-caps", action="store_true", help="Native Auto with high and xhigh ceilings")
    run.add_argument("--effort-check", action="store_true", help="Separate wide-cap stress test")
    run.add_argument("--medium-check", action="store_true", help="Medium-cap stress test")
    args = parser.parse_args()
    dest = output_outside_repository(args.output)
    if args.native_caps:
        collect(dest, {}, TASKS + EFFORT_CHECK, NATIVE_CAPS)
    elif args.medium_check:
        collect(dest, {}, EFFORT_CHECK, MEDIUM_CHECK)
    else:
        collect(dest, {"auto": args.reuse_auto, "local": args.reuse_local},
                EFFORT_CHECK if args.effort_check else TASKS)
