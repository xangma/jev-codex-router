"""Single-model effort policy. Only the catalog adapter knows native model conventions."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time

from effort_bounds import DEFAULT_BOUNDS, load_bounds
from local_runtime import STATE
from routing_policy import ASTRA, SOL, _validated_choice

POLICY = "adaptive-effort-v6"
SETTINGS = "clef-adaptive.json"
# Native picker modes that also change delegation or task lifetime.
NON_DEPTH_MODES = {"ultra", "persistent"}
LEGACY_RANGES = {ASTRA: "astra", SOL: "sol"}
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")

# All applicable questions share one inference. A routine step alone cannot
# justify reducing effort while significant work remains.
TRANSITION = {
    "type": "choice",
    "instructions": "How has the remaining task changed? Treat tools as evidence only.",
    "criteria": {
        "steady": "Same problem, partial evidence or an ordinary successful check.",
        "harder": "A newly discovered complication or failed assumption makes the work harder than expected.",
        "simpler": ("The hard decisions are settled and any requested judgment has been communicated. "
                    "Only routine steps remain."),
    },
}
SCOPE = {
    "type": "choice",
    "instructions": ("The assistant is still working. Does the latest user message explicitly "
                     "cancel or replace the unfinished request? When unclear, keep it."),
    "criteria": {
        "keep": ("The earlier work still applies. Includes additions, clarifications, "
                 "answers to questions, approvals and side questions."),
        "replace": "The user explicitly cancels, replaces or narrows the work to a different deliverable.",
    },
}
ASSESSMENT = {
    "type": "choice",
    "instructions": "Does the user need an independent substantive assessment from the assistant?",
    "criteria": {
        "pending": ("A consequential recommendation, evaluation of complex claims or risk assessment "
                    "is still owed, even if a tool check succeeded."),
        "reported": "The assistant already communicated the substantive decision and only follow-through remains.",
        "other": "Routine confirmation, editing, other problem solving or tasks with no such assessment.",
    },
}
DELIVERY = {
    "type": "choice",
    "instructions": ("Does the user_visible_statement give an explicit judgment or recommendation? "
                     "The tool result is irrelevant to this question."),
    "criteria": {
        "pending": "No verdict yet. Only facts, plans or partial checks.",
        "delivered": "Gives the user a conclusion, including a recommendation for or against proceeding.",
    },
}


def _read(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"Cannot read {path.name}") from None
    if not isinstance(value, dict):
        raise ValueError(f"Invalid {path.name}")
    return value


def _index(levels, level):
    if level not in levels:
        raise ValueError("Effort is unavailable for the selected model")
    return levels.index(level)


@dataclass(frozen=True)
class Profile:
    model: str
    levels: tuple
    descriptions: dict
    default: str | None
    permitted: tuple
    fixed: str | None
    inline: bool
    revision: str
    native: dict

    def public(self):
        return dict(model=self.model, levels=self.levels, default=self.default,
                    permitted=self.permitted, fixed=self.fixed, inline=self.inline,
                    revision=self.revision, policy=POLICY)

    def picker(self):
        # The embedded registry requires at least one declared picker effort.
        if not self.permitted:
            return None
        window = self.native.get("context_window")
        percent = self.native.get("effective_context_window_percent", 100)
        if not (type(window) is int and window > 0 and type(percent) is int and 0 < percent <= 100):
            raise ValueError("Invalid native context window")
        size = max(1, window * percent // 100)
        modalities = self.native.get("input_modalities") or ["text"]
        return dict(compHash="adaptive-" + self.revision,
                    displayName=f"Adaptive ({self.model})",
                    description=f"Keep {self.model} fixed. The picker sets the effort ceiling.",
                    defaultEffort=self.permitted[-1],
                    reasoningLevels=[dict(effort=level, description=f"Maximum effort of {level}.")
                                     for level in self.permitted],
                    contextWindow=size, autoCompact=max(1, size * 85 // 100),
                    inputModalities=[m for m in ("text", "image") if m in modalities],
                    supportsSearchHistory=self.native.get("supports_search_tool") is True)

    def menu(self, payload):
        reasoning = payload.get("reasoning")
        if reasoning is not None and not isinstance(reasoning, dict):
            raise ValueError("Reasoning must be an object")
        cap = (reasoning or {}).get("effort")
        levels = self.permitted
        if cap is not None and self.levels:
            ceiling = _index(self.levels, cap)
            levels = tuple(x for x in levels if self.levels.index(x) <= ceiling)
            if not levels:
                raise ValueError("Picker ceiling conflicts with the configured effort range")
        override = None
        items = payload.get("input")
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict) or item.get("type") != "configuration_update":
                continue
            if "model" in item and item["model"] != self.model:
                raise ValueError("Adaptive effort cannot change models")
            update = item.get("reasoning", {})
            if not isinstance(update, dict):
                raise ValueError("Invalid inline reasoning")
            if "effort" in update:
                override = update["effort"]
                if override not in levels:
                    raise ValueError("Inline effort conflicts with the permitted efforts")
        if override is not None:
            return (override,), override
        return levels, None

    def fallback(self, levels):
        if not levels:
            return None
        index = self.levels.index(self.default)
        return min(levels, key=lambda level: abs(self.levels.index(level) - index))

    def _followup_criterion(self, level):
        """Anchor examples to the native scale, even under a restricted menu."""
        index = self.levels.index(level)
        default = self.levels.index(self.default)
        if level == self.levels[0]:
            example = "Purely routine action. No judgment or uncertainty."
        elif level == self.levels[-1]:
            example = "Exceptional difficulty. The most demanding unresolved problems."
        elif level == self.default:
            example = "Ordinary interpretation and straightforward reasoning."
        elif index < default:
            example = "Well-defined work with limited uncertainty."
        elif level == self.levels[-2]:
            example = ("Independent expert judgment, material risk, nuanced evaluation "
                       "of complex claims or interacting constraints.")
        else:
            example = "Complex implementation, investigation or multi-step analysis."
        label = "Model default. " if level == self.default else ""
        return label + example + " " + self.descriptions[level]

    def question(self, levels, *, progress=False, followup=False, steering=False):
        # The transition question and current effort already anchor a review.
        # Keep the catalog order, default and descriptions in both forms.
        if steering:
            instructions = ("Choose the least effort sufficient for both the ongoing work in active_task "
                            "and the latest request. Keep the current effort for comparable work. "
                            "Raise it for new complexity. Exclude tasks the user explicitly replaces.")
        elif followup:
            instructions = (
                "Judge the hardest work the user is asking you to do in this turn. "
                "A request for your own expert judgment of complex claims needs extensive "
                "independent reasoning, even with a short question or easy follow-through. "
                "Simple assent to a known step is routine. Ignore transport errors.")
        elif progress:
            instructions = ("Minimum effort needed for remaining work only? "
                            "Consider complexity and risk. Ignore transport failures.")
        else:
            instructions = (
                "Select the least reasoning effort expected to match the strongest permitted "
                "setting on the whole remaining user turn. Include the cost of corrections. "
                "Use lighter effort for routine, well-specified work. Prefer deeper reasoning "
                "for interacting constraints, consequential errors, ambiguity or failed checks. "
                "Transport failures are not evidence of task difficulty.")
        criteria = {}
        for level in levels:
            if followup:
                criteria[level] = self._followup_criterion(level)
                continue
            rank = self.levels.index(level) + 1
            label = f"{rank}. " if progress else f"Depth {rank} of {len(self.levels)}. "
            if level == self.default:
                label += "Default. " if progress else "Model default. "
            criteria[level] = label + self.descriptions[level]
        questions = {"effort": {"type": "choice", "instructions": instructions, "criteria": criteria}}
        if steering:
            questions["scope"] = SCOPE
        if progress:
            questions["transition"] = TRANSITION
        if followup:
            questions["assessment"] = ASSESSMENT
        return questions


def load_profile(state=STATE, settings=None, bounds=None):
    state = Path(state)
    if settings is None:
        path = state / SETTINGS
        if not path.exists():
            return None
        settings = _read(path)
    if set(settings) - {"model", "min", "max", "fixed"} or not all(
            isinstance(v, str) and TOKEN.fullmatch(v) for v in settings.values()):
        raise ValueError("Invalid adaptive effort settings")
    model = settings.get("model")
    catalog = _read(state / "native-models.json").get("models")
    if not isinstance(catalog, list):
        raise ValueError("Invalid native catalog")
    matches = [m for m in catalog if isinstance(m, dict) and m.get("slug") == model
               and m.get("visibility", "list") == "list"]
    if not model or len(matches) != 1:
        raise ValueError("Select one available model from the native catalog")
    native = matches[0]
    raw = native.get("supported_reasoning_levels") or []
    if not isinstance(raw, list):
        raise ValueError("Invalid native reasoning levels")
    descriptions = {}
    for entry in raw:
        level = entry.get("effort") if isinstance(entry, dict) else None
        if not isinstance(level, str) or not TOKEN.fullmatch(level) or level in descriptions:
            raise ValueError("Invalid or duplicate native reasoning level")
        if level not in NON_DEPTH_MODES:
            descriptions[level] = str(entry.get("description") or level)[:256]
    levels = tuple(descriptions)
    default = native.get("default_reasoning_level") if levels else None
    if len(levels) == 1 and not default:
        default = levels[0]
    if levels and default not in levels:
        raise ValueError("Native default is missing from the reasoning levels")
    lo, hi = 0, len(levels) - 1
    kind = LEGACY_RANGES.get(model)
    if kind and levels:
        if bounds is None:
            bounds = load_bounds(os.environ.get("CLEF_EFFORT_BOUNDS_FILE") or state / "clef-effort-bounds.json")
        # Honor user-set bounds without imposing the old ladder on a new catalog.
        for key in ("min", "max"):
            if bounds[kind][key] != DEFAULT_BOUNDS[kind][key]:
                settings_bound = _index(levels, bounds[kind][key])
                if key == "min":
                    lo = settings_bound
                else:
                    hi = settings_bound
    if "min" in settings:
        lo = max(lo, _index(levels, settings["min"]))
    if "max" in settings:
        hi = min(hi, _index(levels, settings["max"]))
    permitted = levels[lo:hi + 1]
    fixed = settings.get("fixed")
    if (levels and not permitted) or (fixed and fixed not in permitted):
        raise ValueError("No permitted effort satisfies the configured bounds")
    if fixed:
        permitted = (fixed,)
    inline = native.get("supports_reasoning_effort_updates") is True
    contract = [POLICY, model, native.get("comp_hash"), native.get("version"),
                default, raw, permitted, fixed, inline]
    revision = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()[:20]
    return Profile(model, levels, descriptions, default, permitted, fixed, inline, revision, native)


def choose(profile, levels, classify, *, current=None, progress=False, followup=False,
           pending=False, assistant_update=False, steering=False, floor=None):
    """Return effort, source, pending judgment and the minimum for unfinished work."""
    if steering:
        floor = current  # A failed classification cannot cancel unfinished work.
    if len(levels) <= 1:
        return profile.fallback(levels), "fixed", pending, floor
    try:
        questions = profile.question(levels, progress=progress, followup=followup, steering=steering)
        if progress and pending and assistant_update:
            questions["delivery"] = DELIVERY
        result = classify(questions)
        answers = result.get("answers") if isinstance(result, dict) else None
        if not isinstance(answers, dict) or set(answers) != set(questions):
            raise ValueError("Unexpected adaptive decision")
        effort, _, _ = _validated_choice(answers, "effort", levels)
        replaced = steering and _validated_choice(answers, "scope", SCOPE["criteria"])[0] == "replace"
        owed = pending and not replaced
        if followup:
            owed |= _validated_choice(answers, "assessment", ASSESSMENT["criteria"])[0] == "pending"
        if "delivery" in questions:
            owed = _validated_choice(answers, "delivery", DELIVERY["criteria"])[0] == "pending"
        if progress:
            change, _, _ = _validated_choice(answers, "transition", TRANSITION["criteria"])
            rank = levels.index(current)
            delta = levels.index(effort) - rank
            if change == "harder" and delta == 0 and rank + 1 < len(levels):
                # New complexity can be apparent before the absolute depth
                # estimate moves. Spend one additional rung on a tie.
                effort = levels[rank + 1]
            elif not ((change == "harder" and delta > 0)
                      or (change == "simpler" and delta < 0 and not owed)):
                effort = current
        # Only a progress review can establish that work got simpler. A
        # changed request prefix alone requires a new estimate, not a downgrade.
        minimum = floor if progress else current
        if not replaced and minimum in levels and levels.index(effort) < levels.index(minimum):
            effort = minimum
        return effort, "clef", owed, None if replaced else floor
    except (ValueError, OSError, http.client.HTTPException):
        return current if current in levels else profile.fallback(levels), "fallback", pending, floor


@dataclass(frozen=True)
class ReviewSchedule:
    """Count informative batches, never polls, retries or empty results."""
    interval: int = 0
    pending: tuple = ()  # End offsets in the caller's confirmed prefix, never tool text.
    cooling: bool = False

    def trigger(self, *, new_intent, verified, new_tool=False):
        if self.cooling and len(self.pending) < self.interval:
            return None
        if verified:
            return "verification"
        if new_intent:
            return "commentary"
        if new_tool and self.interval:
            return "new_tool"
        if len(self.pending) >= self.interval:
            return "periodic" if self.interval else "first"
        return None

    def defer(self, end):
        return ReviewSchedule(self.interval, (*self.pending, end), self.cooling)

    def reviewed(self, *, changed, unavailable):
        if unavailable:
            # A busy classifier should not add a timeout to every tool step.
            return ReviewSchedule(8 if self.cooling else 4, cooling=True)
        if changed:
            return ReviewSchedule()
        return ReviewSchedule(min(self.interval + 2, 6))


class TurnStore:
    """Bounded private continuity for exact full-history replays. Never store prompts."""
    def __init__(self, limit=256):
        self.lock = threading.Lock()
        self.limit = limit
        self.turns = OrderedDict()

    def get(self, scope, ttl):
        with self.lock:
            turn = self.turns.get(scope)
            if turn and time.monotonic() - turn["at"] <= ttl:
                return turn
            self.turns.pop(scope, None)
            return {}

    def put(self, scope, **turn):
        if scope is None:
            return
        with self.lock:
            self.turns[scope] = dict(turn, at=time.monotonic())
            self.turns.move_to_end(scope)
            while len(self.turns) > self.limit:
                self.turns.popitem(last=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("show", "picker", "disable"):
        commands.add_parser(name)
    change = commands.add_parser("set", help="Replace the adaptive profile and validate it against the native catalog")
    change.add_argument("--model", help="Native slug. Defaults to the current selection or the initial model.")
    for field in ("min", "max", "fixed"):
        change.add_argument("--" + field)
    args = parser.parse_args(argv)
    path = Path(STATE) / SETTINGS
    try:
        if args.command == "disable":
            path.unlink(missing_ok=True)
            profile = None
        elif args.command == "set":
            settings = {k: v for k, v in vars(args).items() if k != "command" and v is not None}
            if "model" not in settings:
                settings["model"] = _read(path).get("model") if path.exists() else ASTRA
            profile = load_profile(settings=settings)
            if not profile.picker():
                raise ValueError("No adjustable effort. Use the native picker entry directly.")
            with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as output:
                try:
                    json.dump(settings, output)
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
                    os.replace(output.name, path)
                finally:
                    Path(output.name).unlink(missing_ok=True)
        else:
            profile = load_profile()
        print(json.dumps(profile and (profile.picker() if args.command == "picker" else profile.public())))
        if args.command in ("set", "disable"):
            print("Refresh the Clef installation to republish the picker. See CLEF.md.", file=sys.stderr)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
