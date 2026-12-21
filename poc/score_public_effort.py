"""Task-disjoint evaluation of offline local predictions. Requires NumPy, no model calls."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import random
import statistics

import numpy as np

from calibrate_clef import digest, output_outside_repository, private_json
from public_effort_replay import VARIANTS, questions
from clef_calibration import log_scores
from routing_policy import EFFORTS


def load(root, *, paired_only=False):
    plan = json.loads((root / "inputs.json").read_bytes())
    states = {digest(s): s for s in plan["states"]}
    if len(states) != len(plan["states"]):
        raise ValueError("Input plan must use unique projections")
    labels = json.loads((root / "targets.json").read_bytes())["rows"]
    if {r["key"] for r in labels} != states.keys():
        raise ValueError("Target mismatch")
    if len({(r["key"], r["task"]) for r in labels}) != len(states):
        raise ValueError("Shared input across tasks")
    cap = plan["cap"]
    levels = EFFORTS[:EFFORTS.index(cap)+1]
    variants = ("text", "flash") if paired_only else VARIANTS
    rows = {v: {} for v in variants}
    filenames = ["text.jsonl", "flash.jsonl"]
    if not paired_only and (root / "binary.jsonl").is_file():
        rows["binary"] = {}
        filenames.append("binary.jsonl")
    for filename in filenames:
        for line in (root / filename).read_text().splitlines():
            r = json.loads(line)
            v, k = r["variant"], r["key"]
            if paired_only and filename == "text.jsonl" and v in VARIANTS and v not in rows:
                continue
            q = questions(cap, v)
            expected = v if v in ("binary", "flash") else "text"
            if v not in rows or k in rows[v] or filename != expected + ".jsonl":
                raise ValueError("Duplicate or misplaced prediction")
            if r["input_hash"] != digest({"state": states[k], "questions": q}):
                raise ValueError("Different classifier input")
            if r["effort"] not in q["effort"]["criteria"] or r["model"] not in ("sol", "astra"):
                raise ValueError("Invalid prediction")
            rows[v][k] = r
    if not all(scores.keys() == states.keys() for scores in rows.values()):
        raise ValueError("Incomplete replay")
    return levels, states, labels, rows


def folds(labels, n=5):
    """One assignment per task across all traces, including repeated states."""
    strata = defaultdict(set)
    for r in labels:
        stratum = r.get("category", "codex" if r.get("harness") == "codex" else "other")
        strata[stratum].add(r["task"])
    assignment = {}
    for name, tasks in sorted(strata.items()):
        ordered = sorted(tasks)
        random.Random("clef-public/v1/" + name).shuffle(ordered)
        for i, task in enumerate(ordered):
            if task in assignment:
                raise ValueError("Task belongs to multiple strata")
            assignment[task] = i % n
    return np.array([assignment[r["task"]] for r in labels])


def features(prediction, state, levels):
    """Available at decision time. No content, IDs, labels, timing or future steps."""
    return np.array([*log_scores(prediction["p"], levels), float(state.get("tool_error", False))])


def fit_logistic(x, y, weight, penalty=4.0):
    """L2 regularized logistic regression with fractional or binary targets."""
    mean = np.average(x, axis=0, weights=weight)
    scale = np.maximum(np.sqrt(np.average((x-mean)**2, axis=0, weights=weight)), 0.1)
    a = np.column_stack((np.ones(len(x)), (x-mean)/scale))
    reg = np.diag([0.1] + [penalty] * x.shape[1])
    coef = np.zeros(a.shape[1])
    for _ in range(30):
        p = 1 / (1 + np.exp(-np.clip(a @ coef, -30, 30)))
        grad = a.T @ (weight * (p-y)) + reg @ coef
        hess = (a.T * (weight*p*(1-p))) @ a + reg
        delta = np.linalg.solve(hess, grad)
        coef -= delta / max(1., np.linalg.norm(delta)/2.)
        if np.max(np.abs(delta)) < 1e-7:
            break
    return mean, scale, coef


def predict(x, y, test, weight, penalty=4.0):
    mean, scale, coef = fit_logistic(x, y, weight, penalty)
    b = np.column_stack((np.ones(len(test)), (test-mean)/scale))
    return 1 / (1 + np.exp(-np.clip(b @ coef, -30, 30)))


def task_weights(tasks):
    counts = Counter(tasks)
    # Each task gets one vote. Cap aggregate influence of many correlated steps.
    return np.array([1/counts[t] for t in tasks])


def beam_matrix(labels, levels, column):
    return np.array([[statistics.mean(pair[column] for pair in r["outcomes"][level])
                      for level in levels] for r in labels])


def crossfit(labels, levels, x, flash, fold=None, raw=None):
    """Fit fresh models for each fold. All tool-step and user-turn fits are separate."""
    if fold is None:
        fold = folds(labels)
    if raw is None:
        raw = np.zeros(len(x), dtype=int)
    tasks = np.array([r["task"] for r in labels])
    count = len(levels)
    scores = {k: np.full(len(x), -1, dtype=int) for k in ("mode", "ordinal", "public", "prior")}
    is_jev = labels[0]["dataset"] == "jev"
    if is_jev:
        hard = np.array([r["p_hard"] >= .5 for r in labels])
    else:
        # Each trial here belongs to Beam. Results are never sent to Clef.
        success = beam_matrix(labels, levels, 0)
        regret = success.max(axis=1, keepdims=True) - success
    for f in sorted(set(fold)):
        tr, te = fold != f, fold == f
        w = task_weights(tasks[tr])
        scores["prior"][te] = int(np.bincount(flash[tr], weights=w, minlength=count).argmax())

        def fit(y, wt=w):
            return predict(x[tr], y[tr], x[te], wt)

        # Ordered thresholds give P(effort >= k). Sort to remove threshold crossings.
        above = np.sort(np.column_stack([fit(flash >= k) for k in range(1, count)]), axis=1)[:, ::-1]
        mass = -np.diff(np.column_stack([np.ones(te.sum()), above, np.zeros(te.sum())]), axis=1)
        scores["mode"][te] = mass.argmax(axis=1)
        median = (above >= .5).sum(axis=1)
        scores["ordinal"][te] = median
        if is_jev:
            # Jev supports only a binary comparison. Change just the high/medium boundary.
            pos = np.average(hard[tr], weights=w)
            balanced = w / np.maximum(np.where(hard[tr], 2*pos, 2*(1-pos)), 1e-8)
            is_hard = fit(hard, balanced) >= .5
            scores["public"][te] = np.where(is_hard, np.maximum(raw[te], 2), np.minimum(raw[te], 1))
        else:
            loss = np.column_stack([fit(regret[:, k]) for k in range(count)])
            # Choose the lowest setting within two estimated pass-rate points of best.
            scores["public"][te] = (loss <= loss.min(axis=1, keepdims=True) + .02).argmax(axis=1)
    if any((v < 0).any() for v in scores.values()):
        raise ValueError("Unscored example")
    return scores


def jev_metrics(hard, pred, weights):
    def rate(mask):
        return np.average(pred[mask] == hard[mask], weights=weights[mask])
    recall, specificity = rate(hard), rate(~hard)
    return dict(balanced=(recall+specificity)/2, recall=recall, specificity=specificity,
                accuracy=np.average(hard == pred, weights=weights),
                missed=int((hard & ~pred).sum()), raised=int((~hard & pred).sum()))


def metrics(labels, levels, choices, flash, same_model):
    diff = choices - flash
    weights = task_weights([r["task"] for r in labels])
    out = dict(n=len(labels), tasks=len({r["task"] for r in labels}),
               choices=dict(Counter(levels[c] for c in choices)),
               effort=float((diff == 0).mean()), joint=float(((diff == 0) & same_model).mean()),
               model=float(same_model.mean()), mae=float(abs(diff).mean()),
               severe=int((diff <= -2).sum()), overshoot=int((diff >= 2).sum()),
               task_effort=np.average(diff == 0, weights=weights))
    if labels[0]["dataset"] == "jev":
        hard = np.array([r["p_hard"] >= .5 for r in labels])
        out["steps"] = jev_metrics(hard, choices >= 2, np.ones(len(labels)))
        out["task_weighted"] = jev_metrics(hard, choices >= 2, weights)
    else:
        index = np.arange(len(labels))
        success = beam_matrix(labels, levels, 0)
        cost = beam_matrix(labels, levels, 1)
        selected = success[index, choices]
        out.update(pass_rate=selected.mean(), tokens=cost[index, choices].mean(),
                   regret=(success.max(axis=1)-selected).mean(),
                   below_best=int((success.max(axis=1) > selected).sum()))
    return out


def evaluate(levels, states, labels, rows, fold=None):
    # Labels are deliberately kept separate from per-input prediction records.
    flash = np.array([levels.index(rows["flash"][r["key"]]["effort"]) for r in labels])
    results, choices = {}, {}
    teacher_model = [rows["flash"][r["key"]]["model"] for r in labels]
    for v in rows:
        preds = [rows[v][r["key"]] for r in labels]
        same_model = np.array([p["model"] == t for p, t in zip(preds, teacher_model)])
        candidates = {v: np.array([levels.index(p["effort"]) for p in preds])}
        if v == "binary":
            choices[v] = candidates[v]
            results[v] = metrics(labels, levels, choices[v], flash, same_model)
            continue
        x = np.stack([features(p, states[p["key"]], levels) for p in preds])
        for method, c in crossfit(labels, levels, x, flash, fold, candidates[v]).items():
            if v == "flash" and method != "public":
                continue
            if method == "prior" and v != "text":
                continue
            candidates[v + "_" + method] = c
        if v == "text":
            # Exploratory stress test after seeing the category transfer failure.
            candidates["text_floor"] = np.maximum(candidates[v], candidates["text_public"])
        for key, selected in candidates.items():
            choices[key] = selected
            results[key] = metrics(labels, levels, selected, flash, same_model)
    for i, level in enumerate(levels):
        choices["fixed_" + level] = np.full(len(flash), i)
        results["fixed_" + level] = metrics(labels, levels, choices["fixed_" + level], flash,
                                            np.array([rows["text"][r["key"]]["model"] == t
                                                      for r, t in zip(labels, teacher_model)]))
    return results, choices


def timing(rows):
    ms = sorted(r["ms"] for r in rows.values())
    return {"n": len(ms), "median": statistics.median(ms), "p95": ms[math.ceil(.95*len(ms))-1],
            "tokens": statistics.median(r["tokens"] for r in rows.values()),
            "buckets": dict(Counter(str(r["bucket"]) for r in rows.values()))}


def paired_intervals(labels, levels, choices, repeats=4000):
    """Paired deltas vs raw Text. Resample entire tasks, with predictions held fixed."""
    ids, which = np.unique([r["task"] for r in labels], return_inverse=True)
    tasks = len(ids)
    sizes = np.bincount(which)
    rng = np.random.default_rng(173)
    mult = rng.multinomial(tasks, np.ones(tasks)/tasks, size=repeats)

    def avg(values):
        by_task = np.bincount(which, weights=values) / sizes
        return mult @ by_task / tasks

    if labels[0]["dataset"] == "jev":
        hard = np.array([r["p_hard"] >= .5 for r in labels])
        pos, neg = avg(hard), avg(~hard)

        def values(c):
            hits = hard == (c >= 2)
            return {"balanced": (avg(hits & hard)/pos + avg(hits & ~hard)/neg)/2,
                    "effort": avg(c == choices["flash"])}
    else:
        success, tokens = [beam_matrix(labels, levels, j) for j in (0, 1)]
        index = np.arange(len(labels))

        def values(c):
            return {"pass_rate": avg(success[index, c]), "tokens": avg(tokens[index, c]),
                    "effort": avg(c == choices["flash"])}

    base = values(choices["text"])
    return {k: {field: np.quantile(v - base[field], [.025, .975]).tolist()
                for field, v in values(c).items()} for k, c in choices.items()}


def subset(labels, levels, rows, choices, select):
    group = [r for r, keep in zip(labels, select) if keep]
    results = {}
    for key, values in choices.items():
        variant = "text" if key.startswith("fixed_") else key.split("_")[0]
        same = np.array([rows[variant][r["key"]]["model"] == rows["flash"][r["key"]]["model"]
                         for r in group])
        results[key] = metrics(group, levels, values[select], choices["flash"][select], same)
    return results


def transfer(labels, levels, states, rows):
    """Test unseen task families on Beam and transfer between harnesses on Jev."""
    if labels[0]["dataset"] == "beam":
        assignment = np.array([r["category"] for r in labels])
        select = np.ones(len(labels), dtype=bool)
    else:
        assignment = np.array([r["harness"] == "codex" for r in labels])
        select = assignment
    if len(set(assignment)) < 2:
        raise ValueError("Need at least two independent groups")
    _, choices = evaluate(levels, states, labels, rows, assignment)
    return subset(labels, levels, rows, choices, select)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = output_outside_repository(args.directory)
    out = output_outside_repository(args.output)
    levels, states, targets, rows = load(root)
    report = {"levels": levels, "timing": {v: timing(pred) for v, pred in rows.items()}}
    replay = []
    for dataset in ("jev", "beam"):
        labels = [r for r in targets if r["dataset"] == dataset]
        assignment = folds(labels)
        results, choices = evaluate(levels, states, labels, rows, assignment)
        report[dataset] = results
        report[dataset + "_transfer"] = transfer(labels, levels, states, rows)
        report[dataset + "_intervals"] = paired_intervals(labels, levels, choices)
        if dataset == "jev":
            select = np.array([r["harness"] == "codex" for r in labels])
            report["codex"] = subset(labels, levels, rows, choices, select)
        else:
            for category in sorted({r["category"] for r in labels}):
                select = np.array([r["category"] == category for r in labels])
                report[category] = subset(labels, levels, rows, choices, select)
        for i, r in enumerate(labels):
            replay.append({"key": r["key"], "fold": int(assignment[i]),
                           "choices": {k: levels[v[i]] for k, v in choices.items()}})
    private_json(out, {"summary": report, "replay": replay})
    print("Scored", len(states), "unique inputs and", len(replay), "observations")


if __name__ == "__main__":
    main()
