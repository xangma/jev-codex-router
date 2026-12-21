"""Compact native Auto policy. One Flash inference and no executor input edits."""
from effort_bounds import allowed_efforts
from routing_policy import (EFFORTS, MODEL_IDS, _validated_choice,
                            decision_from_answers)

PROFILE = "sol-astra-v1"

MODELS = {
    "sol": "Routine work, implementation, debugging, explanations and bounded analysis.",
    "astra": "Architecture, difficult investigations, concurrent failures, high risk, independent final review or recovery.",
}
DEPTH = {
    "low": "Mechanical execution.",
    "medium": "Bounded interpretation or implementation.",
    "high": "Nontrivial reasoning or debugging.",
    "xhigh": "Complex design or investigation, failed fixes, independent review or data-loss risk.",
    "max": "Exhaustive analysis of exceptionally difficult coupled risks.",
}


def compact_state(state):
    """Keep the current decision evidence. Lifetime counters stay in local reports."""
    policy = state["effort_policy"]
    short = {"mode": policy["mode"], "effort_cap": policy["sol_effort_cap"]}
    short["profile"] = PROFILE
    feedback = policy.get("feedback") or {}
    if feedback.get("recent_verification") or feedback.get("consecutive_failures"):
        short["feedback"] = {k: feedback[k] for k in ("recent_verification", "consecutive_failures")
                             if k in feedback}
    result = {**state, "effort_policy": short}
    cache = state.get("cache_state")
    if cache:
        result["cache_state"] = {
            "last_model": cache["last_model"],
            "context_k": cache["context_k"],
            "models": {name: {"state": row["state"], "effort": row["effort"]}
                       for name, row in cache["models"].items() if name in MODELS},
        }
    return result


def menus(bounds, cap):
    return {tier: choices for tier in MODELS
            if (choices := allowed_efforts(tier, bounds, cap))}


def effort_field(choices, tier):
    # Matching ranges need one effort answer shared by both models.
    return "effort" if len({tuple(v) for v in choices.values()}) == 1 else tier + "_effort"


def questions(bounds, cap):
    """Omit deterministic choices. Ask each variable effort conditional on its tier."""
    choices = menus(bounds, cap)
    if not choices:
        raise ValueError("No model has an allowed effort under this ceiling")
    result = {}
    if len(choices) > 1:
        result["model"] = {"type": "choice", "instructions": (
            "Which model can finish the remaining task safely? Prefer a capable hot model."),
            "criteria": MODELS}
    for tier, levels in choices.items():
        if len(levels) > 1:
            result[effort_field(choices, tier)] = {
                "type": "choice",
                "instructions": "How much reasoning does the remaining task require?",
                "criteria": {level: DEPTH[level] for level in levels}}
    result["lease"] = {"type": "choice", "instructions": "When should we reconsider?",
                       "criteria": {
                           "one_call": "After this step. Risk or complexity may change.",
                           "tool_chain": "When the tool changes.",
                           "user_turn": "Next user turn. Uniform work.",
                       }}
    return result


def _answer(answers, name, options, domain):
    if len(options) == 1:
        return {"choice": next(iter(options))}
    choice, probabilities, confidence = _validated_choice(answers, name, options)
    result = {"choice": choice, "confidence": confidence}
    if probabilities is not None:
        result["probabilities"] = {k: probabilities.get(k, 0) for k in domain}
    return result


def decision(answers, bounds, cap):
    """Validate the complete offered menu, including unused conditional answers."""
    choices = menus(bounds, cap)
    if not isinstance(answers, dict) or set(answers) != set(questions(bounds, cap)):
        raise ValueError("unexpected compact Clef answers")
    model = _answer(answers, "model", choices, MODEL_IDS)
    efforts = {tier: _answer(answers, effort_field(choices, tier), levels, EFFORTS)
               for tier, levels in choices.items()}
    return decision_from_answers({"astra_policy": {"choice": "normal"}, "model": model,
                                  "effort": efforts[model["choice"]], "lease": answers["lease"]})
