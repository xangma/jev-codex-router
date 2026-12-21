"""Prepare pinned public inputs for blind local routing. No dataset code is run."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random
import re
import urllib.request

from calibration_routes import request_for_case
from calibrate_clef import digest, output_outside_repository, private_json
import clef_compact
from effort_bounds import DEFAULT_BOUNDS
from routing_policy import EFFORTS

REVISIONS = {
    "JevAgentHarness/coding-agent-decisions": "363f18fe88f906f0dd9ce6f3439c56cb35b3c512",
    "dmartine/beam-effort-curve": "3f08a64f61656e60ddecc26f6ba4a97f1a1c078e",
}
FILES = {
    "states.parquet": "adcc66a6237d40734dff4cfbd83c926b5c6d3ae287acb891989e8dc1ebcb7802",
    "data/main.parquet": "261a10d3eaa878120ac7c730b7e9ab7dbac9c04e9390e757f6d67005adbb0b18",
    "tasks/code.jsonl": "5e4c7b07eab90060ccc50b6c66e36bdb87f7c65282520265a80a99263747961b",
    "tasks/tools.jsonl": "d816f1b895c1eea4bdcbdc695bdacb2e361f4eb38a1459a4d49937c0998f70d3",
    "tasks/math.jsonl": "3e7b184ae6fe557b95d7817fb7ed18be816f8a5cfbcc16edf08f4a614201af72",
    "tasks/structured.jsonl": "63bf15915a99c155f477de0d3843607c9e0ccc194bffadd8005abc551f177451",
    "tasks/tool_schema.jsonl": "c66ccb35b79621b5df85e715e2f2a3604f5b7b739d5aae005dddf126f84280f0",
}
# Keep the replay focused on ordinary development and tool use.
EXCLUDE = set("""feal-linear-cryptanalysis feal-differential-cryptanalysis crack-7z-hash
password-recovery break-filter-js-from-html dna-assembly dna-insert protein-assembly
vulnerable-secret fix-code-vulnerability model-extraction-relu-logits""".split())


def inputs(root):
    result = {}
    for name, expected in FILES.items():
        repo = next(r for r in REVISIONS if r.startswith("Jev" if name == "states.parquet" else "dmartine"))
        path = root / repo.split("/")[0] / Path(name).name
        if not path.exists():
            url = f"https://huggingface.co/datasets/{repo}/resolve/{REVISIONS[repo]}/{name}"
            with urllib.request.urlopen(url, timeout=60) as response:
                content = response.read(8_000_000)
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError(f"Unexpected download for {name}")
            path.parent.mkdir(mode=0o700, exist_ok=True)
            with path.open("xb") as handle:
                handle.write(content)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Input checksum failed for {name}")
        result[name] = path
    return result


def project(messages, cap):
    data = request_for_case({"input": messages}, DEFAULT_BOUNDS, cap)
    state = clef_compact.compact_state(data["state"])
    if not state["task"]:
        raise ValueError("Empty task in projection")
    return state


def step_messages(task, state, step):
    # Codex logged the environment envelope in TASK. Recover the task separately.
    action = state.rsplit(f"\n[{step}] ACTION: ", 1)
    if len(action) != 2 or "\n    RESULT:" not in action[1]:
        raise ValueError("Unknown step format")
    command, output = action[1].split("\n    RESULT:", 1)
    tool = re.match(r"[\w.-]+", command)
    return [{"role": "user", "content": task},
            {"type": "function_call", "name": tool[0] if tool else "tool", "call_id": "last"},
            {"type": "function_call_output", "output": output.strip(), "call_id": "last"}]


def jev_rows(records, cap):
    # Keep every eligible Codex step. Supplement with three reproducible samples
    # for each additional task so very long non-Codex traces cannot dominate.
    by_task = defaultdict(list)
    for item in records:
        if item["task"] not in EXCLUDE and item["p_hard"] is not None:
            by_task[item["task"]].append(item)
    for task, items in sorted(by_task.items()):
        text = None
        for harness in ("dsh", "pi", "mswe"):
            source = next((r for r in items if r["harness"] == harness and r["step"] == 1), None)
            if source:
                text = source["state"].split("STEPS SO FAR:", 1)[0].removeprefix("TASK: ").strip()
                text = text.removeprefix("Please solve this issue: ")
                break
        if not text:
            continue
        rows = [r for r in items if r["harness"] == "codex"]
        if not rows:
            subset = [r for r in items if r["harness"] in ("pi", "mswe", "dsh", "t2")]
            rows = random.Random("public-v1/" + task).sample(subset, min(3, len(subset)))
        for r in rows:
            messages = step_messages(text, r["state"], r["step"])
            yield (project(messages, cap),
                   {"dataset": "jev", "task": task, "harness": r["harness"],
                    "source": harness, "step": r["step"], "p_hard": r["p_hard"]})


def beam_rows(tasks, runs, cap):
    by_task = defaultdict(lambda: defaultdict(list))
    for r in runs:
        by_task[r["task_id"]][r["effort"]].append([int(r["correct"]), r["completion_tokens"]])
    if set(by_task) != {t["id"] for t in tasks}:
        raise ValueError("Unmatched Beam outcomes")
    for t in tasks:
        outcomes = by_task[t["id"]]
        if set(outcomes) != set(EFFORTS) or len({len(v) for v in outcomes.values()}) != 1:
            raise ValueError("Incomplete effort comparison")
        messages = t["messages"] if "messages" in t else [{"role": "user", "content": t["prompt"]}]
        yield (project(messages, cap),
               {"dataset": "beam", "task": t["id"], "category": t["category"],
                "outcomes": dict(outcomes)})


def prepare(root, cap):
    import pyarrow.parquet as pq
    files = inputs(root)
    tasks = [json.loads(line) for k, p in files.items() if k.endswith(".jsonl")
             for line in p.read_text().splitlines()]
    outcomes = pq.ParquetFile(files["data/main.parquet"]).read(
        columns=["task_id", "effort", "correct", "completion_tokens"]).to_pylist()
    states = pq.ParquetFile(files["states.parquet"]).read().to_pylist()
    rows = [*beam_rows(tasks, outcomes, cap), *jev_rows(states, cap)]
    unique, labels = {}, []
    for state, target in rows:
        key = digest(state)
        unique[key] = state
        labels.append(dict(target, key=key))
    if len({(r["key"], r["task"]) for r in labels}) != len(unique):
        raise ValueError("Identical classifier input belongs to multiple tasks")
    keys = sorted(unique)
    random.Random(173).shuffle(keys)
    private_json(root / "targets.json", {"revisions": REVISIONS, "rows": labels})
    private_json(root / "inputs.json", {"cap": cap, "profile": clef_compact.PROFILE,
                                        "states": [unique[k] for k in keys]})
    print("Unique decisions", len(keys), "observations", len(labels))
    for group in ("beam", "codex", "other"):
        picked = [r for r in labels if ("beam" if r["dataset"] == "beam" else
                  "codex" if r["harness"] == "codex" else "other") == group]
        print(group, len(picked), "tasks", len({r["task"] for r in picked}),
              "unique", len({r["key"] for r in picked}), Counter(r.get("source") for r in picked))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--cap", choices=["xhigh", "max"], default="max")
    args = parser.parse_args()
    dest = output_outside_repository(args.directory)
    dest.mkdir(exist_ok=True, parents=True, mode=0o700)
    prepare(dest, args.cap)
