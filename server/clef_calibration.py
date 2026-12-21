"""Frozen Text score calibration for the one-way shadow collector. Standard library only."""
import hashlib
import json
import math

import clef_compact
from effort_bounds import DEFAULT_BOUNDS
from routing_policy import EFFORTS, LEASES, _validated_choice

VERSION = "clef-text-shadow-v1"
STEPS = ("user_turn", "tool_step")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def header(cap):
    questions = clef_compact.questions(DEFAULT_BOUNDS, cap)
    return {"version": VERSION, "cap": cap, "profile": clef_compact.PROFILE,
            "questions_sha256": fingerprint(questions)}


def log_scores(probabilities, levels):
    """Centered log probabilities in the same order for fitting and observation."""
    values = []
    for key, labels in (("effort", levels), ("model", ("sol", "astra")), ("lease", LEASES)):
        p = probabilities.get(key)
        if not isinstance(p, dict) or set(p) != set(labels):
            raise ValueError("Missing classifier distribution")
        # Reuse the router's range, finiteness and sum checks.
        _validated_choice({key: {"choice": max(p, key=p.get), "probabilities": p}}, key, labels)
        logs = [math.log(max(p[k], 1e-5)) for k in labels]
        mean = sum(logs) / len(logs)
        values.extend(x - mean for x in logs)
    return values


def features(state, probabilities, levels):
    """Only evidence available before the next action. Never persist excerpts."""
    task = state["task"]
    tail = state.get("tool_result_tail", "")
    tool = state.get("tool")
    counts = (len(task), task.count("\n"), sum(c.isdigit() for c in task),
              sum(c in "+-*/=^\\_{}<>%$" for c in task), len(tail), tail.count("\n"))
    return [*log_scores(probabilities, levels), bool(state.get("tool_error")),
            *map(math.log1p, counts), tool == "write_stdin", tool in ("apply_patch", "edit", "write"),
            "Process running" in tail, "Process exited with code 0" in tail]


def loss(actual, proposed):
    """Penalize large deviations and crossing the high-effort boundary downwards."""
    gap = actual - proposed
    return ((gap != 0) + .5 * (gap >= 2) + .25 * (gap <= -2)
            + .25 * (actual >= 2 > proposed))


def agreements(reference, candidate):
    """Paired counts shared by the private replay and the collector log report."""
    stats = dict(n=0, model_matches=0, effort_matches=0, joint_matches=0,
                 flash_astra=0, caught_astra=0, extra_astra=0, severe=0, overshoot=0)
    for (model, effort), (selected, level) in zip(reference, candidate, strict=True):
        stats["n"] += 1
        stats["model_matches"] += model == selected
        stats["effort_matches"] += effort == level
        stats["joint_matches"] += model == selected and effort == level
        stats["flash_astra"] += model == "astra"
        stats["caught_astra"] += model == selected == "astra"
        stats["extra_astra"] += model == "sol" and selected == "astra"
        gap = EFFORTS.index(effort) - EFFORTS.index(level)
        stats["severe"] += gap >= 2
        stats["overshoot"] += gap <= -2
    return stats


class Calibration:
    """One logistic fit for Astra and one per effort, specialized by step type."""
    def __init__(self, data):
        self.cap = data["header"]["cap"]
        if self.cap not in ("xhigh", "max") or data["header"] != header(self.cap):
            raise ValueError("Incompatible Text calibration")
        self.levels = EFFORTS[:EFFORTS.index(self.cap) + 1]
        self.questions = clef_compact.questions(DEFAULT_BOUNDS, self.cap)
        self.weights = data["weights"]
        if (not isinstance(data["tools"], list) or not data["tools"]
                or not all(isinstance(t, str) and t for t in data["tools"])):
            raise ValueError("Invalid calibration tool list")
        self.tools = frozenset(data["tools"])
        width = 1 + len(self.levels) + 2 + len(LEASES) + 1 + 10
        if set(self.weights) != set(STEPS):
            raise ValueError("Missing calibration step")
        for rows in self.weights.values():
            if (len(rows) != 1 + len(self.levels)
                    or any(len(row) != width for row in rows)
                    or any(type(x) not in (float, int) or not math.isfinite(x)
                           for row in rows for x in row)):
                raise ValueError("Invalid calibration coefficients")
        self.id = fingerprint(data)[:16]

    @classmethod
    def load(cls, path):
        with path.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError("Oversized calibration")
        return cls(json.loads(data))

    def predict(self, state, probabilities, effort):
        """Return a shadow suggestion or abstain. No access to the Flash reference."""
        step = state["step"]
        if (step not in STEPS or state.get("image") or state.get("tool_batch")
                or (step == "tool_step" and state.get("tool") not in self.tools)):
            return None
        x = [1., *features(state, probabilities, self.levels)]

        def sigmoid(w):
            z = sum(a * b for a, b in zip(w, x, strict=True))
            if not math.isfinite(z):
                raise ValueError("Invalid calibration score")
            return 1 / (1 + math.exp(-max(-30., min(30., z))))

        astra, *scores = map(sigmoid, self.weights[step])
        # All actions share the same normalizer for these one-vs-rest scores.
        costs = [sum(p * loss(i, j) for i, p in enumerate(scores)) for j in range(len(scores))]
        choice = costs.index(min(costs))
        if step == "user_turn":
            choice = max(choice, self.levels.index(effort))
        return ("astra" if astra >= .5 else "sol"), self.levels[choice]
