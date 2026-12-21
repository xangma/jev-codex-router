"""Fit and cross-check shadow calibration on cached public Text and Flash predictions."""
import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import time

import numpy as np

from calibrate_clef import output_outside_repository, private_json
import clef_calibration as cal
import clef_compact
import score_public_effort as score


@dataclass
class Example:
    label: dict
    state: dict
    text: dict
    flash: dict


def read(root):
    levels, states, labels, rows = score.load(root, paired_only=True)
    examples = []
    for label in labels:
        key = label["key"]
        state = states[key]
        step = {"beam": "user_turn", "jev": "tool_step"}[label["dataset"]]
        policy = state["effort_policy"]
        if (state["step"] != step or policy["effort_cap"] != levels[-1]
                or policy["profile"] != clef_compact.PROFILE or policy["mode"] != "auto"):
            raise ValueError("Unexpected replay step or routing policy")
        examples.append(Example(label, state, rows["text"][key], rows["flash"][key]))
    return levels, examples


def train(levels, examples):
    """Equal total weight per task. Public outcomes are reserved for evaluation."""
    weights = {}
    for step in cal.STEPS:
        group = [e for e in examples if e.state["step"] == step]
        if not group:
            raise ValueError("Need both tool steps and user turns")
        x = np.stack([cal.features(e.state, e.text["p"], levels) for e in group])
        w = score.task_weights([e.label["task"] for e in group])

        def fit(field, target):
            y = np.array([e.flash[field] == target for e in group])
            mean, scale, coef = score.fit_logistic(x, y, w)
            # Fold training-time centering and scaling into the affine map.
            slopes = coef[1:] / scale
            return [float(coef[0] - mean @ slopes), *slopes.tolist()]

        weights[step] = [fit("model", "astra"), *(fit("effort", e) for e in levels)]
    tools = sorted({e.state["tool"] for e in examples if e.state["step"] == "tool_step"})
    return {"header": cal.header(levels[-1]), "tools": tools, "weights": weights}


def crossfit(levels, examples, folds):
    """Use the actual collector scorer. Count every abstention as unchanged Text."""
    if len(folds) != len(examples) or len(set(folds)) < 2:
        raise ValueError("Need multiple held-out groups")
    results = [None] * len(examples)
    elapsed = []
    for fold in sorted(set(folds)):
        training = [e for e, f in zip(examples, folds) if f != fold]
        test = [i for i, f in enumerate(folds) if f == fold]
        if {e.label["task"] for e in training} & {examples[i].label["task"] for i in test}:
            raise ValueError("Task split across folds")
        fitted = cal.Calibration(train(levels, training))
        for i in test:
            e = examples[i]
            start = time.perf_counter_ns()
            results[i] = fitted.predict(e.state, e.text["p"], e.text["effort"])
            if results[i] is not None:
                elapsed.append((time.perf_counter_ns() - start) / 1e6)
    return results, elapsed


def report(levels, examples, results):
    def pair(row):
        return row["model"], row["effort"]

    flash = [pair(e.flash) for e in examples]
    raw = [pair(e.text) for e in examples]
    calibrated = [r or t for r, t in zip(results, raw, strict=True)]
    policies = {"text": raw, "calibrated": calibrated, "flash": flash}
    out = {"scored": sum(r is not None for r in results),
           "all": {k: cal.agreements(flash, v) for k, v in policies.items()}}
    for group in ("jev", "codex", "beam"):
        ids = [i for i, e in enumerate(examples) if group in (e.label["dataset"], e.label.get("harness"))]
        labels = [examples[i].label for i in ids]
        ref = [flash[i] for i in ids]
        efforts = {k: np.array([levels.index(v[i][1]) for i in ids]) for k, v in policies.items()}
        stats = {"scored": sum(results[i] is not None for i in ids)}
        for name, routes in policies.items():
            same = np.array([routes[i][0] == flash[i][0] for i in ids])
            stats[name] = score.metrics(labels, levels, efforts[name], efforts["flash"], same)
            stats[name].update(cal.agreements(ref, [routes[i] for i in ids]))
        stats["paired_95_delta_vs_text"] = score.paired_intervals(labels, levels, efforts)["calibrated"]
        out[group] = stats
    return out


def evaluate(levels, examples):
    labels = [e.label for e in examples]
    folds = score.folds(labels)
    results, elapsed = crossfit(levels, examples, folds)
    if not elapsed:
        raise ValueError("No compatible calibration inputs")
    transfer = [("beam", r["category"]) if r["dataset"] == "beam"
                else ("jev", r["harness"] == "codex") for r in labels]
    shifted, _ = crossfit(levels, examples, transfer)
    return {"tasks": len(set(r["task"] for r in labels)),
            "unique_inputs": len(set(r["key"] for r in labels)),
            "training_efforts": dict(Counter(e.flash["effort"] for e in examples)),
            "scorer_ms": dict(zip(("median", "p95"), np.percentile(elapsed, [50, 95]).tolist())),
            "held_out": report(levels, examples, results),
            "transfer": report(levels, examples, shifted)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New private directory outside Git")
    args = parser.parse_args()
    dest = output_outside_repository(args.output)
    levels, examples = read(output_outside_repository(args.directory))
    summary = evaluate(levels, examples)
    # Fit the portable artifact only after all held-out metrics are finalized.
    data = train(levels, examples)
    summary["calibration_id"] = cal.Calibration(data).id
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    private_json(dest / "report.json", summary)
    private_json(dest / "calibration.json", data)
    print("Held-out observations", summary["held_out"]["all"])
    print("Scorer ms", summary["scorer_ms"])


if __name__ == "__main__":
    main()
