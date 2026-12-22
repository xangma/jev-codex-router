#!/usr/bin/env python3
"""Jev Codex Router — local server on 127.0.0.1:4319 for the Codex Router.

Receives Responses requests destined for the "jev/auto" model (the Codex
Router's "jev" generic provider), asks Jev (TypeSafe System One) for a tier
and a thinking depth, applies the routing policy, then relays to the Codex
Router's local caller edge (native session sharing enabled) — with no format
conversion: Responses in, Responses out, SSE relayed verbatim.

Jev remains the default decision provider. JEV_DECISION_PROVIDER=clef selects
an explicit loopback System One endpoint, model and protected Clef key file.
JEV_DECISION_TIMEOUT bounds either provider's call. JEV_BASELINE_MODEL optionally
sets the native model used on decision failure, by the kill switch and in shadow
mode; its default is Astra. A Clef failure never retries through hosted Jev.

Routing policy: Jev independently classifies the mandatory-Astra policy, chooses
one capability tier, one thinking depth and a bounded route lease in a single
typed request. Code combines those answers and forces Astra for pre-project
architecture, independent final code review or risk-focused review. Routine
quality checkpoints use ordinary capability routing. Every pair uses standard
speed. Confidence is logged without changing other valid choices. There are no
keyword overrides or production target proportions.
Technical Jev failures remain fail-open to astra @medium and are logged separately.

Measured routing (v11): every user turn, error, compaction and material tool-chain
transition is judged independently. A Jev-selected lease may reuse the exact
model/effort across clean continuations, avoiding a paid router call and cache
thrash without masking changed state. Jev sees bounded cache affinity for the
current private session: actual per-model cache-read evidence, its age and the
last measured context size. A successful call with no cache read is only
``warming``; it is never mislabeled as a hit. Capability remains primary, but a
sufficient hot model avoids a needless cold replay. Provider retries inside one
call retain its decision. The compact Jev projection is
judgment input only: the executing model always receives the caller's canonical
request in full, never that projection. Routing changes only transport controls
and may add Astra's documented configuration update. The prompt_cache_key
passes through untouched, allowing each selected model to reuse its own cache
for this session; caches are not assumed to be shared across different models.
Context continuity does not depend on those cache hits: every selected model
receives the full canonical request. Cache reuse only changes how much of that
identical prefix the provider must process and bill again.

Input handling (v8): Jev sees the current ask, never the thread — the task is
Codex's last user text, with Codex's own machine-generated envelopes stripped
(goal context, plugin catalog, environment, skills) and clipped head+tail.
Thread length never reaches the judge. A tool continuation adds a bounded
batch summary (errors first) and a short assistant-intent tail. The complete
history, instructions, tools, results and compaction handoff remain exclusively
in the canonical request sent to the executing model. A short context-dependent
ask such as "continue" also gets one bounded active-task summary: the goal
envelope when present, otherwise the preceding meaningful user ask; a short
confirmation also gets the last assistant proposal.
Fail-open: any Jev error → astra @medium. Kill switch: file
~/.codex/codex-router/jev-router.off → relay astra without a decision.
Shadow: file ~/.codex/codex-router/jev-router.shadow → decide and log the
route, but serve plain astra (quality-neutral data collection).
Debug: file ~/.codex/codex-router/jev-router.debug → dump request shapes
(jev-router-debug.jsonl) and transport counters (jev-router-debug-stream.log).
All POSTs require the parent's protected Jev provider credential. Diagnostic
logs are owner-only, bounded and contain no new prompt or generated-text excerpts.
Display: compact Clef Auto leaves assistant output text intact. Its route appears
in the local log and in streamed reasoning summaries when Codex displays them.
Other profiles can show a model and effort header on ordinary replies. A local
sentinel can hide the header. JSON-constrained responses stay unchanged.
The same rewriter keeps one response id across a relayed stream: a fallback stream
has already crossed the local edge once, so its terminal event carries a
re-encrypted id, and the Responses consumer in front of us refuses a completion
whose id differs from the one `response.created` announced.
Non-stream callers (auto-compaction checkpoints, litellm non-stream path)
receive the SSE stream reassembled into a single JSON response object.
Balance: sufficient capability and effort for the next decision, including
compaction. Capability profiles are priors; outcome quality requires evaluation.
Log: ~/.codex/codex-router/jev-router-live.jsonl

Codex-dry fallback: when native usage is exhausted — a manual flag file
(~/.codex/codex-router/jev-router.codex-dry) or an observed quota failure
(429 / usage-limit body) — the native model ladder is replaced until the window resets:
the embedded router discovers up to two compatible configured routes locally.
Jev never receives that inventory. Environment settings can still select
distinct standard/frontier targets explicitly. A quota failure flips the state
and retries the same canonical call; a successful native
call clears an auto state (never the manual flag). A fallback call that comes
back retryable (429/5xx) is tried once on a distinct configured candidate only,
before sending any error to the client. The decided depth travels with the call, mapped onto the Go
ladder (low/high/max): a low step stays low, medium and high become high, and
xhigh or above become max.
"""
import codecs
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from local_runtime import (
    STATE, LocalServer, append_private, authorized, local_secret, protect_logs,
)
import adaptive_effort
import clef_compact
from adaptive_feedback import TOOL_CALLS, TOOL_OUTPUTS, feedback_for, new_tool_in_batch, progress_previews
from diagnostic_output import preview_tool_outputs
from tool_results import output_text, tool_result_failed
from decision_cache import DecisionCache, model_version
from effort_bounds import allowed_efforts, clamp_effort, load_bounds
from local_executor import load_executor

from routing_policy import (ASTRA, CLEF_SOL_NAMES, EFFORTS, LUNA, NATIVE_MODELS, POLICY_VERSION,
                            PREVIOUS_ASTRA, PREVIOUS_SOL, QUESTIONS, RETIRED_LUNA, SOL, SOL_NAME, TERRA, TIERS,
                            _validated_choice, decision_from_answers, route)

CLEF_CACHE = DecisionCache()

HOME = os.path.expanduser("~")
ENV_PATH = os.path.join(HOME, ".hermes", ".env")
CALLER_SECRET_PATH = os.path.join(STATE, "caller-secret")
OFF_PATH = os.path.join(STATE, "jev-router.off")
SHADOW_PATH = os.path.join(STATE, "jev-router.shadow")
DEBUG_PATH = os.path.join(STATE, "jev-router.debug")
# Route headers are visible by default; this sentinel hides them. Presentation
# metadata is removed from replayed history, including legacy trailing signatures.
HIDE_SIGNATURE_PATH = os.path.join(STATE, "jev-router.hide-signature")
LOG_PATH = os.path.join(STATE, "jev-router-live.jsonl")

LISTEN = ("127.0.0.1", 4319)
ROUTER = ("127.0.0.1", 4202)

DISPLAY_NAME = "Auto (Jev)"
VERSION = "1.6"

API = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"
CLEF_MODELS = TIERS
CLEF_EFFORT_POLICY = "effort-bounds-v2"
CLEF_DEFAULT_CAPS = {"auto-cheap": "low", "auto": "medium", "auto-deep": "high"}
CLEF_MODES = {
    "auto-cheap": {"name": "Cheap", "efforts": EFFORTS,
                   "preference": "Prefer low effort. Spend more only when difficulty, uncertainty or failed checks justify it."},
    "auto": {"name": "Standard", "efforts": EFFORTS,
             "preference": "Balance effort against the difficulty and uncertainty of the next decision."},
    "auto-deep": {"name": "Deep", "efforts": EFFORTS,
                  "preference": "Favour careful reasoning on difficult decisions. Use low effort for trivial work and routine execution."},
}
CLEF_ALL_MODES = {**CLEF_MODES, "auto-local": {
    "name": "Local", "efforts": EFFORTS,
    "preference": "Prefer the configured local executor when sufficient; use Sol when its capability is needed. "
                  "Include replay, reasoning, retries and latency in total task cost. Cache never caps required capability.",
}}

CLEF_QUESTIONS = {
    "model": QUESTIONS["model"],
    "effort": {
        **QUESTIONS["effort"],
        "criteria": {
            **QUESTIONS["effort"]["criteria"],
            "high": (
                "Substantial debugging, architecture, trade-offs or bounded safety analysis. "
                "If xhigh is eligible, use it instead for validation of recovery from a "
                "potentially unusable system or lost data."
            ),
            "xhigh": (
                "Extended difficult investigation or broad synthesis. Risk-focused validation "
                "of potentially destructive/system-changing tests and recovery if normal boot, "
                "access or data is lost; examine coupled assumptions and failure paths."
            ),
        },
    },
    "lease": QUESTIONS["lease"],
}

CLEF_COMPLETION_CRITERIA = (
    "Assess capability and effort for the remaining authorized work through execution and "
    "verification, not merely the next easy tool call or a short reply. Low effort requires "
    "a known mechanical action with no unresolved diagnosis or interpretation. Higher effort "
    "cannot make a weaker model sufficient for unresolved investigation or substantial coding. "
    "Use task, active_task and previous_proposal to recognize corrections or resumption after "
    "an incomplete response. If the user has to prompt again because work stopped early, "
    "account for the unmet requirements and correction cost when judging sufficiency. "
    "The latest task is authoritative: earlier context may be unrelated or already completed. "
    "A successful source read, command or individual check does not establish task completion. "
    "User corrections are context, not verified failed checks; quota, transport and permission "
    "errors alone do not establish reasoning failure. "
)

CLEF_REVIEW_CRITERIA = (
    "Use Sol for substantive final or risk-focused review. Explaining a verified plan is "
    "different from establishing whether a proposed action or recovery plan is safe. A short "
    "question about what will be tested, whether to proceed, or what happens on failure "
    "requires review when consequences, assumptions or recovery remain unverified. "
    "A claim that backups, hashes or a rollback script were checked does not establish "
    "recovery from the failure under discussion independently of the affected system. "
    "Use xhigh when this review must reason across coupled failure modes that could lose "
    "data or leave a system unusable, including recovery without normal boot or remote access; "
    "honor the listed effort bounds and Sol cap. If that depth is not listed, use the deepest "
    "listed Sol effort rather than treating the review as routine. More effort cannot replace Sol's "
    "review capability. Successful reads, builds, hashes or individual preflight checks do "
    "not resolve the wider safety judgment: retain sufficient capability and depth through "
    "that review's tool steps and final assessment. Routine reporting or mechanical execution "
    "of an already verified plan need not inherit the completed review's difficulty. "
)


def clef_sol_cap(payload=None, mode="auto"):
    """Both native models respect the picker ceiling. Old aliases keep their defaults."""
    reasoning = (payload or {}).get("reasoning")
    if reasoning is not None and not isinstance(reasoning, dict):
        raise ValueError("Clef reasoning must be an object")
    cap = reasoning.get("effort") if reasoning else None
    if cap is None:
        return CLEF_DEFAULT_CAPS.get(mode, CLEF_DEFAULT_CAPS["auto"])
    if not isinstance(cap, str) or cap not in EFFORTS:
        raise ValueError("unsupported Clef effort cap")
    return cap


def clef_bounds(bounds=None):
    return bounds if bounds is not None else load_bounds(
        os.environ.get("CLEF_EFFORT_BOUNDS_FILE") or os.path.join(STATE, "clef-effort-bounds.json"))


def clef_effort(mode, effort, model=None, sol_cap=None, bounds=None):
    """Apply configured model bounds and intersect both native ranges with the picker ceiling."""
    effort = effort if effort in EFFORTS else "medium"
    if model in CLEF_MODELS:
        cap = sol_cap if sol_cap in EFFORTS else CLEF_DEFAULT_CAPS.get(mode, CLEF_DEFAULT_CAPS["auto"])
        effort = clamp_effort(model, effort, clef_bounds(bounds), cap)
    return effort


def clef_route(model, effort, mode="auto", sol_cap=None, bounds=None, executor=None):
    """One authoritative model/effort normalization for every Clef relay attempt."""
    bounds = clef_bounds(bounds)
    cap = sol_cap if sol_cap in EFFORTS else CLEF_DEFAULT_CAPS.get(mode, CLEF_DEFAULT_CAPS["auto"])
    if mode == "auto-local":
        if not executor:
            raise ValueError("Auto (Clef Local) requires a configured local executor")
        if model in (ASTRA, *RETIRED_LUNA):
            model = SOL
        if model == SOL and allowed_efforts(SOL, bounds, cap):
            return model, clef_effort(mode, effort, model, cap, bounds)
        if model == SOL:
            model = executor["model"]
        if model != executor["model"]:
            raise ValueError("Auto (Clef Local) permits only the configured executor or Sol")
        requested = EFFORTS.index(effort) if effort in EFFORTS else EFFORTS.index("medium")
        chosen = min(executor["efforts"], key=lambda value: abs(EFFORTS.index(value) - requested))
        return model, chosen
    if model in RETIRED_LUNA:
        model = SOL
    if model not in CLEF_MODELS:
        raise ValueError("Clef execution is restricted to Sol or Astra")
    if not allowed_efforts(model, bounds, cap):
        model = ASTRA if model == SOL else SOL
    return model, clef_effort(mode, effort, model, cap, bounds)



def local_transport_error(executor, clef_endpoint, snapshot=None):
    """Inspect only configured transport metadata; never return endpoint or credentials."""
    path = os.environ.get("MODEL_ROUTER_GENERIC_PROVIDERS") or os.path.join(STATE, "generic-providers.json")
    try:
        with open(os.path.expanduser(path), "rb") as handle:
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("oversized provider state")
        providers = json.loads(raw).get("providers", [])
        provider = next((item for item in providers if isinstance(item, dict)
                         and item.get("id") == executor["model"].split("/", 1)[0]), None)
        if not provider or provider.get("enabled") is not True:
            return "Local executor provider must be configured and enabled"
        if provider.get("adapter") not in ("openai-chat", "openai-responses"):
            return "Local executor requires a compatible generic provider adapter"
        local_url = urllib.parse.urlsplit(provider.get("baseUrl", ""))
        clef_url = urllib.parse.urlsplit(clef_endpoint)
        def address(url):
            host = url.hostname
            try:
                if ipaddress.ip_address(host).is_loopback:
                    host = "loopback"
            except ValueError:
                if host == "localhost":
                    host = "loopback"
            return host, url.port or (443 if url.scheme == "https" else 80)
        if local_url.scheme not in ("http", "https") or not local_url.hostname:
            return "Local executor provider endpoint is invalid"
        if address(local_url) == address(clef_url):
            return "Local executor must use a separate serving endpoint from Clef to avoid model eviction"
        models_path = os.environ.get("MODEL_ROUTER_USER_MODELS") or os.path.join(STATE, "user-models.json")
        with open(os.path.expanduser(models_path), "rb") as handle:
            raw_models = handle.read(1024 * 1024 + 1)
        if len(raw_models) > 1024 * 1024:
            raise ValueError("oversized model state")
        models = json.loads(raw_models).get("models", [])
        target = next((item for item in models if isinstance(item, dict)
                       and item.get("slug") == executor["model"]), None)
        if not target or target.get("provider") != provider["id"]:
            return "Local executor must select an exact curated model for its configured provider"
        upstream = target.get("upstreamModel")
        if (not isinstance(upstream, str) or not upstream
                or upstream in NATIVE_MODELS or upstream.split("/")[-1].startswith("gpt-")):
            return "Local executor cannot alias a native GPT model"
        window = target.get("contextWindow")
        if (not isinstance(window, int) or isinstance(window, bool)
                or executor["context_window"] > window):
            return "Local executor context window exceeds the registered model capacity"
        levels = target.get("reasoningLevels")
        supported = {level.get("effort") for level in levels if isinstance(level, dict)} if isinstance(levels, list) else set()
        if not set(executor["efforts"]).issubset(supported):
            return "Local executor efforts must be supported by the registered model"
        if snapshot is not None:
            identity = {"endpoint": provider["baseUrl"], "adapter": provider["adapter"],
                        "upstream": upstream, "context_window": window, "efforts": sorted(supported)}
            snapshot["fingerprint"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]

    except (OSError, ValueError, TypeError, AttributeError):
        return "Local executor provider configuration is unavailable"
    return None


def local_replay_error(payload, executor):
    """Conservative capability admission; never trim history to force a local fit."""
    if payload.get("previous_response_id"):
        return "Local execution requires full conversation replay"
    constraints = _fallback_constraints(payload)
    reasoning_output = payload.get("max_output_tokens")
    reserve = reasoning_output if isinstance(reasoning_output, int) and not isinstance(reasoning_output, bool) else 8192
    if constraints["estimated_tokens"] + max(0, reserve) > executor["context_window"]:
        return "Conversation exceeds the local executor context window"
    if constraints["image"]:
        return "Local executor is configured for text input only"
    if constraints["search_mode"] or constraints["search_history"]:
        return "Native hosted search requires Sol"
    return None

def clef_questions(mode="auto", sol_cap=None, bounds=None, executor=None, local_eligible=True):
    bounds = clef_bounds(bounds)
    cap = sol_cap if sol_cap in EFFORTS else CLEF_DEFAULT_CAPS.get(mode, CLEF_DEFAULT_CAPS["auto"])
    criteria = {}
    if mode == "auto-local":
        if not executor:
            raise ValueError("Auto (Clef Local) requires a configured local executor")
        for effort in executor["efforts"] if local_eligible else ():
            criteria[f"local_{effort}"] = (
                executor["name"] + ": " + executor["description"] + " Reasoning effort " + effort + ": "
                + CLEF_QUESTIONS["effort"]["criteria"][effort])
        for effort in allowed_efforts(SOL, bounds, cap):
            criteria[f"sol_{effort}"] = (
                CLEF_QUESTIONS["model"]["criteria"]["sol"] + " Reasoning effort " + effort + ": "
                + CLEF_QUESTIONS["effort"]["criteria"][effort])
        return {"route": {"type": "choice", "instructions": (
            "Choose the least costly sufficient model and effort pair for remaining work. Only the "
            "configured local executor and Sol are allowed. "
            "Model capability and effort are separate. Use only listed pairs, honoring model bounds "
            "and the user's hard Sol effort cap " + cap + ". The cap is an upper limit, not a target. "
            + CLEF_COMPLETION_CRITERIA + CLEF_REVIEW_CRITERIA
            + CLEF_ALL_MODES[mode]["preference"] + " Preserve a sufficient warm route for uniform work. "
            "Local and GPT caches cannot transfer. A switch can require cold replay; cache evidence "
            "is measured, not a guarantee. Local cache reuse also requires the recorded effort; "
            "a different effort may change the chat-template prefix and require a fresh replay. "
            "Never infer capability failure from quota, transport or "
            "permission errors. Context size must fit the executor's context_window. "
            "Use recent_route_failure and effort_policy.feedback for actual failed checks."
        ), "criteria": criteria}, "lease": QUESTIONS["lease"]}
    for name, model in (("sol", SOL), ("astra", ASTRA)):
        for effort in allowed_efforts(model, bounds, cap):
            criteria[f"{name}_{effort}"] = (
                CLEF_QUESTIONS["model"]["criteria"][name] + " Reasoning effort " + effort + ": "
                + CLEF_QUESTIONS["effort"]["criteria"][effort])
    if not criteria:
        raise ValueError("No model has an allowed effort under this ceiling")
    return {"route": {"type": "choice", "instructions": (
        "Choose the least costly sufficient model and effort pair for remaining work. "
        "Sol handles ordinary implementation and debugging. Use Astra for architecture, "
        "difficult diagnosis, independent final review or material risk. Assess reasoning "
        "depth separately. Both models must respect the effort ceiling " + cap + ". "
        + CLEF_COMPLETION_CRITERIA + CLEF_MODES[mode]["preference"] + " "
        "Prefer a sufficient hot model. Verified repeated failed checks can justify deeper "
        "diagnosis. Passing checks and routine next steps can justify less. Route statistics "
        "are observed costs and check counts, not calibrated success probabilities."
    ), "criteria": criteria}, "lease": QUESTIONS["lease"]}


def execution_decision(decision, provider, mode="auto", sol_cap=None, bounds=None, executor=None):
    """Clef's explicit user ceiling applies to old leases and old policy answers too."""
    if decision["model"] in RETIRED_LUNA:
        decision = {**decision, "requested_model": decision["model"], "model": SOL, "gate": "retired_model"}
    if provider == "clef":
        decision = {**decision}
        before_model = decision["model"]
        decision["model"], decision["effort"] = clef_route(
            decision["model"], decision["effort"], mode, sol_cap, bounds, executor)
        if decision["model"] != before_model:
            decision.setdefault("requested_model", before_model)
            decision["gate"] = "clef_effort_bounds"
    return decision


def provider_decision(answers, provider, mode="auto", sol_cap=None, bounds=None, executor=None, local_eligible=True):
    if provider == "clef" and isinstance(answers, dict):
        bounds = clef_bounds(bounds)
        if "route" in answers:
            choices = clef_questions(mode, sol_cap, bounds, executor, local_eligible)["route"]["criteria"]
            choice, probabilities, confidence = _validated_choice(answers, "route", choices)
            name, effort = choice.split("_", 1)
            decision = decision_from_answers({
                "astra_policy": {"choice": "normal"},
                "model": {"choice": "sol" if name == "local" else name, "confidence": confidence},
                "effort": {"choice": effort, "confidence": confidence},
                "lease": answers.get("lease"),
            })
            if name == "local":
                decision.update(model=executor["model"], base_model=executor["model"])
            decision["probabilities"]["route"] = probabilities
            if probabilities is not None:
                decision["probabilities"]["model"] = {
                    tier: sum(value for key, value in probabilities.items() if key.startswith(tier + "_"))
                    for tier in (("local", "sol") if mode == "auto-local" else ("sol", "astra"))}
                decision["probabilities"]["effort"] = {
                    depth: sum(value for key, value in probabilities.items() if key.endswith("_" + depth))
                    for depth in EFFORTS}
                lease_probability = decision["chosen_probability"]
                decision["chosen_probability"] = min(probabilities[choice], lease_probability) if lease_probability is not None else probabilities[choice]
            return execution_decision(decision, provider, mode, sol_cap, bounds, executor)
        if mode == "auto-local":
            raise ValueError("Auto (Clef Local) requires a joint local/Sol route decision")
        # Compatibility for historical independent decisions and old leases.
        answers = {**answers}
        answers.setdefault("astra_policy", {"choice": "normal"})
    return execution_decision(decision_from_answers(answers), provider, mode, sol_cap, bounds, executor)


def decision_config(default_timeout=4.0):
    """Explicit provider selection; invalid local configuration never selects Jev."""
    provider = os.environ.get("JEV_DECISION_PROVIDER", "jev").strip().lower()
    if provider not in ("jev", "clef"):
        raise ValueError("JEV_DECISION_PROVIDER must be jev or clef")
    try:
        timeout = float(os.environ.get("JEV_DECISION_TIMEOUT", default_timeout))
    except (TypeError, ValueError):
        raise ValueError("JEV_DECISION_TIMEOUT must be finite and positive") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("JEV_DECISION_TIMEOUT must be finite and positive")
    baseline = os.environ.get("JEV_BASELINE_MODEL", SOL if provider == "clef" else ASTRA).strip()
    # Older installers persisted concrete IDs. Follow the configured tier on upgrade.
    baseline = {**dict.fromkeys(("luna", *RETIRED_LUNA), SOL), "sol": SOL, "astra": ASTRA,
                "gpt-6.2-astra": ASTRA, PREVIOUS_SOL: SOL,
                **dict.fromkeys(CLEF_SOL_NAMES, SOL), PREVIOUS_ASTRA: ASTRA}.get(baseline, baseline)
    if baseline not in TIERS:
        raise ValueError("JEV_BASELINE_MODEL must select Sol or Astra")
    endpoint, model = API, MODEL
    if provider == "clef":
        endpoint = os.environ.get("CLEF_ENDPOINT", "").strip()
        model = os.environ.get("CLEF_MODEL", "").strip()
        try:
            parsed = urllib.parse.urlsplit(endpoint)
            address = ipaddress.ip_address(parsed.hostname or "")
            valid = (parsed.scheme in ("http", "https") and address.is_loopback
                     and parsed.path == "/v1/systemone" and parsed.port != 0
                     and parsed.username is None and parsed.password is None
                     and not parsed.query and not parsed.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("CLEF_ENDPOINT must be an HTTP(S) loopback IP /v1/systemone URL")
        if not model or any(ord(ch) < 32 for ch in model):
            raise ValueError("CLEF_MODEL must be configured")
        if not os.environ.get("CLEF_API_KEY_FILE", "").strip():
            raise ValueError("CLEF_API_KEY_FILE must be configured")
    config = {"provider": provider, "endpoint": endpoint, "model": model,
              "timeout": timeout, "baseline": baseline}
    if provider == "clef":
        policy = os.environ.get("CLEF_AUTO_POLICY", "compact")
        if policy not in ("compact", "classic"):
            raise ValueError("CLEF_AUTO_POLICY must be compact or classic")
        config["clef_profile"] = clef_compact.PROFILE if policy == "compact" else "classic"
        config["effort_bounds"] = clef_bounds()
        try:
            config["local_executor"] = load_executor(
                os.environ.get("CLEF_LOCAL_EXECUTOR_FILE") or os.path.join(STATE, "clef-local-executor.json"))
        except (ValueError, OSError):
            # Optional local configuration cannot disable the native profile.
            config["local_executor"] = None
            config["local_executor_error"] = "invalid local executor configuration"
        if config["local_executor"]:
            transport = {}
            config["local_executor_error"] = local_transport_error(config["local_executor"], endpoint, transport)
            config["local_executor_transport"] = transport
    return config


def load_clef_key():
    """Read only Clef's explicit, owner-only raw key file; never discover Jev keys."""
    path = os.environ.get("CLEF_API_KEY_FILE", "").strip()
    if not path:
        return ""
    try:
        fd = os.open(os.path.expanduser(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid != os.getuid()):
                return ""
            raw = handle.read(4097)
            key = raw.strip()
            if len(raw) > 4096 or any(ch.isspace() for ch in key):
                return ""
            return key
    except (OSError, UnicodeError):
        return ""


def load_decision_key(config=None):
    config = decision_config() if config is None else config
    return load_clef_key() if config["provider"] == "clef" else load_key()


ADAPTIVE_TURNS = adaptive_effort.TurnStore()


def adaptive_health(config):
    try:
        profile = adaptive_effort.load_profile(STATE, bounds=config["effort_bounds"])
        return profile.public() if profile else None
    except ValueError as exc:
        return {"error": str(exc)}


def decision_health():
    """Configuration status only: does not claim provider authentication or readiness."""
    try:
        config = decision_config()
        return {"decision_provider": config["provider"], "decision_model": config["model"],
                "decision_configured": bool(load_decision_key(config)),
                "decision_timeout": config["timeout"], "baseline_model": config["baseline"],
                "allowed_execution_models": list(CLEF_MODELS if config["provider"] == "clef" else TIERS),
                **({"auto_modes": (CLEF_ALL_MODES if config.get("local_executor")
                                   and not config.get("local_executor_error") else CLEF_MODES),
                    "local_executor": config.get("local_executor"),
                    "local_executor_configured": bool(config.get("local_executor")) and not config.get("local_executor_error"),
                    "local_executor_error": config.get("local_executor_error"),
                    "local_execution_models": ([config["local_executor"]["model"], SOL]
                                               if config.get("local_executor") else []), "effort_policy": CLEF_EFFORT_POLICY,
                    "effort_bounds": config["effort_bounds"],
                    "astra_efforts": allowed_efforts(ASTRA, config["effort_bounds"]),
                    "effort_caps": list(EFFORTS), "sol_effort_caps": list(EFFORTS),
                    "default_sol_effort_cap": CLEF_DEFAULT_CAPS["auto"],
                    "legacy_sol_effort_caps": {key: value for key, value in CLEF_DEFAULT_CAPS.items() if key != "auto"},
                    "clef_profile": config["clef_profile"],
                    "adaptive_effort": adaptive_health(config),
                    "clef_decision_cache": CLEF_CACHE.statistics()}
                   if config["provider"] == "clef" else {})}
    except ValueError as exc:
        return {"decision_provider": "invalid", "decision_configured": False,
                "decision_config_error": str(exc)}


# Generic ask surface (POST /ask): a thin typed pass-through to System One for
# callers that own their question set — the in-app browser chooser is the first
# one. No routing policy, no logging of the caller's state.
ASK_PATHS = ("/ask", "/v1/ask")
ASK_MAX_BYTES = 256 * 1024
ASK_MAX_STATE_CHARS = 120_000
ASK_MAX_QUESTIONS = 40
ASK_TIMEOUT = 15.0
ASK_TYPES = ("noul", "choice", "score")
RESPONSE_MAX_BYTES = 64 * 1024 * 1024
READ_TIMEOUT = 15

# Codex-dry fallback: used ONLY while native (ChatGPT) usage is exhausted.
# These environment variables remain an operator override. Without either one,
# candidates are discovered from the embedded parent router only after native
# quota exhaustion; healthy OpenAI turns pay no provider-discovery cost.
FALLBACK_OVERRIDE = bool(
    os.environ.get("JEV_FALLBACK_STANDARD") or os.environ.get("JEV_FALLBACK_FRONTIER")
)
GO_STANDARD = os.environ.get("JEV_FALLBACK_STANDARD", "deepseek/deepseek-v4.1-flash")
GO_FRONTIER = os.environ.get("JEV_FALLBACK_FRONTIER", GO_STANDARD)
GO_TANDEM = tuple(dict.fromkeys((GO_STANDARD, GO_FRONTIER)))
ROUTER_CONTROL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "router", "src", "control.mjs",
)
FALLBACK_DISCOVERY_TIMEOUT = 6.0
FALLBACK_CACHE_TTL = 30.0
_fallback_cache = {}
_fallback_cache_lock = threading.Lock()
# The conservative fallback thinking ladder. Existing Go routes declare low/high/max where the
# native native model ladder exposes low/medium/high/xhigh/max, so a depth keeps its meaning
# by landing on the middle rung instead of collapsing onto the floor: Jev says
# "medium" about work it wants done carefully, and DeepSeek documents its `low`
# as "no deep reasoning needed". The API forwarder clamps the value a second time
# onto the route's declared ladder, so nothing off-ladder can reach a provider.
TANDEM_EFFORT = {
    "none": "low", "minimal": "low", "low": "low",
    "medium": "high", "high": "high",
    "xhigh": "max", "max": "max", "ultra": "max",
}
# A status another configured candidate might still answer. Gateways can report
# a spent allowance with the same 429/503 shape as a transient one, so one more
# bounded attempt is worth it before the turn is lost. Nothing has reached
# the client at this point: the forwarder only returns a retryable status before
# it writes anything.
RETRYABLE_TANDEM_STATUS = frozenset({402, 408, 425, 429, 500, 502, 503, 504})
DRY_MANUAL_PATH = os.path.join(STATE, "jev-router.codex-dry")
DRY_STATE_PATH = os.path.join(STATE, "jev-router.codex-dry.json")
DRY_COOLDOWN_S = 30 * 60
DRY_REPROBE_S = 60
# ponytail: one server process owns this gate; use a shared lease if workers multiply.
_dry_probe_lock = threading.Lock()
_dry_probe_after = 0.0
# The edge announces when the exhausted window reopens, so an automatic flip
# expires at that instant (plus a small skew). A bounded probe also catches
# early quota resets; the horizon caps bogus or hostile announcements.
DRY_RESET_SKEW_S = 5
DRY_MAX_HORIZON_S = 7 * 24 * 3600
QUOTA_RX = re.compile(
    r"(?i)(rate[ _-]?limit|out_of_usage|usage limit|hit your usage|insufficient_quota|quota)")

# The events that close a Responses stream and repeat the response id it opened
# with. A relayed fallback stream is rewritten onto that opening id.
TERMINAL_EVENT_TYPES = ("response.completed", "response.incomplete", "response.failed")

DIGEST_CHARS = 280
INTENT_CHARS = 160
PROPOSAL_CHARS = 480
PROPOSAL_HEAD_CHARS = 320

# A compact task budget spent as a head+tail window
# so the tail survives: Codex puts its own blocks around the user's text, and the
# ask itself can be the last thing in a long paste. 250 + marker + 141 <= 400.
TASK_CHARS = 400
TASK_HEAD_CHARS = 250
TASK_TAIL_CHARS = TASK_CHARS - TASK_HEAD_CHARS - 9
TASK_CLIP_MARK = "\n[...]\n"
CONTEXT_TASK_CHARS = 320
SHORT_FOLLOWUP_CHARS = 140
SPARSE_CONTEXT_CHARS = 80
MAX_PRIOR_TASKS = 3
CACHE_DEFAULT_TTL_S = 30 * 60
CACHE_MAX_TTL_S = 24 * 60 * 60
CACHE_TTL_RX = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd])\s*$", re.I)
CACHE_SIGNATURE_MAX_ITEMS = 2048
_cache_fingerprint_key = os.urandom(32)
_cache_affinity_lock = threading.Lock()
_cache_affinity = {}
_route_lease_lock = threading.Lock()
_route_leases = {}
_route_failures = {}

# Codex wraps every turn in machine-generated blocks (goal context, plugin
# catalog, environment, skills, mode notices). They are the longest part of a
# turn and they describe the harness, not the work, so they are removed before
# the clip instead of eating the budget. A block that is never closed simply
# does not match and is left to the clip.
ENVELOPE_TAGS = (
    "codex_internal_context", "recommended_plugins", "environment_context",
    "skills_instructions", "plugins_instructions", "apps_instructions",
    "app-context", "collaboration_mode", "model_switch", "multi_agent_mode",
    "permissions instructions", "memory_instructions",
)
ENVELOPE_RX = re.compile(
    r"<(%s)(?:\s[^<>]*)?>.*?</\1\s*>" % "|".join(re.escape(t) for t in ENVELOPE_TAGS),
    re.S)
# `<codex_internal_context source="goal">` is the one envelope whose body is a
# work objective ("Continue working toward the active thread goal. / The
# objective below is ..."), so it is what an envelope-only turn falls back to.
GOAL_BODY_RX = re.compile(
    r'<codex_internal_context(?=[^<>]*\bsource=["\']goal["\'])'
    r'(?:\s[^<>]*)?>(.*?)</codex_internal_context\s*>',
    re.S,
)
# A single envelope has been seen at 950k chars. Past this size only the two ends
# are scanned, which is where the user's text sits anyway.
ENVELOPE_SCAN_CHARS = 200_000

def load_key():
    """Read the configured Jev key without copying it into the router config."""
    override = os.environ.get("JEV_ENV_FILE", "").strip()
    paths = (override,)
    seen = set()
    for path in paths:
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8") as fh:
                lines = [line.strip() for line in fh]
                for name in ("JEV_API_KEY", "TYPESAFE_API_KEY"):
                    for line in lines:
                        if line.startswith(f"{name}="):
                            value = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if value:
                                return value
        except OSError:
            continue
    key_file = os.environ.get("JEV_API_KEY_FILE", "").strip()
    if key_file:
        try:
            with open(key_file, encoding="utf-8") as fh:
                value = fh.read().strip().strip("'\"")
            if value:
                return value
        except OSError:
            pass
    for path in (ENV_PATH, os.path.join(HOME, ".jev.env")):
        try:
            with open(path, encoding="utf-8") as fh:
                lines = [line.strip() for line in fh]
                for name in ("JEV_API_KEY", "TYPESAFE_API_KEY"):
                    for line in lines:
                        if line.startswith(f"{name}="):
                            value = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if value:
                                return value
        except OSError:
            continue
    return (os.environ.get("JEV_API_KEY") or os.environ.get("TYPESAFE_API_KEY", "")).strip()


def warn_if_key_missing():
    """Make intentional fail-open routing visible without exposing key material."""
    config = decision_config()
    if load_decision_key(config):
        return False
    provider = "Clef" if config["provider"] == "clef" else "Jev"
    baseline = {SOL: "sol", ASTRA: "astra"}[config["baseline"]]
    print(
        f"[jev-router] warning: no {provider} API key is configured; "
        f"{provider} decisions will fail open to {baseline}",
        file=sys.stderr,
        flush=True,
    )
    return True


def caller_secret():
    with open(CALLER_SECRET_PATH, encoding="utf-8") as fh:
        return fh.read().strip()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _positive_seconds(value):
    """A positive number of seconds, or None for anything unusable."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def quota_reset_at(headers, body):
    """When the exhausted usage window reopens, or None if it is not announced.

    The local edge answers an exhausted quota with the reset instant in its
    headers (`x-codex-primary-reset-at`, and its `-after-seconds` twin); the JSON
    body repeats it as `resets_at` / `resets_in_seconds`. The relative header is
    preferred because it needs no clock agreement. When nothing usable comes
    back, the flip falls back to the bounded cooldown.
    """
    now = time.time()
    after = _positive_seconds(headers.get("x-codex-primary-reset-after-seconds"))
    if after:
        return now + after
    at = _positive_seconds(headers.get("x-codex-primary-reset-at"))
    if at and at > now:
        return at
    if not body:
        return None
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    fields = error if isinstance(error, dict) else payload
    after = _positive_seconds(fields.get("resets_in_seconds"))
    if after:
        return now + after
    at = _positive_seconds(fields.get("resets_at"))
    return at if at and at > now else None


def native_dry():
    """Reason native usage is considered exhausted, or None while it is fine.

    The manual flag wins; auto state gets one native re-probe per minute so an
    early quota reset cannot pin the router to fallback until the old expiry.
    """
    if os.path.exists(DRY_MANUAL_PATH):
        return "manual"
    state = _read_json(DRY_STATE_PATH)
    if isinstance(state, dict) and float(state.get("until") or 0) > time.time():
        reason = str(state.get("reason") or "quota")
        if reason == "quota":
            global _dry_probe_after
            with _dry_probe_lock:
                now = time.monotonic()
                if now >= _dry_probe_after:
                    _dry_probe_after = now + DRY_REPROBE_S
                    return None
        return reason
    return None


def mark_native_dry(reason, resets_at=None):
    """Flip to external fallback, for as long as the exhausted window stays shut.

    `resets_at` is the instant the edge said the window reopens. Ending the
    state just after it is what sends the next call back to the native native model ladder
    as soon as the quota returns; without that announcement the flip keeps the
    bounded cooldown instead.
    """
    now = time.time()
    global _dry_probe_after
    with _dry_probe_lock:
        _dry_probe_after = time.monotonic() + DRY_REPROBE_S
    until = now + DRY_COOLDOWN_S
    if resets_at and resets_at > now:
        until = min(resets_at + DRY_RESET_SKEW_S, now + DRY_MAX_HORIZON_S)
    try:
        tmp = DRY_STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({
                "reason": reason,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "until": until,
                "until_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(until)),
            }, fh)
        os.replace(tmp, DRY_STATE_PATH)
    except OSError:
        pass


def clear_native_dry():
    try:
        os.remove(DRY_STATE_PATH)
    except OSError:
        pass


def tandem_effort(effort, native_model=None):
    """Map a decided depth onto the rungs the Go tandem accepts."""
    if effort in TANDEM_EFFORT:
        return TANDEM_EFFORT[effort]
    # An absent or unknown depth keeps the tier's own habit: the frontier goes as
    # deep as it can, everything else starts at the middle rung.
    return "max" if native_model == ASTRA else "high"


def other_tandem(target):
    """The sibling Go model, for one bounded fallback attempt."""
    return next((model for model in GO_TANDEM if model != target), None)


def dry_target(native_model, effort):
    """Codex-dry tandem: frontier-tier steps -> GLM, everything else -> deepseek."""
    target = GO_FRONTIER if native_model == ASTRA else GO_STANDARD
    return target, tandem_effort(effort, native_model)


def _node_binary():
    configured = os.environ.get("JEV_NODE")
    candidates = (
        configured,
        shutil.which("node"),
        os.path.join(HOME, ".local", "bin", "node"),
        "/opt/homebrew/bin/node",
        "/usr/local/bin/node",
        "/usr/bin/node",
    )
    return next((candidate for candidate in candidates
                 if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK)), None)


def _fallback_constraints(payload):
    """Small local capability hints; none of this state is sent to Jev."""
    try:
        encoded = json.dumps(payload, separators=(",", ":"))
    except (TypeError, ValueError):
        encoded = ""

    body = payload if isinstance(payload, dict) else {}
    tools = body.get("tools")
    tools = tools if isinstance(tools, list) else []
    inp = body.get("input")

    def has_typed_part(value, part_types):
        if isinstance(value, list):
            return any(has_typed_part(item, part_types) for item in value)
        if not isinstance(value, dict):
            return False
        if value.get("type") in part_types:
            return True
        return any(
            has_typed_part(value.get(key), part_types)
            for key in ("content", "output")
            if isinstance(value.get(key), (dict, list))
        )

    hosted_search_types = {"web_search", "web_search_preview"}
    hosted_search = any(
        isinstance(tool, dict) and tool.get("type") in hosted_search_types
        for tool in tools
    )
    if isinstance(body.get("tool_choice"), dict):
        hosted_search = (
            body["tool_choice"].get("type") in hosted_search_types or hosted_search
        )
    include = body.get("include")
    hosted_search = hosted_search or "web_search_options" in body or any(
        isinstance(item, str) and item.startswith("web_search_call.")
        for item in (include if isinstance(include, list) else [])
    )

    has_search_history = isinstance(inp, list) and any(
        isinstance(item, dict) and item.get("type") == "web_search_call"
        for item in inp
    )

    multi_agent_names = {
        "spawn_agent",
        "create_subagent",
        "collaboration.spawn_agent",
        "collaboration__spawn_agent",
        "multi_agent_v1__spawn_agent",
        "multi_agent_v2__spawn_agent",
    }
    has_multi_agent = any(
        isinstance(tool, dict)
        and (
            tool.get("name") in multi_agent_names
            or (
                tool.get("namespace") == "collaboration"
                and tool.get("name") == "spawn_agent"
            )
        )
        for tool in tools
    )
    return {
        # Same conservative direction as the parent router: reject a fallback
        # that obviously cannot hold the canonical replay.
        "estimated_tokens": max(1, (len(encoded.encode("utf-8")) + 2) // 3),
        "image": has_typed_part(inp, {"input_image", "image_url"}),
        "multi_agent_v2": has_multi_agent,
        "search_mode": "hosted" if hosted_search else None,
        "search_history": has_search_history,
    }


def fallback_candidates(native_model, payload):
    """Ordered exact routes after native exhaustion, never including jev/auto."""
    if FALLBACK_OVERRIDE:
        primary = GO_FRONTIER if native_model == ASTRA else GO_STANDARD
        return [
            model for model in (primary, *(item for item in GO_TANDEM if item != primary))
            if model != "jev/auto" and model not in NATIVE_MODELS
        ]

    constraints = _fallback_constraints(payload)
    estimated_bucket = (
        (constraints["estimated_tokens"] + 8191) // 8192
    ) * 8192
    cache_key = (
        estimated_bucket,
        constraints["image"],
        constraints["multi_agent_v2"],
        constraints["search_mode"],
        constraints["search_history"],
    )
    now = time.monotonic()
    with _fallback_cache_lock:
        cached = _fallback_cache.get(cache_key)
        if cached and now - cached[0] < FALLBACK_CACHE_TTL:
            return list(cached[1])

    node = _node_binary()
    if not node:
        return []
    command = [
        node, ROUTER_CONTROL, "failover", "candidates",
        "--estimated-tokens", str(estimated_bucket),
        "--limit", "2",
    ]
    if constraints["image"]:
        command.append("--image")
    if constraints["multi_agent_v2"]:
        command.append("--multi-agent-v2")
    if constraints["search_mode"]:
        command.extend(("--search-mode", constraints["search_mode"]))
    if constraints["search_history"]:
        command.append("--search-history")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=FALLBACK_DISCOVERY_TIMEOUT,
            check=False,
        )
        parsed = json.loads(result.stdout) if result.returncode == 0 else {}
        candidates = []
        seen_slugs = set()
        seen_providers = set()
        for entry in parsed.get("candidates") or []:
            if not isinstance(entry, dict):
                continue
            slug = entry.get("slug")
            provider = entry.get("provider")
            if not isinstance(slug, str) or slug == "jev/auto" or slug in seen_slugs:
                continue
            # Current embedded routers already collapse canonical quota
            # families. Keep this executor-side guard for stale/mixed installs:
            # repeated rows from one provider must not consume both attempts.
            provider = provider.strip() if isinstance(provider, str) else ""
            if provider and provider in seen_providers:
                continue
            seen_slugs.add(slug)
            if provider:
                seen_providers.add(provider)
            candidates.append(slug)
            if len(candidates) >= 2:
                break
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        candidates = []
    with _fallback_cache_lock:
        _fallback_cache[cache_key] = (now, tuple(candidates))
    return candidates


def call_jev(key, state, questions=None, timeout=4.0):
    body = json.dumps({"model": MODEL, "state": state,
                       "questions": QUESTIONS if questions is None else questions}).encode()
    req = urllib.request.Request(
        API,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class _NoDecisionRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_jev_routed(key, state, questions=None, timeout=None, config=None):
    """One System One call to the selected provider; no cross-provider retries.

    The historical key argument remains for Jev callers. Clef always reads its
    own key file so replay tools cannot accidentally send a hosted credential.
    """
    config = decision_config(default_timeout=4.0 if timeout is None else timeout) if config is None else config
    if config["provider"] == "jev":
        return call_jev(key, state, questions, timeout=config["timeout"])
    clef_key = load_clef_key()
    if not clef_key:
        raise ValueError("Clef API key is not configured in a protected file")
    payload = {"model": config["model"], "state": state,
               "questions": clef_questions(bounds=config["effort_bounds"]) if questions is None else questions}
    req = urllib.request.Request(
        config["endpoint"],
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {clef_key}", "Content-Type": "application/json"},
        method="POST",
    )
    # Local auth must not travel through an environment proxy or a redirect.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoDecisionRedirect())
    def infer(remaining):
        started = time.monotonic()
        try:
            response = opener.open(req, timeout=remaining)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
        with response as resp:
            result = json.loads(resp.read().decode("utf-8"))
        elapsed = 1000 * (time.monotonic() - started)
        # Reject inconsistent probability distributions before publishing an
        # observation or storing a reusable local classifier response.
        answers = result.get("answers") if isinstance(result, dict) else None
        if isinstance(answers, dict):
            for name, question in payload["questions"].items():
                if question.get("type") == "choice" and isinstance(question.get("criteria"), dict):
                    answer = answers.get(name)
                    if isinstance(answer, dict) and "probabilities" in answer:
                        _validated_choice(answers, name, question["criteria"])
        try:
            import clef_text_shadow
            clef_text_shadow.observe(STATE, payload, result, elapsed,
                                     bounds=config.get("effort_bounds"))
        except Exception:
            pass  # Optional observer failures must never trigger a routing fallback.
        return result

    # Profile revisions separate exact decisions but carry no meaning for
    # Clef. An unknown model version must still disable result caching.
    version = model_version(config["model"])
    if version is not None and "adaptive_revision" in config:
        version = (version, config["adaptive_revision"])
    return CLEF_CACHE.call(config["endpoint"], clef_key, payload, infer,
                           config["timeout"], version)


def fresh_decision(key, state, config, *, policy=None, local_eligible=True):
    """Select, validate and normalize one response. No executor or lease mutations."""
    if policy is None:
        result = call_jev_routed(key, state)
        return result, provider_decision(result.get("answers"), "jev")

    mode, cap, bounds = policy["mode"], policy["sol_effort_cap"], config["effort_bounds"]
    executor = policy.get("local_executor")
    state = {**state, "effort_policy": policy}
    if mode == "auto" and config["clef_profile"] == clef_compact.PROFILE:
        result = call_jev_routed(key, clef_compact.compact_state(state),
                                 clef_compact.questions(bounds, cap), config=config)
        return result, clef_compact.decision(result.get("answers"), bounds, cap)
    questions = clef_questions(mode, cap, bounds, executor, local_eligible)
    result = call_jev_routed(key, state, questions, config=config)
    return result, provider_decision(result.get("answers"), "clef", mode, cap,
                                     bounds, executor, local_eligible)


def validate_ask(body):
    """Check a POST /ask body. Returns (state, questions, error) — error is None when valid.

    Bounds are the whole point: the endpoint spends TypeSafe credits on loopback,
    so it accepts only a JSON-serialisable state under the size cap and a small
    set of well-formed typed questions.
    """
    if not isinstance(body, dict):
        return None, None, "json object expected"
    state = body.get("state")
    if not isinstance(state, (str, dict, list)):
        return None, None, "state must be a string, object or array"
    try:
        size = len(json.dumps(state, ensure_ascii=False))
    except (TypeError, ValueError):
        return None, None, "state is not JSON-serialisable"
    if size > ASK_MAX_STATE_CHARS:
        return None, None, f"state too large ({size} > {ASK_MAX_STATE_CHARS} chars)"
    questions = body.get("questions")
    if not isinstance(questions, dict) or not questions:
        return None, None, "questions must be a non-empty object"
    if len(questions) > ASK_MAX_QUESTIONS:
        return None, None, f"too many questions ({len(questions)} > {ASK_MAX_QUESTIONS})"
    for name, question in questions.items():
        if not isinstance(name, str) or not name:
            return None, None, "question names must be non-empty strings"
        if not isinstance(question, dict):
            return None, None, f"question {name} must be an object"
        qtype = question.get("type")
        if qtype not in ASK_TYPES:
            return None, None, f"question {name} has unsupported type {qtype!r}"
        if not isinstance(question.get("instructions"), (str, dict, list)):
            return None, None, f"question {name} needs instructions"
        criteria = question.get("criteria")
        if qtype == "choice" and (not isinstance(criteria, dict) or not criteria):
            return None, None, f"question {name} needs a non-empty criteria map"
        if qtype == "score" and not isinstance(criteria, list):
            return None, None, f"question {name} needs a criteria list"
    return state, questions, None


def _content_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") in ("input_text", "output_text", "text"):
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def strip_envelopes(text):
    """Codex's own wrapper blocks, out of the text the judge reads.

    Whole blocks go: their bodies describe the harness, not the work, and they
    are by far the longest part of a turn. When a turn holds nothing else, the
    goal block's body is salvaged -- it carries the thread objective, and an
    empty task would push the call onto the caller's fail-open path. A catalog-
    or environment-only turn holds no request at all, so it keeps nothing.
    """
    if text.startswith("# AGENTS.md instructions for ") and "</INSTRUCTIONS>" in text:
        text = text.split("</INSTRUCTIONS>", 1)[1]
    if len(text) <= ENVELOPE_SCAN_CHARS:
        scanned = text
    else:
        scanned = text[:ENVELOPE_SCAN_CHARS] + "\n" + text[-ENVELOPE_SCAN_CHARS:]
    stripped = ENVELOPE_RX.sub("\n", scanned).strip()
    if stripped:
        return stripped
    goal = GOAL_BODY_RX.search(scanned)
    return goal.group(1).strip() if goal else ""


def clip_task(text):
    """Bound the task to Jev's calibrated budget, keeping head and tail."""
    text = text.strip()
    if len(text) <= TASK_CHARS:
        return text
    return text[:TASK_HEAD_CHARS] + TASK_CLIP_MARK + text[-TASK_TAIL_CHARS:]


def task_for_jev(text):
    """The current ask, out of Codex's envelopes, in <= TASK_CHARS characters.

    Empty means the turn carried no request (a catalog- or environment-only
    turn), which the caller reads as "no judgement to make here".
    """
    return clip_task(strip_envelopes(text))


def goal_for_jev(text):
    """Bounded active objective from Codex's goal envelope, when it exists."""
    match = GOAL_BODY_RX.search(text[:ENVELOPE_SCAN_CHARS])
    return clip_task(match.group(1))[:CONTEXT_TASK_CHARS] if match else ""


def proposal_for_jev(text, *, extra=0):
    """Keep the proposed action as well as its conclusion, not just a link tail."""
    text = text.strip()
    if len(text) <= PROPOSAL_CHARS + extra:
        return text
    tail_chars = PROPOSAL_CHARS - PROPOSAL_HEAD_CHARS - len(TASK_CLIP_MARK)
    return text[:PROPOSAL_HEAD_CHARS + extra] + TASK_CLIP_MARK + text[-tail_chars:]


def extract(payload, *, adaptive=False):
    """Current ask, assistant tail and only the task context needed to judge it."""
    inp = payload.get("input")
    last_user = last_assistant = task = ""
    prior_task = previous_proposal = ""
    remaining = extra = 0
    n_items = 0
    has_image = False
    tool_tail = False
    if isinstance(inp, str):
        last_user = inp
        task = task_for_jev(last_user)
        n_items = 1
    elif isinstance(inp, list):
        n_items = len(inp)
        tail = inp[-6:]
        for item in tail:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                tool_tail = True
            if isinstance(item, dict) and isinstance(item.get("content"), list):
                for part in item["content"]:
                    if isinstance(part, dict) and part.get("type") in ("input_image", "image_url"):
                        has_image = True
        for item in reversed(inp):
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role == "user":
                text = _content_text(item.get("content"))
                request = task_for_jev(text)
                if not request:
                    continue
                if not last_user:
                    last_user, task = text, request
                    remaining = 1
                    if adaptive and len(task) <= SHORT_FOLLOWUP_CHARS:
                        # Spend unused task space on the proposal being discussed.
                        extra = TASK_CHARS - len(task)
                        remaining = MAX_PRIOR_TASKS
                elif remaining:
                    # Keep recent selections, but recover the objective behind them.
                    suffix = "\n" + prior_task if prior_task else ""
                    prior_task = request[:CONTEXT_TASK_CHARS - len(suffix)] + suffix
                    remaining = remaining - 1 if len(prior_task) < SPARSE_CONTEXT_CHARS else 0
            elif role == "assistant":
                text = _content_text(item.get("content"))
                if not last_assistant:
                    last_assistant = text
                if last_user and not prior_task and not previous_proposal:
                    previous_proposal = proposal_for_jev(text, extra=extra)
            if last_user and not remaining and last_assistant:
                break
    signals = {
        "n_items": n_items,
        "has_image": has_image,
        "tool_history": tool_tail,
    }
    if task:
        context_task = goal_for_jev(last_user) or prior_task
        if context_task:
            signals["context_task"] = context_task[:CONTEXT_TASK_CHARS]
        if previous_proposal:
            signals["previous_proposal"] = previous_proposal
    return task, last_assistant.strip(), signals


def _output_text(output):
    """Bounded text for the decision dossier, never arbitrary object dumps."""
    return output_text(output, limit=4000)


def native_replay_headers(payload, incoming):
    """Carry validated session identity across the local classifier hop.

    Credentials are supplied separately by the parent. Codex uses its chat UUID
    as prompt_cache_key, which also recovers identity when a generic-provider
    transport omitted the original native session headers.
    """
    identity = ("session_id", "session-id", "thread-id", "x-client-request-id",
                "x-codex-installation-id", "x-codex-parent-thread-id", "x-codex-window-id")
    uuid_pattern = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    result = {}
    for name in identity:
        value = incoming.get(name)
        if isinstance(value, str) and re.fullmatch(uuid_pattern, value):
            result[name] = value
    originator = incoming.get("originator")
    if isinstance(originator, str) and re.fullmatch(r"[A-Za-z0-9_. /-]{1,160}", originator):
        result["originator"] = originator
    key = payload.get("prompt_cache_key")
    if isinstance(key, str) and re.fullmatch(uuid_pattern, key):
        if not any(name in result for name in ("session_id", "session-id")):
            result["session_id"] = key
        result.setdefault("thread-id", key)
    return result


def classify(payload):
    """What this model call is for, read off the input tail: user turn / tool step."""
    inp = payload.get("input")
    detail = {"step_type": "other", "digest": "", "errored": False, "n_items": 0}
    if isinstance(inp, str):
        detail["step_type"] = "user_turn"
        return detail
    if not isinstance(inp, list):
        return detail
    detail["n_items"] = len(inp)
    last = inp[-1] if inp else None
    if isinstance(last, dict):
        ltype = last.get("type")
        if ltype in ("function_call_output", "custom_tool_call_output"):
            text = _output_text(last.get("output"))
            detail["step_type"] = "tool_step"
            detail["digest"] = text.strip()[-DIGEST_CHARS:] if text else ""
            detail["errored"] = tool_result_failed(last.get("output"))
            call_id = last.get("call_id")
            if call_id:
                for item in reversed(inp[:-1]):
                    if (isinstance(item, dict) and item.get("call_id") == call_id
                            and item.get("type") in ("function_call", "custom_tool_call")):
                        detail["tool_call"] = {"name": str(item.get("name") or "")[:160]}
                        break
            # Preserve a bounded view of the entire contiguous tool-result batch.
            # Error counts cover all results, excerpts only the first 3 errors or
            # (when clean) the last 3 results. Arguments never enter the dossier.
            batch = []
            for item in reversed(inp):
                if not isinstance(item, dict) or item.get("type") not in (
                    "function_call_output", "custom_tool_call_output"
                ):
                    break
                batch.append(item)
            if len(batch) > 1:
                batch.reverse()
                calls = {item.get("call_id"): str(item.get("name") or "")[:80]
                         for item in inp if isinstance(item, dict)
                         and item.get("type") in ("function_call", "custom_tool_call")}
                rows, errors = [], []
                for item in batch:
                    text = _output_text(item.get("output")).strip()
                    error = tool_result_failed(item.get("output"))
                    excerpt = text[-120:]
                    row = {"tool": calls.get(item.get("call_id"), ""),
                           "error": bool(error), "result": excerpt}
                    rows.append(row)
                    if error:
                        errors.append(row)
                detail["tool_batch"] = {
                    "count": len(batch), "errors": len(errors),
                    "results": errors[:3] if errors else rows[-3:],
                }
                detail["errored"] = bool(errors)
        elif last.get("role") == "user":
            detail["step_type"] = "user_turn"
    return detail


def jev_state(task, prev_assistant, signals, step, cache_state=None):
    """Strictly bounded decision dossier; never reused as execution context."""
    state = {"task": task, "step": step["step_type"]}
    if cache_state:
        state["cache_state"] = cache_state
    if signals.get("context_task"):
        state["active_task"] = signals["context_task"]
    if signals.get("previous_proposal"):
        state["previous_proposal"] = signals["previous_proposal"]
    if signals.get("has_image"):
        state["image"] = True
    if step["step_type"] != "user_turn" and prev_assistant:
        state["intent_tail"] = prev_assistant[-INTENT_CHARS:]
    if step["step_type"] == "tool_step":
        if step.get("tool_batch"):
            state["tool_batch"] = step["tool_batch"]
        elif step["digest"]:
            state["tool_result_tail"] = step["digest"]
        if step.get("errored"):
            state["tool_error"] = True
        if step.get("tool_call", {}).get("name"):
            state["tool"] = step["tool_call"]["name"]
    return state


def decision_dossier(payload, cache_state=None, *, adaptive=False):
    """Shared projection for live traffic, replay and calibration."""
    task, previous, signals = extract(payload, adaptive=adaptive)
    return jev_state(task, previous, signals, classify(payload), cache_state)


def _adaptive_progress(items, start):
    """Return a private fingerprint and fresh commentary for a completed tool batch."""
    batch = progress_previews(items, start, DIGEST_CHARS)
    if not batch:
        return None
    end, previews = batch
    intent = next((_content_text(item.get("content")).strip()[-INTENT_CHARS:]
                   for item in reversed(items[start:end]) if isinstance(item, dict)
                   and item.get("role") == "assistant" and item.get("phase") == "commentary"), "")
    # Skip terse acknowledgements. Size gates the cost of a local check only,
    # never the direction of a change. Use only the results the judge sees.
    evidence = [intent, *previews]
    if sum(map(len, evidence)) < 48:
        return None
    digest = hmac.new(_cache_fingerprint_key, json.dumps(evidence).encode(), hashlib.sha256).digest()
    return digest, intent, previews, new_tool_in_batch(items, start, end)


def _adaptive_state_key(scope, items, override):
    """Keep a caller-pinned branch from replacing the parent's replay state.

    Forked agents and post-turn work can share the parent's prompt cache key.
    Identify an override by its first inline boundary, including the history
    leading to it. The native cache key itself is never changed.
    """
    if not scope or not override:
        return scope
    for index, item in enumerate(items):
        if (isinstance(item, dict) and item.get("type") == "configuration_update"
                and "effort" in item.get("reasoning", {})):
            prefix = json.dumps(items[:index + 1], sort_keys=True, separators=(",", ":"))
            branch = hmac.new(_cache_fingerprint_key, prefix.encode(), hashlib.sha256).digest()
            return scope, branch
    return None


def _adaptive_history(items):
    """Restore evidence of progress for the judge when the gateway omits phases.

    Tool activity before the next user message distinguishes an interim
    update from an answer. Keep explicit phases and the wire input intact.
    """
    if not isinstance(items, list):
        return items
    history = list(items)
    tool = False
    for index in range(len(items) - 1, -1, -1):
        item = items[index]
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if item.get("role") == "user" or kind in ("compaction", "compaction_summary"):
            tool = False
        elif item.get("role") == "assistant":
            if item.get("phase") == "final_answer":
                tool = False
            elif tool and item.get("phase") is None:
                history[index] = dict(item, phase="commentary")
        elif kind in TOOL_CALLS or kind in TOOL_OUTPUTS or kind in (
                "tool_search_call", "tool_search_output", "web_search_call", "computer_call",
                "computer_call_output", "image_generation_call"):
            tool = True
    return history


def _adaptive_work(items, signature):
    """Identify the user's requests independently of changing tool and developer context.

    Reuse private item digests, with a barrier for each completed answer.
    This evidence can protect an effort floor, never authorize inline replay.
    """
    if not signature:
        return (), []
    work, positions = [], []
    for index, (item, digest) in enumerate(zip(items, signature["items"])):
        if not isinstance(item, dict):
            continue
        if item.get("role") == "user":
            work.append(digest)
        # Compaction invalidates the replay contract, but the retained
        # user request is still open until an answer is delivered.
        elif item.get("role") == "assistant" and item.get("phase") != "commentary":
            work.append(None)
        else:
            continue
        positions.append(index)
    return tuple(work), positions


def _progress_context(state, items, pending, intent, previews, *, assessment_since=None):
    """Use current evidence and a bounded sample of the deferred batches."""
    # The transition question identifies a tool step. Trim older context
    # first, keeping the current task and new evidence at full budget.
    state.pop("step", None)
    state.pop("intent_tail", None)
    if assessment_since is None:
        for key in ("active_task", "previous_proposal"):
            text = state.get(key, "")
            if len(text) > 140:
                state[key] = text[:85] + " … " + text[-50:]
        if intent:
            state["intent_tail"] = intent
    else:
        # Only same-turn assistant text can deliver the requested judgment.
        # Include commentary preceding skipped polls, and keep the conclusion
        # at the start of a long update as well as its next action.
        for item in reversed(items[assessment_since:]):
            if (isinstance(item, dict) and item.get("role") == "assistant"
                    and item.get("phase") == "commentary"):
                text = _content_text(item.get("content")).strip()
                if text:
                    state["user_visible_statement"] = (text if len(text) <= 240 else
                                                       text[:148] + " … " + text[-88:])
                    break
    if "tool_batch" in state:
        for entry, text in zip(reversed(state["tool_batch"]["results"]), previews):
            entry["result"] = text
    else:
        state["tool_result_tail"] = previews[0]
    if pending:
        earlier = []
        # Sample the beginning and end of the gap. Re-read only from the
        # matching full-history request, never from a saved transcript.
        for end in dict.fromkeys((pending[0], pending[-1])):
            batch = progress_previews(items[:end], end - 1, 120)
            if batch:
                earlier.append(batch[1][0])
        if earlier:
            state["earlier_results"] = earlier


def _debug_shape(payload):
    """Bounded request shape for wire debugging (jev-router.debug flag)."""
    inp = payload.get("input")
    items = inp if isinstance(inp, list) else []
    tail = []
    for item in items[-8:]:
        if isinstance(item, dict):
            tail.append(item.get("type") or item.get("role"))
    names = []
    for tool in (payload.get("tools") or [])[:10]:
        if isinstance(tool, dict):
            names.append(tool.get("name") or (tool.get("function") or {}).get("name"))
    key = caller_secret().encode("utf-8")

    def fingerprint(value):
        if value is None:
            return None
        data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        return hmac.new(key, data, hashlib.sha256).hexdigest()[:16]

    return {
        "keys": sorted(payload.keys()),
        "model": payload.get("model"),
        "reasoning": payload.get("reasoning"),
        "include": payload.get("include"),
        "stream": payload.get("stream"),
        "store": payload.get("store"),
        "tool_choice": payload.get("tool_choice"),
        "parallel_tool_calls": payload.get("parallel_tool_calls"),
        "instructions_chars": len(payload.get("instructions") or ""),
        "n_input": len(items),
        "tail": tail,
        "tools": names,
        "cache_prefix": {
            name: fingerprint(payload.get(name))
            for name in ("instructions", "tools", "reasoning", "text",
                         "tool_choice", "parallel_tool_calls", "include")
        } | {
            "input_items": [fingerprint(item) for item in items[:512]],
            "input_items_truncated": len(items) > 512,
        },
    }


ROUTE_GLYPHS = {
    "gpt-6-luna": ("luna", "⚡"),        # lightweight tier, adaptive thinking
    **dict.fromkeys(CLEF_SOL_NAMES, ("sol", "🧠")),
    "gpt-6-sol": ("sol", "🧠"),          # general reasoning workhorse
    "gpt-5.6-luna": ("luna", "⚡"),      # cheap tier, adaptive thinking
    "gpt-5.6-sol": ("sol", "🧠"),        # reasoning workhorse
    ASTRA: ("astra", "🚀"),
    "gpt-6.2-astra": ("astra", "🚀"),
    PREVIOUS_ASTRA: ("astra", "🚀"),
    "gpt-5.6-terra": ("terra", "🌍"),
}
# Fixed categories only: even an error code may contain arbitrary private text.
TERMINAL_ERROR_CODES = frozenset({
    "server_error", "server_is_overloaded", "rate_limit_exceeded", "slow_down",
    "insufficient_quota", "invalid_request_error", "invalid_prompt",
    "context_length_exceeded", "model_not_found", "unsupported_model", "empty_completion",
})
TANDEM_GLYPHS = {
    "deepseek-v4.1-flash": ("deepseek", "🐳"),  # Go standard (native dry)
    "glm-5.3-flash": ("glm", "✨"),             # Go frontier (native dry)
}


def cache_scope(payload, task):
    """Non-reversible session id for cache telemetry; raw cache keys never log."""
    raw = payload.get("prompt_cache_key")
    if isinstance(raw, str) and raw.strip():
        source = "prompt:" + raw.strip()
    else:
        source = "task:" + (task or "")
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _cache_ttl_seconds(payload):
    """Caller cache TTL, bounded to the lifetime useful for in-memory affinity."""
    options = payload.get("prompt_cache_options")
    raw = options.get("ttl") if isinstance(options, dict) else None
    if not isinstance(raw, str):
        return CACHE_DEFAULT_TTL_S
    match = CACHE_TTL_RX.match(raw)
    if not match:
        return CACHE_DEFAULT_TTL_S
    scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2).lower()]
    return min(max(float(match.group(1)) * scale, 1), CACHE_MAX_TTL_S)


def _estimated_context_k(payload):
    """Approximate canonical input tokens in thousands without exposing prompt text."""
    try:
        size = len(json.dumps(
            payload.get("input"), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8"))
    except (TypeError, ValueError):
        return None
    return max(1, int(round(size / 4000.0)))


def _cache_signature(payload):
    """Private, bounded identity of a full, unmodified Responses prefix."""
    items = payload.get("input")
    if (not isinstance(items, list) or not items
            or len(items) > CACHE_SIGNATURE_MAX_ITEMS
            or payload.get("previous_response_id")
            or payload.get("truncation") == "auto"
            or payload.get("context_management")
            or any(isinstance(item, dict) and item.get("type") in (
                "configuration_update", "compaction_trigger"
            ) for item in items)):
        return None

    def digest(value):
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")
        return hmac.new(_cache_fingerprint_key, encoded, hashlib.sha256).digest()[:16]

    header = {name: payload.get(name) for name in (
        "instructions", "tools", "tool_choice", "parallel_tool_calls",
        "reasoning", "text", "include", "store", "prompt_cache_options",
    )}
    try:
        return {"header": digest(header), "items": tuple(digest(item) for item in items)}
    except (TypeError, ValueError):
        return None


def _cache_prefix_status(previous, current):
    if not previous or not current:
        return "unknown"
    if previous["header"] != current["header"]:
        return "header_changed"
    if current["items"][:len(previous["items"])] != previous["items"]:
        return "history_changed"
    return "matched"


def _cache_prefix_matches(previous, current):
    return _cache_prefix_status(previous, current) == "matched"


def _cached_updates(scope, model, signature, ttl):
    with _cache_affinity_lock:
        evidence = _cache_affinity.get(scope, {}).get("models", {}).get(model)
        if (not isinstance(evidence, dict)
                or not _cache_prefix_matches(evidence.get("signature"), signature)
                or time.time() - evidence.get("seen_at", 0) > ttl):
            return ()
        return tuple(evidence.get("updates") or ())


def cache_affinity(scope, payload, now=None, signature=None, permitted_models=None, transport_identity=None):
    """Bounded measured cache evidence for one prompt-cache scope.

    Only a real prompt_cache_key is safe for continuity. The task-derived scope
    remains useful for aggregate telemetry but may repeat across unrelated calls.
    """
    raw_key = payload.get("prompt_cache_key")
    if not isinstance(raw_key, str) or not raw_key.strip():
        return None
    now = time.time() if now is None else now
    ttl = _cache_ttl_seconds(payload)
    permitted_models = tuple(TIERS) if permitted_models is None else tuple(permitted_models)
    if signature is None:
        signature = _cache_signature(payload)
    with _cache_affinity_lock:
        entry = _cache_affinity.get(scope)
        if not isinstance(entry, dict):
            return None
        models = {}
        for model, evidence in entry.get("models", {}).items():
            if model not in permitted_models or not isinstance(evidence, dict):
                continue
            seen_at = evidence.get("seen_at")
            if not isinstance(seen_at, (int, float)) or now - seen_at > ttl:
                continue
            models[model] = evidence
        if not models:
            return None
        last_model = entry.get("last_model")
        if last_model not in models:
            last_model = max(models, key=lambda model: models[model]["seen_at"])
        result = {
            "last_model": route_label(last_model)[0],
            "context_k": (
                (models[last_model].get("input_tokens") or 0) // 1000
                or _estimated_context_k(payload)
            ),
            "models": {},
        }
        for model in permitted_models:
            evidence = models.get(model)
            if not evidence:
                continue
            prefix = _cache_prefix_status(evidence.get("signature"), signature)
            if model not in TIERS and evidence.get("transport_identity") != transport_identity:
                prefix = "header_changed"
            compatible = prefix == "matched"
            result["models"][route_label(model)[0]] = {
                "state": (evidence.get("state", "unknown") if compatible else
                          "unknown" if prefix == "unknown" else "stale_prefix"),
                "prefix": prefix,
                "read_pct": evidence.get("read_pct") if compatible else None,
                "read_k": (round(evidence.get("cached_input_tokens") / 1000, 1)
                           if compatible and evidence.get("cached_input_tokens") is not None
                           else None),
                "age_s": max(0, int(now - evidence["seen_at"])),
                "effort": evidence.get("effort"),
                **({"reuse_requires_effort": evidence.get("effort")} if model not in TIERS else {}),
            }
        return result


def remember_cache_model(scope, payload, model, status, usage=None, effort=None,
                         now=None, signature=None, updates=(), permitted_models=None, transport_identity=None):
    """Remember measured per-model cache evidence; HTTP success alone is not a hit."""
    raw_key = payload.get("prompt_cache_key")
    permitted_models = tuple(TIERS) if permitted_models is None else tuple(permitted_models)
    if (
        status != 200
        or model not in permitted_models
        or not isinstance(raw_key, str)
        or not raw_key.strip()
    ):
        return
    now = time.time() if now is None else now
    ttl = _cache_ttl_seconds(payload)
    if signature is None:
        signature = _cache_signature(payload)
    counts = usage_counts(usage)
    inp = counts.get("input_tokens") if counts else None
    cached = counts.get("cached_input_tokens") if counts else None
    if isinstance(inp, int) and isinstance(cached, int) and 0 <= cached <= inp:
        state = "hot" if cached > 0 else "warming"
        read_pct = round(100.0 * cached / inp, 1) if inp else 0.0
    else:
        state, read_pct = "unknown", None
    with _cache_affinity_lock:
        entry = _cache_affinity.setdefault(scope, {"models": {}})
        entry["models"] = {
            known_model: evidence
            for known_model, evidence in entry.get("models", {}).items()
            if isinstance(evidence, dict)
            and isinstance(evidence.get("seen_at"), (int, float))
            and now - evidence["seen_at"] <= ttl
        }
        entry["models"][model] = {
            "seen_at": now,
            "state": state,
            "input_tokens": inp,
            "cached_input_tokens": cached,
            "cache_write_input_tokens": (
                counts.get("cache_write_input_tokens") if counts else None
            ),
            "read_pct": read_pct,
            "effort": effort if effort in EFFORTS else None,
            "signature": signature,
            "updates": tuple(updates),
            "transport_identity": transport_identity if model not in TIERS else None,
        }
        entry["last_model"] = model
        if len(entry["models"]) > 16:
            oldest_model = min(entry["models"], key=lambda key: entry["models"][key]["seen_at"])
            entry["models"].pop(oldest_model, None)
        if len(_cache_affinity) > 256:
            oldest = min(_cache_affinity, key=lambda key: max(
                (value.get("seen_at", 0) for value in
                 _cache_affinity[key].get("models", {}).values()), default=0))
            _cache_affinity.pop(oldest, None)


def _turn_fingerprint(payload):
    """Stable private identity of the latest user turn, never persisted or logged."""
    inp = payload.get("input")
    text = inp if isinstance(inp, str) else ""
    user_count = 1 if isinstance(inp, str) else 0
    if isinstance(inp, list):
        user_count = sum(
            1 for item in inp
            if isinstance(item, dict) and item.get("role") == "user"
        )
        for index in range(len(inp) - 1, -1, -1):
            item = inp[index]
            if isinstance(item, dict) and item.get("role") == "user":
                text = _content_text(item.get("content"))
                break
    if not text:
        return None
    return hashlib.sha256(f"{user_count}:{text}".encode("utf-8")).hexdigest()[:20]


def _lease_contract_fingerprint(payload):
    """Private identity of request semantics that must invalidate a lease."""
    inp = payload.get("input")
    checkpoints = []
    if isinstance(inp, list):
        checkpoints = [
            item for item in inp
            if isinstance(item, dict)
            and (item.get("type") in ("compaction", "compaction_summary")
                 or item.get("role") in ("system", "developer"))
        ]
    contract = {
        "instructions": payload.get("instructions"),
        "tools": payload.get("tools"),
        "tool_choice": payload.get("tool_choice"),
        "truncation": payload.get("truncation"),
        "context_management": payload.get("context_management"),
        "checkpoints": checkpoints,
    }
    if "_router_profile" in payload:
        contract["profile"] = payload["_router_profile"]
    if "_router_lease_mode" in payload:
        contract["auto_mode"] = payload["_router_lease_mode"]
    if "_router_sol_effort_cap" in payload:
        contract["sol_effort_cap"] = payload["_router_sol_effort_cap"]
    if "_router_effort_bounds" in payload:
        contract["effort_bounds"] = payload["_router_effort_bounds"]
    if "_router_local_executor" in payload:
        contract["local_executor"] = payload["_router_local_executor"]
        contract["local_transport"] = payload.get("_router_local_transport")
        contract["local_eligible"] = payload.get("_router_local_eligible", True)
    try:
        encoded = json.dumps(
            contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]


def _latest_tool_batch_names(payload):
    """Resolve every tool name in the latest contiguous result batch."""
    inp = payload.get("input")
    if not isinstance(inp, list):
        return ()
    results = []
    for item in reversed(inp):
        if not isinstance(item, dict) or item.get("type") not in (
            "function_call_output", "custom_tool_call_output"
        ):
            break
        results.append(item)
    if not results:
        return ()
    call_ids = {item.get("call_id") for item in results if item.get("call_id")}
    calls = {
        item.get("call_id"): str(item.get("name") or "")
        for item in inp
        if isinstance(item, dict)
        and item.get("type") in ("function_call", "custom_tool_call")
        and item.get("call_id") in call_ids
    }
    return tuple(calls.get(item.get("call_id"), "") for item in reversed(results))


def route_lease(scope, payload, step, now=None, *, signature=None):
    """Reuse a prior semantic route only for an unchanged, clean continuation."""
    now = time.time() if now is None else now
    fingerprint = _turn_fingerprint(payload)
    contract = _lease_contract_fingerprint(payload)
    with _route_lease_lock:
        entry = _route_leases.get(scope)
        if not isinstance(entry, dict):
            return None
        if (
            step.get("step_type") != "tool_step"
            or step.get("errored")
            or not fingerprint
            or entry.get("turn") != fingerprint
            or not contract
            or entry.get("contract") != contract
            or now - entry.get("seen_at", 0) > _cache_ttl_seconds(payload)
        ):
            _route_leases.pop(scope, None)
            return None
        if payload.get("_router_profile") == clef_compact.PROFILE:
            # A shared cache key and identical last user text do not prove continuity.
            previous = entry.get("signature")
            if (not _cache_prefix_matches(previous, signature)
                    or len(previous["items"]) >= len(signature["items"])):
                _route_leases.pop(scope, None)
                return None
        horizon = entry.get("lease")
        if horizon == "one_call":
            _route_leases.pop(scope, None)
            return None
        if horizon == "tool_chain":
            tools = _latest_tool_batch_names(payload)
            previous_tool = entry.get("tool")
            if not tools or any(not tool for tool in tools):
                _route_leases.pop(scope, None)
                return None
            if previous_tool and any(tool != previous_tool for tool in tools):
                _route_leases.pop(scope, None)
                return None
            if len(set(tools)) != 1:
                _route_leases.pop(scope, None)
                return None
            entry["tool"] = tools[-1]
        entry["seen_at"] = now
        return dict(entry["decision"])


def remember_route_lease(scope, payload, step, decision, status, now=None, *, signature=None):
    """Persist only successful, explicitly scoped Jev decisions in memory."""
    raw_key = payload.get("prompt_cache_key")
    if (
        status != 200
        or not isinstance(raw_key, str)
        or not raw_key.strip()
        or not isinstance(decision, dict)
        or decision.get("lease") == "one_call"
    ):
        with _route_lease_lock:
            _route_leases.pop(scope, None)
        return
    fingerprint = _turn_fingerprint(payload)
    contract = _lease_contract_fingerprint(payload)
    if not fingerprint or not contract:
        return
    now = time.time() if now is None else now
    preserved = {
        key: decision.get(key)
        for key in (
            "model", "base_model", "astra_policy", "effort", "lease", "speed",
            "gate", "confidence", "probabilities", "chosen_probability",
            "policy_version",
        )
    }
    with _route_lease_lock:
        _route_leases[scope] = {
            "turn": fingerprint,
            "contract": contract,
            "signature": signature,
            "lease": decision["lease"],
            "tool": (
                step.get("tool_call", {}).get("name")
                if step.get("step_type") == "tool_step"
                else None
            ),
            "seen_at": now,
            "decision": preserved,
        }
        # Match the session bound on cache affinity, including prefix digests.
        if len(_route_leases) > 256:
            oldest = min(_route_leases, key=lambda key: _route_leases[key]["seen_at"])
            _route_leases.pop(oldest, None)


def route_failure_evidence(scope, payload, attempts=None, now=None):
    """Short-lived, bounded failure metadata for Jev; never retain request text."""
    if not isinstance(payload.get("prompt_cache_key"), str) or not payload["prompt_cache_key"].strip():
        return None
    turn = _turn_fingerprint(payload)
    if not turn:
        return None
    failure_key = (scope, turn)
    now = time.time() if now is None else now
    with _route_lease_lock:
        for key, entry in list(_route_failures.items()):
            if now - entry["at"] > CACHE_DEFAULT_TTL_S:
                _route_failures.pop(key, None)
        previous = _route_failures.get(failure_key)
        if attempts is not None:
            failed = [a for a in attempts if a.get("completion") in (
                "empty_completion", "interrupted_precontent", "transport_unavailable",
                "transport_failed", "response.failed",
            )]
            if failed:
                last = failed[-1]
                previous = {"at": now, "evidence": {
                    "model": last.get("model"), "effort": last.get("effort"),
                    "reason": last["completion"],
                    "count": min(100, (previous["evidence"]["count"] if previous else 0) + len(failed)),
                }}
                _route_failures[failure_key] = previous
                if len(_route_failures) > 256:
                    _route_failures.pop(min(_route_failures, key=lambda key: _route_failures[key]["at"]))
            elif any(a.get("completion") == "response.completed" for a in attempts):
                _route_failures.pop(failure_key, None)
                previous = None
        return dict(previous["evidence"]) if previous else None


def route_label(model):
    """(short name, glyph) of a routed call — the vocabulary of both tags."""
    short, glyph = ROUTE_GLYPHS.get(model, (None, None))
    if not short:
        leaf = (model or "?").split("/")[-1]
        short, glyph = TANDEM_GLYPHS.get(leaf, (leaf, "⚡"))
    return short, glyph


def route_marker(model, effort):
    """Visible tag for a routed call, e.g. ' · 🧠 gpt-6-sol:low · '.

    The client concatenates reasoning summary parts with no separator, so the
    tag has to carry its own trailing one (" · ") or it glues to the next part.
    """
    _short, glyph = route_label(model)
    return f" · {glyph} {model or '?'}" + (f":{effort}" if effort else "") + " · "


def answer_signature(shown):
    """Leading actual model/reasoning-effort label for assistant text messages."""
    if os.path.exists(HIDE_SIGNATURE_PATH):
        return None
    model = shown.get("model") or "?"
    _short, glyph = route_label(model)
    effort = shown.get("effort") or "unspecified"
    return f"**{glyph} {model} · reasoning: {effort}**\n\n"


def presentation_signature(payload, shown):
    """Never prefix data constrained by a JSON response format."""
    text = payload.get("text")
    fmt = text.get("format") if isinstance(text, dict) else None
    legacy = payload.get("response_format")
    if any(isinstance(value, dict) and value.get("type") not in (None, "text")
           for value in (fmt, legacy)):
        return None
    return answer_signature(shown)


# Only our exact presentation forms, at the boundaries of assistant text.
# Retain the trailing form solely for old transcripts.
HEADER_RX = re.compile(
    r"\A\*\*(?:⚡|🧠|🚀|🌍|🐳|✨) [A-Za-z0-9._/-]+ · (?:thinking|reasoning): "
    r"(?:[A-Za-z0-9._-]{1,128}|non spécifié)\*\*\r?\n\r?\n")
SIGNATURE_RX = re.compile(
    r"\s*\n*—\s+(?:⚡|🧠|🚀|🌍|🐳|✨)\s+[A-Za-z0-9._/-]+"
    r"(?:\s+·\s+(?:low|medium|high|xhigh|max))?\s*$")


def strip_signatures(payload):
    """Remove route annotations before classification and forwarding, even if disabled."""
    items = payload.get("input")
    if not isinstance(items, list):
        return 0
    removed = 0
    for item in items:
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = item.get("content")
        if isinstance(content, str):
            cleaned = SIGNATURE_RX.sub("", HEADER_RX.sub("", content))
            if cleaned != content:
                item["content"] = cleaned
                removed += 1
            continue
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if not isinstance(text, str) or not text:
                continue
            cleaned = SIGNATURE_RX.sub("", HEADER_RX.sub("", text))
            if cleaned != text:
                block["text"] = cleaned
                removed += 1
    return removed


def usage_counts(usage):
    """Allowlist token counters; absent usage stays unknown, never zero."""
    if not isinstance(usage, dict):
        return None
    out = {}
    for name in ("input_tokens", "output_tokens", "total_tokens",
                 "cached_input_tokens", "cache_write_input_tokens"):
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[name] = value
    for group, name in (("input_tokens_details", "cached_tokens"),
                        ("input_tokens_details", "cache_write_tokens"),
                        ("output_tokens_details", "reasoning_tokens")):
        details = usage.get(group)
        value = details.get(name) if isinstance(details, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            if name == "cached_tokens":
                out["cached_input_tokens"] = value
            elif name == "cache_write_tokens":
                out["cache_write_input_tokens"] = value
            else:
                out[name] = value
    return out or None


def _configuration_update_eligible(payload):
    """Whether a full GPT-6 history can carry our replayed config updates."""
    items = payload.get("input")
    if not isinstance(items, list) or not items:
        return False
    if (payload.get("previous_response_id")
            or payload.get("truncation") == "auto"
            or payload.get("context_management")):
        return False
    if any(
        isinstance(item, dict)
        and item.get("type") in ("configuration_update", "compaction_trigger")
        for item in items
    ):
        return False
    return True


def apply_route_payload(payload, model, effort, original_reasoning,
                        canonical_items=None, prior_updates=(), *, update_levels=None,
                        tool_updates=False):
    """Apply one attempt's route while preserving the stable request prefix.

    Rebuild prior updates in their original positions when the full history is
    unchanged. Adaptive can also append an update after a completed tool
    batch. Positions count unmodified caller items, including the end slot.
    """
    if canonical_items is not None:
        payload["input"] = list(canonical_items)
    if original_reasoning is None:
        payload.pop("reasoning", None)
    else:
        payload["reasoning"] = dict(original_reasoning)

    payload["model"] = model
    transport = "request"
    applied_updates = []
    base_effort = (
        original_reasoning.get("effort")
        if isinstance(original_reasoning, dict)
        else None
    )
    if update_levels is None:
        payload["service_tier"] = "default"
        update_levels = EFFORTS if model in TIERS else ()
    can_update = (effort in update_levels and base_effort in update_levels
                  and _configuration_update_eligible(payload))
    items = payload.get("input")
    position = None
    if can_update:
        for index, prior_effort in prior_updates:
            if (type(index) is not int or not 0 <= index <= len(items)
                    or prior_effort not in update_levels
                    or (applied_updates and index <= applied_updates[-1][0])):
                can_update = False
                break
            before_user = (index < len(items) and isinstance(items[index], dict)
                           and items[index].get("role") == "user")
            appended = (tool_updates and index > 0 and isinstance(items[index - 1], dict)
                        and (items[index - 1].get("type") in TOOL_OUTPUTS
                             or items[index - 1].get("role") == "user"))
            if not (before_user or appended):
                can_update = False
                break
            applied_updates.append((index, prior_effort))
        if isinstance(items[-1], dict):
            if items[-1].get("role") == "user":
                position = len(items) - 1
                # A user can steer immediately after a tool result without
                # replaying an intervening assistant message. Keep the old
                # update in place and separate the two with the new message.
                if tool_updates and applied_updates and applied_updates[-1][0] == position:
                    position += 1
            elif tool_updates and items[-1].get("type") in TOOL_OUTPUTS:
                position = len(items)
    active_effort = applied_updates[-1][1] if applied_updates else base_effort
    if can_update and (effort == active_effort or position is not None):
        if effort != active_effort:
            # Replacing an update at the same boundary is a new prefix, not an
            # adjacent second update rejected by the API.
            if applied_updates and applied_updates[-1][0] == position:
                applied_updates.pop()
            applied_updates.append((position, effort))
            transport = "configuration_update"
        elif applied_updates:
            transport = "configuration_update_replay"
        for offset, (index, update_effort) in enumerate(applied_updates):
            payload["input"].insert(index + offset, {
                "type": "configuration_update", "reasoning": {"effort": update_effort},
            })
    else:
        applied_updates = []
    if transport == "request" and effort:
        reasoning = dict(original_reasoning) if isinstance(original_reasoning, dict) else {}
        reasoning["effort"] = effort
        payload["reasoning"] = reasoning
    payload["stream"] = True
    return tuple(applied_updates), transport


def empty_text_part(part):
    return (
        isinstance(part, dict)
        and part.get("type") in ("output_text", "refusal")
        and part.get("text", "") == ""
        and part.get("refusal", "") == ""
    )


def empty_message_item(item):
    return (
        isinstance(item, dict)
        and item.get("type") == "message"
        and isinstance(item.get("content"), list)
        and all(empty_text_part(part) for part in item["content"])
    )


class SummaryMarker:
    """Append the routed tag to reasoning summaries (the thread's thinking blocks).

    The last delta of each summary part is held back by one event so the tag can
    be appended in place to it and to the matching done events: no fabricated
    events, no sequence-number surgery, byte-exact pass-through everywhere else.

    A ``signature`` now means a leading route header on every assistant text
    message, including commentary and messages without a phase. The first text
    delta receives it immediately; done events and full items carry the same
    prefix. Tool arguments and reasoning content never receive this header.

    The same pass keeps a relayed stream's response id consistent. A Codex-dry
    call crosses the local edge, which encrypts response ids, so the terminal
    event of the stream we receive carries a freshly encoded id; the Responses
    transform in front of the router reads that as a completion that renamed
    itself and replaces the whole turn with an error event. The id announced by
    `response.created` is the one that travels, so a terminal event is rewritten
    onto it before the block leaves.
    """

    def __init__(self, marker, signature=None, *, commentary_only=False):
        self.marker = marker
        self.signature = signature or None
        self.commentary_only = commentary_only
        self.commentary_id = None
        self.signature_shown = False
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""
        self._block = []
        self._held = None  # (key, block_lines)
        self._headed = set()  # messages whose streamed text already received a header
        self._header_parts = {}  # first nonempty text part of each message
        self._response_id = None  # the id this stream's completion must repeat
        self._response = None  # response.created snapshot for a synthetic failure terminal
        self._sequence_number = -1
        self.exposed = False
        self.actionable = False
        self.transport_error = None
        self.usage = None
        self.terminal_type = None
        self.terminal_error_code = None
        self.terminal_source = None
        self.empty_completion = False

    def observe_terminal(self, dtype, response):
        """Record protocol metadata shared by streaming and plain Responses."""
        self.terminal_type = dtype
        self.terminal_source = "upstream"
        error = response.get("error") if isinstance(response, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        self.terminal_error_code = (
            code if isinstance(code, str) and code in TERMINAL_ERROR_CODES
            else "other" if code is not None else None
        )
        self.usage = usage_counts(response.get("usage")) if isinstance(response, dict) else None
        if dtype == "response.completed" and isinstance(response, dict):
            output = response.get("output")
            # Unknown output may represent a server-side tool or a newer
            # modality. Only proven empty messages are safe to replay.
            self.empty_completion = (
                not self.actionable and isinstance(output, list)
                and all(empty_message_item(item) or (
                    isinstance(item, dict) and item.get("type") == "reasoning"
                ) for item in output)
            )

    @staticmethod
    def _emit(lines):
        return "".join(line + "\n" for line in lines) + "\n"

    @staticmethod
    def _event_type(block):
        for line in block:
            if line.startswith("event: "):
                return line[7:].strip()
        return ""

    @staticmethod
    def _data(block):
        for line in block:
            if line.startswith("data: "):
                try:
                    return json.loads(line[6:])
                except ValueError:
                    return None
        return None

    @staticmethod
    def _rebuild(block, data):
        return [
            f"data: {json.dumps(data, ensure_ascii=False)}" if line.startswith("data: ") else line
            for line in block
        ]

    def _tag(self, value):
        if not isinstance(value, str) or not value or self.marker in value:
            return value
        return value + self.marker

    def _sign(self, value):
        """Prefix a full text representation once, preserving an empty output."""
        if not self.signature or not isinstance(value, str) or not value:
            return value
        self.signature_shown = True
        return value if value.startswith(self.signature) else self.signature + value

    @staticmethod
    def _message_key(data):
        return data.get("item_id") or ("output", data.get("output_index", 0))

    def _sign_done_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        target = data.get("part") if isinstance(data.get("part"), dict) else data
        text = target.get("text")
        if isinstance(text, str) and text:
            key = self._message_key(data)
            index = data.get("content_index", 0)
            if self._header_parts.setdefault(key, index) == index:
                target["text"] = self._sign(text)
        return self._rebuild(block, data)

    def _sign_message_item(self, item):
        """One header on the first nonempty text part of an assistant message."""
        if (not self.signature or not isinstance(item, dict)
                or item.get("type") != "message" or item.get("role") not in (None, "assistant")):
            return
        if self.commentary_only:
            if item.get("phase") != "commentary":
                return
            if self.commentary_id is None and not self.signature_shown:
                self.commentary_id = item.get("id")
            if item.get("id") != self.commentary_id or (not self.commentary_id and self.signature_shown):
                return
        for index, part in enumerate(item.get("content") or []):
            if (isinstance(part, dict) and part.get("type") == "output_text"
                    and isinstance(part.get("text"), str) and part["text"]):
                part["text"] = self._sign(part["text"])
                self._header_parts.setdefault(item.get("id"), index)
                return

    def _flush_held(self, out):
        if self._held is not None:
            out.append(self._emit(self._held[1]))
            self._held = None

    def _tag_delta_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        data["delta"] = self._tag(data.get("delta"))
        return self._rebuild(block, data)

    def _tag_done_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        if "text" in data:
            data["text"] = self._tag(data.get("text"))
        part = data.get("part")
        if isinstance(part, dict) and "text" in part:
            part["text"] = self._tag(part.get("text"))
        return self._rebuild(block, data)

    def _tag_item_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        item = data.get("item")
        if isinstance(item, dict) and item.get("type") == "reasoning":
            for part in item.get("summary") or []:
                if isinstance(part, dict) and "text" in part:
                    part["text"] = self._tag(part.get("text"))
        self._sign_message_item(item)
        response = data.get("response")
        if isinstance(response, dict):
            for item in response.get("output") or []:
                if isinstance(item, dict) and item.get("type") == "reasoning":
                    for part in item.get("summary") or []:
                        if isinstance(part, dict) and "text" in part:
                            part["text"] = self._tag(part.get("text"))
                self._sign_message_item(item)
        return self._rebuild(block, data)

    def _process_block(self, block):
        out = []
        data = self._data(block)
        if not isinstance(data, dict):
            self._flush_held(out)
            out.append(self._emit(block))
            return out
        dtype = data.get("type")
        reasoning_text = dtype in (
            "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
            "response.reasoning_text.delta", "response.reasoning_text.done",
        )
        reasoning_part = dtype in (
            "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
        )
        part = data.get("part")
        empty_reasoning = (
            reasoning_text and data.get("delta") in (None, "") and data.get("text") in (None, "")
        ) or (
            reasoning_part and isinstance(part, dict) and part.get("type") == "summary_text"
            and part.get("text") in (None, "")
        )
        sequence_number = data.get("sequence_number")
        if isinstance(sequence_number, int) and not isinstance(sequence_number, bool):
            self._sequence_number = max(self._sequence_number, sequence_number)
        if dtype == "response.created":
            response = data.get("response")
            if isinstance(response, dict) and isinstance(response.get("id"), str):
                self._response_id = response["id"]
                self._response = json.loads(json.dumps(response))
        elif (
            isinstance(dtype, str)
            and dtype.startswith("response.")
            and dtype not in (
                "response.queued",
                "response.in_progress",
                *TERMINAL_EVENT_TYPES,
            )
            and not empty_reasoning
            and not (
                dtype in ("response.output_item.added", "response.output_item.done")
                and empty_message_item(data.get("item"))
            )
            and not (
                # A message envelope without content is not visible output.
                # Wait for a delta or the terminal snapshot before exposing it.
                dtype in ("response.output_item.added", "response.output_item.done")
                and isinstance(data.get("item"), dict)
                and data["item"].get("type") == "message"
                and "content" not in data["item"]
            )
            and not (
                dtype in ("response.content_part.added", "response.content_part.done")
                and empty_text_part(data.get("part"))
            )
            and not (
                dtype in ("response.output_item.added", "response.output_item.done")
                and isinstance(data.get("item"), dict)
                and data["item"].get("type") == "reasoning"
                and data["item"].get("summary") in (None, [])
            )
            and not (
                dtype in ("response.output_text.delta", "response.output_text.done")
                and not (data.get("delta") or data.get("text"))
            )
        ):
            # Once any model/tool/reasoning event is exposed, replaying the
            # canonical request on another model could duplicate visible text
            # or a side effect. Lifecycle-only prologues remain retryable.
            self.exposed = True
            if not (reasoning_text or reasoning_part or (
                dtype in ("response.output_item.added", "response.output_item.done")
                and isinstance(data.get("item"), dict)
                and data["item"].get("type") == "reasoning"
            )):
                self.actionable = True
        if self.signature and dtype == "response.output_item.added":
            item = data.get("item")
            if isinstance(item, dict) and item.get("type") == "message":
                self._sign_message_item(item)
                if item.get("id") in self._header_parts:
                    self._headed.add(item["id"])
                self._flush_held(out)
                out.append(self._emit(self._rebuild(block, data)))
                return out
        # Only the first real progress message is eligible in adaptive mode.
        # Never infer that unphased text, a final answer or tool data is chat.
        eligible = self.signature and (not self.commentary_only or
                                       self.commentary_id and self.commentary_id == data.get("item_id"))
        if eligible and dtype == "response.output_text.delta":
            key = self._message_key(data)
            delta = data.get("delta")
            if isinstance(delta, str) and delta and key not in self._headed:
                self._header_parts.setdefault(key, data.get("content_index", 0))
                data["delta"] = self._sign(delta)
                self._headed.add(key)
                block = self._rebuild(block, data)
            self._flush_held(out)
            out.append(self._emit(block))
            return out
        if eligible and dtype in ("response.output_text.done", "response.content_part.done"):
            self._flush_held(out)
            out.append(self._emit(self._sign_done_block(block)))
            return out
        if eligible and dtype == "response.content_part.added":
            part = data.get("part") or {}
            if part.get("type") == "output_text" and part.get("text"):
                block = self._sign_done_block(block)
                self._headed.add(self._message_key(data))
            self._flush_held(out)
            out.append(self._emit(block))
            return out
        if dtype == "response.reasoning_summary_text.delta":
            if self._held is not None:
                out.append(self._emit(self._held[1]))
            key = (data.get("item_id"), data.get("summary_index"))
            self._held = (key, block)
            return out
        if dtype == "response.reasoning_summary_text.done":
            if self._held is not None:
                key = (data.get("item_id"), data.get("summary_index"))
                held_block = self._held[1]
                if self._held[0] == key:
                    held_block = self._tag_delta_block(held_block)
                out.append(self._emit(held_block))
                self._held = None
            out.append(self._emit(self._tag_done_block(block)))
            return out
        if dtype == "response.reasoning_summary_part.done":
            if self._held is not None:
                key = (data.get("item_id"), data.get("summary_index"))
                held_block = self._held[1]
                if self._held[0] == key:
                    held_block = self._tag_delta_block(held_block)
                out.append(self._emit(held_block))
                self._held = None
            out.append(self._emit(self._tag_done_block(block)))
            return out
        if dtype == "response.output_item.done":
            item = data.get("item") or {}
            if item.get("type") == "reasoning":
                if self._held is not None:
                    held_block = self._held[1]
                    if self._held[0][0] == item.get("id"):
                        held_block = self._tag_delta_block(held_block)
                    out.append(self._emit(held_block))
                    self._held = None
                out.append(self._emit(self._tag_item_block(block)))
                return out
            if self.signature and item.get("type") == "message":
                self._flush_held(out)
                out.append(self._emit(self._tag_item_block(block)))
                return out
        if dtype in TERMINAL_EVENT_TYPES:
            self._flush_held(out)
            response = data.get("response")
            self.observe_terminal(dtype, response)
            if dtype == "response.completed" and isinstance(response, dict):
                if self.empty_completion and self.exposed:
                    # Thinking is live progress, but not a completed answer.
                    # Its bytes already escaped: fail explicitly without replay.
                    data["type"] = self.terminal_type = "response.failed"
                    response["status"] = "failed"
                    response["error"] = {
                        "code": "empty_completion",
                        "message": "model completed with reasoning but no answer or tool call",
                    }
                    self.terminal_source = "local_empty_completion"
                    self.terminal_error_code = "empty_completion"
                    block = ["event: response.failed" if line.startswith("event:") else line
                             for line in self._rebuild(block, data)]
            if (
                self._response_id
                and isinstance(response, dict)
                and response.get("id") != self._response_id
            ):
                # Two encodings of one response id, not two responses: the
                # consumer in front of us only accepts a completion that repeats
                # the id it already saw.
                response["id"] = self._response_id
                block = self._rebuild(block, data)
            out.append(self._emit(self._tag_item_block(block)))
            return out
        self._flush_held(out)
        out.append(self._emit(block))
        return out

    def fail_transport(self, message):
        """Close an already-exposed stream with a valid Responses terminal."""
        out = []
        self._flush_held(out)
        response = (
            json.loads(json.dumps(self._response))
            if isinstance(self._response, dict)
            else {}
        )
        response.setdefault("id", self._response_id or "resp_jev_transport_failure")
        response.setdefault("object", "response")
        response.setdefault("output", [])
        response["status"] = "failed"
        response["error"] = {"code": "server_error", "message": message}
        if self.usage is not None:
            response["usage"] = self.usage
        event = {
            "type": "response.failed",
            "sequence_number": self._sequence_number + 1,
            "response": response,
        }
        self.transport_error = message
        self.terminal_type = "response.failed"
        self.terminal_source = "local_transport"
        self.terminal_error_code = "server_error"
        out.append(
            "event: response.failed\n"
            f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        )
        out.append("data: [DONE]\n\n")
        return "".join(out)

    def feed(self, raw):
        self._buf += self._decoder.decode(raw)
        out = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            if line == "":
                if self._block:
                    out.extend(self._process_block(self._block))
                    self._block = []
                out.append("\n")
            else:
                self._block.append(line)
        return "".join(out)

    def flush(self):
        out = []
        self._flush_held(out)
        if self._block:
            out.append(self._emit(self._block))
            self._block = []
        out.append(self._buf)
        self._buf = ""
        return "".join(out)


def assemble_sse(raw):
    """Rebuild the final response object from an SSE stream (non-stream requests)."""
    final = None
    error = None
    items = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            event = json.loads(chunk)
        except ValueError:
            continue
        etype = event.get("type") if isinstance(event, dict) else None
        if etype == "response.output_item.done" and isinstance(event.get("item"), dict):
            items[event.get("output_index") or 0] = event["item"]
        elif etype in TERMINAL_EVENT_TYPES:
            final = event.get("response")
        elif etype == "error":
            error = event
    if final is not None:
        if not final.get("output") and items:
            final["output"] = [items[i] for i in sorted(items)]
        return final
    if error is not None:
        return {"error": error}
    return None


def log_line(record):
    try:
        append_private(LOG_PATH, json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "jev-router/1.5"

    def setup(self):
        super().setup()
        self.connection.settimeout(READ_TIMEOUT)
        self._response_started = False

    def send_response(self, code, message=None):
        self._response_started = True
        super().send_response(code, message)

    def _body(self, limit):
        """Validate framing and read a bounded JSON object within a deadline."""
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            self._json(400, {"error": {"message": "one Content-Length required"}})
            return None
        try:
            length = int(lengths[0])
        except ValueError:
            length = -1
        if length <= 0:
            self._json(400, {"error": {"message": "invalid Content-Length"}})
            return None
        if length > limit:
            self._json(413, {"error": {"message": "body too large"}})
            return None
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": {"message": "application/json required"}})
            return None
        deadline = time.monotonic() + READ_TIMEOUT
        pieces, remaining = [], length
        while remaining:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("request body deadline")
            self.connection.settimeout(left)
            chunk = self.rfile.read1(min(65536, remaining))
            if not chunk:
                self._json(400, {"error": {"message": "incomplete request body"}})
                return None
            pieces.append(chunk)
            remaining -= len(chunk)
        self.connection.settimeout(READ_TIMEOUT)
        try:
            body = json.loads(b"".join(pieces))
        except (ValueError, UnicodeError):
            self._json(400, {"error": {"message": "invalid json"}})
            return None
        if not isinstance(body, dict):
            self._json(400, {"error": {"message": "json object expected"}})
            return None
        return body

    def log_message(self, *args):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ask(self):
        """Typed pass-through to System One for local callers (:4319, loopback only).

        No policy, no logging of the caller's state: the body is validated,
        forwarded as-is and only the typed answers come back.
        """
        body = self._body(ASK_MAX_BYTES)
        if body is None:
            return
        state, questions, error = validate_ask(body)
        if error:
            return self._json(400, {"error": {"message": error}})
        try:
            config = decision_config(default_timeout=ASK_TIMEOUT)
        except ValueError as exc:
            return self._json(503, {"error": {"message": str(exc)}})
        required = body.get("required_decision_provider")
        if required is not None and required != config["provider"]:
            return self._json(409, {"error": {"message": "Required decision provider is unavailable"}})
        provider = "Clef" if config["provider"] == "clef" else "Jev"
        key = load_decision_key(config)
        if not key:
            return self._json(503, {"error": {"message": f"{provider} API key is not configured"}})
        t0 = time.time()
        try:
            answer = call_jev_routed(key, state, questions, timeout=ASK_TIMEOUT, config=config)
        except Exception:
            return self._json(502, {"error": {"message": f"{provider} provider unavailable"}})
        return self._json(200, {
            "decision_provider": config["provider"],
            "model": answer.get("model"),
            "answers": answer.get("answers") or {},
            "usage": answer.get("usage") or {},
            **({"decision_cache": answer["decision_cache"]} if "decision_cache" in answer else {}),
            "ms": int((time.time() - t0) * 1000),
        })

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("/v1/models", "/models"):
            config = decision_health()
            provider = config["decision_provider"]
            modes = ["auto"]
            if provider == "clef" and config.get("local_executor_configured"):
                modes.append("auto-local")
            if (config.get("adaptive_effort") or {}).get("permitted"):
                modes.append("adaptive")
            self._json(200, {
                "object": "list",
                "data": [{
                    "id": model_id,
                    "object": "model",
                    "created": 1758000000,
                    "owned_by": provider,
                    "name": (f"Adaptive ({config['adaptive_effort']['model']})" if model_id == "adaptive" else
                             "Auto (Clef Local)" if model_id == "auto-local" else
                             "Auto (Clef)" if provider == "clef" else DISPLAY_NAME),
                } for model_id in modes],
            })
        elif path in ("/health", ""):
            config = decision_health()
            self._json(200, {"ok": "decision_config_error" not in config,
                             "service": "jev-router", "version": VERSION,
                             "policy_version": POLICY_VERSION,
                             "auth_configured": bool(local_secret()), **config})
        else:
            self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        self.close_connection = True
        self._response_started = False
        try:
            secret = local_secret()
            if not secret:
                return self._json(503, {"error": {"message": "local credential not configured"}})
            if not authorized(self.headers.get("Authorization"), secret):
                return self._json(401, {"error": {"message": "Unauthorized"}})
            # Browsers are not clients of this local server.
            if self.headers.get("Origin"):
                return self._json(403, {"error": {"message": "browser origin not supported"}})
            self._post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            try:
                if not self._response_started:
                    self._json(502, {"error": {"message": "local router request failed"}})
            except Exception:
                pass

    def _post(self):
        path = self.path.split("?", 1)[0]
        if path.rstrip("/") in ASK_PATHS:
            return self._ask()
        if path.rstrip("/") not in ("/responses", "/v1/responses"):
            return self._json(404, {"error": {"message": "unsupported path"}})
        payload = self._body(RESPONSE_MAX_BYTES)
        if payload is None:
            return
        try:
            config = decision_config()
        except ValueError as exc:
            return self._json(503, {"error": {"message": str(exc)}})
        provider = config["provider"]
        baseline = config["baseline"]
        mode = payload.get("model", "auto") if provider == "clef" else None
        if payload.get("model") == "adaptive" and provider != "clef":
            return self._json(400, {"error": {"message": "Adaptive effort requires local Clef"}})
        if provider == "clef" and mode != "adaptive" and mode not in CLEF_ALL_MODES:
            return self._json(400, {"error": {"message": "unsupported Clef Auto mode"}})
        if mode == "auto-local" and (not config.get("local_executor") or config.get("local_executor_error")):
            return self._json(400, {"error": {"message": config.get("local_executor_error") or
                "Auto (Clef Local) requires a valid local executor; configure local-executor first"}})
        if mode == "adaptive":
            try:
                profile = adaptive_effort.load_profile(STATE, bounds=config["effort_bounds"])
                if not profile:
                    raise ValueError("Adaptive effort is disabled")
                levels, override = profile.menu(payload)
            except ValueError as exc:
                return self._json(400, {"error": {"message": str(exc)}})
        elif provider == "clef":
            try:
                cap = clef_sol_cap(payload, mode)
                if mode != "auto-local" and not clef_compact.menus(config["effort_bounds"], cap):
                    raise ValueError("No model has an allowed effort under this ceiling")
            except ValueError as exc:
                return self._json(400, {"error": {"message": str(exc)}})
        self._feedback = feedback_for(STATE) if mode is not None else None
        self._feedback_scope = None
        self._feedback_attempt_count = 0
        self._attempts = []
        if self._feedback is None:
            return self._route_payload(payload, config, path)
        if isinstance(payload.get("prompt_cache_key"), str) and payload["prompt_cache_key"].strip():
            self._feedback_scope = cache_scope(payload, None)
        # A client can send its next result as soon as it sees completion,
        # before the previous handler has finished recording its route.
        with self._feedback.handoff(self._feedback_scope):
            if mode == "adaptive":
                return self._route_adaptive(payload, config, profile, levels, override)
            try:
                return self._route_payload(payload, config, path)
            finally:
                self._record_feedback_attempts()

    def _record_feedback_attempts(self):
        if self._feedback is None:
            return
        for attempt in self._attempts[self._feedback_attempt_count:]:
            self._feedback.record(self._feedback_scope, attempt.get("model"), attempt.get("effort"),
                                  attempt.get("usage"), attempt.get("latency_ms"),
                                  attempt.get("completion"))
            self._feedback_attempt_count += 1

    def _relay_refusal(self, status, ctype, data):
        self.send_response(status)
        self.send_header("Content-Type", ctype or "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _route_adaptive(self, payload, config, profile, levels, override):
        """One native attempt. Effort and its transport belong to the user turn."""
        started = time.monotonic()
        stream = payload.get("stream") is True
        scope = self._feedback_scope
        strip_signatures(payload)
        # Hash the caller's canonical request before applying any effort. A
        # request-level fallback must never become the next caller's header.
        signature = _cache_signature(payload)
        history = _adaptive_history(payload.get("input"))
        work, positions = _adaptive_work(history, signature)
        contract = _lease_contract_fingerprint(payload)
        state_key = _adaptive_state_key(scope, payload.get("input"), override)
        previous = ADAPTIVE_TURNS.get(state_key, _cache_ttl_seconds(payload))
        off = os.path.exists(OFF_PATH)
        shadow = not off and os.path.exists(SHADOW_PATH)
        same_policy = (previous.get("revision") == profile.revision
                       and previous.get("controls") == (off, shadow))
        compatible = (same_policy and previous.get("contract") == contract
                      and _cache_prefix_matches(previous.get("signature"), signature))
        prior = previous.get("work", ()) if same_policy else ()
        active = (bool(prior) and prior[-1] is not None and work[:len(prior)] == prior
                  and None not in work[len(prior):] and len(levels) > 1 and not off)
        steering = active and work != prior
        first = previous["first"] if active else len(work) - 1
        continuation = compatible and active and not steering and previous["effort"] in levels
        verification = (self._feedback.observe("adaptive:" + scope, payload)
                        if scope and not override else None)
        failed = verification and verification["outcome"] == "fail"
        current = previous["choice"] if active else None
        floor = previous.get("floor") if active else None
        if active and current not in levels:  # The caller lowered the picker ceiling.
            current = levels[-1]
        if floor is not None and floor not in levels:
            floor = levels[-1]
        assessment_since = previous.get("assessment_since") if active else None
        if assessment_since is not None and not continuation:
            # Do not interpret offsets from a different request as evidence of delivery.
            assessment_since = len(payload["input"])
        evidence = previous.get("evidence") if continuation else None
        schedule = previous["schedule"] if continuation else adaptive_effort.ReviewSchedule()
        reassess = None
        trigger = None
        intent = ""
        previews = ()
        if continuation:
            if failed and current != levels[-1]:
                reassess = "verified_failure"
                trigger = "verified_failure"
            elif not failed and profile.inline:
                fresh = _adaptive_progress(history, len(previous["signature"]["items"]))
                if fresh and fresh[0] != evidence:
                    evidence, intent, previews, new_tool = fresh
                    trigger = schedule.trigger(new_intent=bool(intent), verified=bool(verification),
                                               new_tool=new_tool)
                    if trigger:
                        reassess = "progress"
                    else:
                        trigger = "backoff" if schedule.cooling else "deferred"
                        schedule = schedule.defer(len(payload["input"]))
        reasoning = payload.get("reasoning") or {}
        cap = reasoning.get("effort") if profile.levels else None
        decision_ms = None
        decision_cache = decision_usage = None
        decision_timeout = None
        timed_out = False

        def decide(questions):
            nonlocal decision_ms, decision_cache, decision_usage, decision_timeout, timed_out
            # A full cold reload can take much longer than a normal decision.
            # Respect lower user limits on both opening and progress calls.
            decision_timeout = min(config["timeout"], 2.0 if reassess == "progress" else 4.0)
            classifier_config = {**config, "timeout": decision_timeout,
                                 "adaptive_revision": profile.revision}
            before = time.monotonic()
            try:
                result = call_jev_routed(None, state, questions, config=classifier_config)
                if isinstance(result, dict):
                    decision_cache = result.get("decision_cache")
                    decision_usage = usage_counts(result.get("usage"))
                return result
            except OSError as exc:
                timed_out = isinstance(getattr(exc, "reason", exc), TimeoutError)
                raise
            finally:
                decision_ms = round((time.monotonic() - before) * 1000)

        if len(profile.levels) < 2:
            effort, source = override or cap or profile.default, "passthrough"
        elif override:
            effort, source = override, "override"
        elif off:
            effort, source = levels[-1], "disabled"
        elif continuation and not reassess:
            effort, source = current, "lease"
        else:
            choices = levels
            # Resolve the active request against this input even if earlier tool items moved.
            view = history[positions[first]:] if steering or floor is not None else history
            state = decision_dossier({**payload, "input": view}, adaptive=True)
            if steering:
                state["current_effort"] = current
            followup = (not continuation and bool(state.get("previous_proposal"))
                        and len(state["task"]) <= SHORT_FOLLOWUP_CHARS)
            if failed:
                state["verified_failure"] = verification["check_kinds"]
            if reassess == "progress":
                state["current_effort"] = current
                _progress_context(state, history, schedule.pending, intent, previews,
                                  assessment_since=assessment_since)
                if verification:
                    state["verified_pass"] = verification["check_kinds"]
            if reassess == "verified_failure":
                choices = levels[levels.index(current):]
            effort, source, owed, floor = adaptive_effort.choose(
                profile, choices, decide, current=current, progress=reassess == "progress",
                followup=followup, pending=assessment_since is not None,
                assistant_update="user_visible_statement" in state, steering=steering, floor=floor)
            if steering and floor is None:
                first = len(work) - 1
            if not owed:
                assessment_since = None
            elif source == "clef" and (followup or "user_visible_statement" in state):
                assessment_since = len(payload["input"])
        choice = effort
        if reassess:
            schedule = schedule.reviewed(changed=choice != current, unavailable=source == "fallback")
        if shadow and levels:
            effort = levels[-1]

        updates = ()
        if source in ("passthrough", "override"):
            payload.update(model=profile.model, stream=True)
            transport = source
        else:
            base = previous["base"] if compatible else levels[-1]
            updates, transport = apply_route_payload(
                payload, profile.model, effort, {**reasoning, "effort": base},
                prior_updates=previous["updates"] if compatible else (),
                update_levels=levels if profile.inline else (),
                tool_updates=compatible and profile.inline)
        shown = previous.get("shown")
        notice = None
        if stream and shown != (profile.model, effort):
            notice = presentation_signature(payload, {"model": profile.model, "effort": effort})
        status, out, ctype, _, unwritten, _ = self._forward(
            payload, "/v1/responses", stream, False, "", profile.model, notice, effort,
            exact_route=True, pinned_native=True)
        if unwritten is not None:
            self._relay_refusal(status, ctype, unwritten)
        attempt = self._attempts[-1]
        complete = status == 200 and attempt["completion"] == "response.completed"
        if complete:
            if attempt.get("route_announced"):
                shown = (profile.model, effort)
            ADAPTIVE_TURNS.put(state_key, revision=profile.revision, controls=(off, shadow), schedule=schedule,
                               contract=contract, work=work, first=first, floor=floor, signature=signature,
                               base=(payload.get("reasoning") or {}).get("effort"),
                               updates=updates, effort=effort, choice=choice, shown=shown, evidence=evidence,
                               assessment_since=assessment_since)
        log_line({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "policy_version": adaptive_effort.POLICY,
            "profile_revision": profile.revision, "auto_mode": "adaptive",
            "decision_provider": "clef", "decision_source": source, "decision_cache": decision_cache,
            "decision_usage": decision_usage,
            "gate": "shadow" if shadow else source, "would": choice if shadow else None,
            "lease_hit": source == "lease", "verification": verification,
            "steering": steering, "effort_floor": floor,
            "reassessment": reassess, "review_trigger": trigger,
            "model": profile.model, "effort": effort, "effort_cap": cap,
            "effort_transport": transport, "cache_scope": scope, "prefix_matched": compatible,
            "attempts": self._attempts, "status": status, "completion_status": attempt["completion"],
            "outcome_status": 200 if complete else (502 if status == 200 else status),
            "out": out, "decision_ms": decision_ms,
            "decision_timeout_ms": round(decision_timeout * 1000) if decision_timeout else None,
            "decision_timed_out": timed_out,
            "total_ms": round((time.monotonic() - started) * 1000),
        })

    def _route_payload(self, payload, config, path):
        provider, baseline = config["provider"], config["baseline"]
        mode = payload.get("model", "auto") if provider == "clef" else None
        sol_cap = clef_sol_cap(payload, mode) if mode is not None else None
        bounds = config.get("effort_bounds") if mode is not None else None
        executor = config.get("local_executor") if mode == "auto-local" else None
        compact = mode == "auto" and config.get("clef_profile") == clef_compact.PROFILE
        self._local_executor_model = executor["model"] if executor else None
        permitted_models = (executor["model"], SOL) if executor else tuple(TIERS)
        local_error = local_replay_error(payload, executor) if executor else None
        local_eligible = local_error is None
        if local_error and not allowed_efforts(SOL, bounds, sol_cap):
            return self._json(400, {"error": {"message": local_error + "; no permitted Sol effort is available"}})
        if mode is not None:
            baseline, _ = clef_route(baseline, None, mode, sol_cap, bounds, executor)
        # Our own answer signatures never travel back upstream (see
        # strip_signatures): the model must not read its own route tag.
        stripped = strip_signatures(payload)

        t0 = time.time()
        debug = os.path.exists(DEBUG_PATH)
        if debug:
            try:
                append_private(os.path.join(STATE, "jev-router-debug.jsonl"), json.dumps(
                    {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "shape": _debug_shape(payload)},
                    ensure_ascii=False) + "\n")
            except OSError:
                pass
        task, prev_assistant, signals = extract(payload)
        step = classify(payload)
        stream_requested = payload.get("stream") is True

        tier = depth = conf = None
        decision_ms = None
        decision = None
        jev_usage = None
        decision_cache = None
        decision_source = None
        scope = cache_scope(payload, task)
        lease_scope = f"{scope}:clef:{mode}" if mode is not None else scope
        lease_payload = ({**payload, "_router_lease_mode": mode, "_router_sol_effort_cap": sol_cap,
                          "_router_effort_bounds": bounds, "_router_local_executor": executor,
                          "_router_local_eligible": local_eligible,
                          "_router_local_transport": config.get("local_executor_transport") if executor else None}
                         if mode is not None else payload)
        feedback, feedback_scope = self._feedback, self._feedback_scope
        verification = feedback.observe(feedback_scope, payload) if feedback is not None else None
        # Judge/check evidence uses the original result, including its exit status.
        # Normalize execution history before hashing it so previews remain stable
        # on full replay, including after service restart or a model switch.
        output_preview = (preview_tool_outputs(payload, STATE) if mode is not None
                          else {"count": 0, "original_bytes": 0, "preview_bytes": 0})
        canonical_items = (list(payload["input"])
                           if isinstance(payload.get("input"), list) else None)
        canonical_signature = _cache_signature(payload)
        lease_signature = canonical_signature if compact else None
        if mode == "auto":
            lease_payload["_router_profile"] = config["clef_profile"]
        if verification is not None:
            # A new check outcome changes the decision even on a clean tool chain.
            with _route_lease_lock:
                for profile in CLEF_ALL_MODES:
                    _route_leases.pop(f"{scope}:clef:{profile}", None)
        affinity = cache_affinity(scope, payload, signature=canonical_signature, permitted_models=permitted_models,
                                  transport_identity=config.get("local_executor_transport") if executor else None)
        leased = route_lease(lease_scope, lease_payload, step, signature=lease_signature)
        if os.path.exists(OFF_PATH):
            model, effort, speed, gate = baseline, None, "default", "off"
        else:
            if leased is not None:
                decision = execution_decision(leased, provider, mode, sol_cap, bounds, executor)
                decision_source = "lease"
            elif task or step.get("digest") or signals.get("has_image"):
                jt0 = time.monotonic()
                state = jev_state(task, prev_assistant, signals, step, affinity)
                failure_evidence = route_failure_evidence(scope, payload)
                if failure_evidence:
                    state["recent_route_failure"] = failure_evidence
                policy = None
                if mode is not None:
                    # Native System One serializes in insertion order. Preserve the
                    # classic prompt even when compact Auto is enabled for new chats.
                    policy = {"mode": mode, "preference": CLEF_ALL_MODES[mode]["preference"],
                              "sol_effort_cap": sol_cap, "effort_bounds": bounds,
                              "astra_efforts": [] if executor else allowed_efforts(ASTRA, bounds, sol_cap)}
                    if not compact:
                        policy.update(local_executor=executor, local_eligible=local_eligible,
                                      local_unavailable_reason=local_error, context_k=_estimated_context_k(payload))
                    policy["feedback"] = feedback.context(feedback_scope, include_statistics=not compact)
                try:
                    # The local client reads its own key exactly once. Never discover
                    # credentials or build the classifier request on a lease hit.
                    key = load_decision_key(config) if mode is None else None
                    if mode is None and not key:
                        raise ValueError("missing Jev credential")
                    result, decision = fresh_decision(key, state, config, policy=policy,
                                                      local_eligible=local_eligible)
                    decision_cache = result.get("decision_cache") if mode is not None else None
                    raw_usage = result.get("usage") or {}
                    if not isinstance(raw_usage, dict):
                        raw_usage = {}
                    jev_usage = {k: v for k, v in raw_usage.items()
                                 if k in ("input_tokens", "output_tokens", "inputTokens", "outputTokens")
                                 and isinstance(v, int) and not isinstance(v, bool) and v >= 0}
                    decision_source = provider
                except Exception as exc:
                    model, effort, speed, gate = baseline, "medium", "default", f"{provider}_error:{type(exc).__name__}"
                    decision_source = "technical_fallback"
                decision_ms = int((time.monotonic() - jt0) * 1000)
            else:
                model, effort, speed, gate = baseline, "medium", "default", "no_key_or_task"
                decision_source = "technical_fallback"
            if decision is not None:
                tier, depth, conf = decision["model"], decision["effort"], decision["confidence"]
                model, effort, speed, _ = (tier, depth, "default", "apply") if executor else route(tier, depth)
                gate = decision["gate"]

        if mode is not None:
            model, effort = clef_route(model, effort or (payload.get("reasoning") or {}).get("effort"), mode, sol_cap, bounds, executor)

        shadow_enabled = os.path.exists(SHADOW_PATH)

        would = None
        if shadow_enabled:
            would = {"model": model, "effort": effort, "speed": speed, "gate": gate}
            label = route_label(baseline)[0]
            model, effort, speed, gate = baseline, None, "default", f"shadow({label})"
            if mode is not None:
                model, effort = clef_route(model, (payload.get("reasoning") or {}).get("effort"), mode, sol_cap, bounds, executor)

        # ONLY while native usage is exhausted (manual flag or observed quota
        # failure), replace the OpenAI ladder with locally discovered configured
        # routes. Healthy native turns never enumerate providers.
        dry_reason = native_dry()
        native_model = model
        fallback_plan = []
        no_fallback = False

        def permitted_fallbacks():
            if executor:
                # One configured local route is an explicit alternative to exhausted Sol.
                return [executor["model"]] if local_eligible and executor["model"] not in {
                    attempt.get("model") for attempt in self._attempts} else []
            candidates = fallback_candidates(native_model, payload)
            # Only explicit, currently eligible native model IDs can serve Clef.
            candidates = [m for m in candidates if m.rsplit("/", 1)[-1] not in RETIRED_LUNA]
            return ([candidate for candidate in candidates if candidate in CLEF_MODELS
                     and allowed_efforts(candidate, bounds, sol_cap)
                     and candidate not in {attempt.get("model") for attempt in self._attempts}]
                    if provider == "clef" else candidates)

        if dry_reason and model in TIERS:
            fallback_plan = permitted_fallbacks()
            if fallback_plan:
                model = fallback_plan.pop(0)
                effort = tandem_effort(effort, native_model)
                speed = "default"
                gate = f"codex_dry({dry_reason}):{native_model}"
            else:
                no_fallback = True
                gate = f"codex_dry(no_candidate):{native_model}"

        # Display the model actually serving the request, including shadow and
        # operational fallbacks, rather than a hypothetical classification.
        if mode is not None:
            model, effort = clef_route(model, effort, mode, sol_cap, bounds, executor)

        original_transport = {key: payload[key] for key in ("include", "previous_response_id") if key in payload}
        original_reasoning = (
            dict(payload["reasoning"]) if isinstance(payload.get("reasoning"), dict) else None
        )
        applied_updates = ()
        effort_transport = None

        def apply_route(model, effort):
            nonlocal applied_updates, effort_transport
            for key in ("include", "previous_response_id"):
                if key in original_transport:
                    payload[key] = original_transport[key]
                else:
                    payload.pop(key, None)
            if model.rsplit("/", 1)[-1] in RETIRED_LUNA:
                raise ValueError("Retired execution model")
            if provider == "clef" and model not in ((executor["model"], SOL) if executor else CLEF_MODELS):
                raise ValueError("Clef execution is restricted to Sol or Astra")
            reasoning = original_reasoning
            cached_updates = _cached_updates(scope, model, canonical_signature, _cache_ttl_seconds(payload))
            if mode is not None:
                model, effort = clef_route(model, effort, mode, sol_cap, bounds, executor)
                reasoning = dict(original_reasoning or {})
                reasoning["effort"] = clef_effort(mode, reasoning.get("effort") or effort, model, sol_cap, bounds)
                cached_updates = tuple((index, clef_effort(mode, previous, model, sol_cap, bounds)) for index, previous in cached_updates)
            applied_updates, effort_transport = apply_route_payload(
                payload, model, effort, reasoning, canonical_items, cached_updates,
            )
            if executor and model == executor["model"]:
                # Generic adapters translate portable message/tool history. Native
                # control updates and encrypted reasoning are not local context.
                if isinstance(payload.get("input"), list):
                    payload["input"] = [item for item in payload["input"]
                                        if not isinstance(item, dict) or item.get("type") != "configuration_update"]
                payload.pop("previous_response_id", None)
                payload.pop("include", None)
            if isinstance(payload.get("input"), list):
                # Inline caller updates must not override this attempt's model.
                # Retain historical reasoning and other transport settings.
                bounded_items = []
                for item in payload["input"]:
                    if isinstance(item, dict) and item.get("type") == "configuration_update":
                        item = {key: value for key, value in item.items() if key != "model"}
                        if mode is not None and isinstance(item.get("reasoning"), dict):
                            item["reasoning"] = {**item["reasoning"],
                                                 "effort": clef_effort(mode, item["reasoning"].get("effort"), model, sol_cap, bounds)}
                        if set(item) == {"type"}:
                            continue
                    bounded_items.append(item)
                payload["input"] = bounded_items
                if mode is None:
                    return model, effort
                # The final inline reasoning update otherwise wins over the
                # request-level effort. Make the chosen effort authoritative.
                for item in reversed(bounded_items):
                    if (isinstance(item, dict) and item.get("type") == "configuration_update"
                            and isinstance(item.get("reasoning"), dict)):
                        item["reasoning"] = {**item["reasoning"], "effort": effort}
                        break
            return model, effort

        if not no_fallback:
            model, effort = apply_route(model, effort)
            if debug:
                try:
                    append_private(os.path.join(STATE, "jev-router-debug.jsonl"), json.dumps(
                        {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "phase": "forward",
                         "cache_scope": scope, "shape": _debug_shape(payload)},
                        ensure_ascii=False) + "\n")
                except (OSError, ValueError, TypeError):
                    pass

        def forward(model, effort, exact=True):
            # Generate presentation metadata once per actual attempt, including recovery.
            shown = {"model": model, "effort": effort or (original_reasoning or {}).get("effort")}
            marker = route_marker(model, shown["effort"])
            signature = None if compact else presentation_signature(payload, shown)
            return self._forward(payload, "/v1/responses", stream_requested, debug, marker,
                                 model, signature, effort, exact_route=exact)

        self._attempts = []
        if no_fallback:
            status, out_kind, ctype, quota_hit, resets_at = (
                503, "json", "application/json", False, None
            )
            unwritten = json.dumps({
                "error": {
                    "message": "native Codex usage is exhausted and no compatible configured fallback is available"
                }
            }).encode("utf-8")
        else:
            status, out_kind, ctype, quota_hit, unwritten, resets_at = forward(
                model, effort, exact=provider == "clef" or bool(dry_reason and model not in TIERS))
        retried = False
        fallback = None
        if quota_hit and model in TIERS and not dry_reason:
            # Native usage is exhausted: discover fallback routes now, then
            # retry this exact canonical call before anything reaches the client.
            mark_native_dry("quota", resets_at=resets_at)
            dry_reason = "quota"
            fallback_plan = permitted_fallbacks()
            if fallback_plan:
                model = fallback_plan.pop(0)
                effort = tandem_effort(effort, native_model)
                model, effort = apply_route(model, effort)
                retried = True
                gate = f"codex_dry(retry):{native_model}"
                status, out_kind, ctype, quota_hit, unwritten, _resets_at = forward(model, effort)
            else:
                gate = f"codex_dry(no_candidate):{native_model}"
        elif status == 200 and not dry_reason and model in TIERS and os.path.exists(DRY_STATE_PATH):
            # Native answered again: drop the stale auto state (never the flag).
            clear_native_dry()
            dry_reason = "cleared"
        if (model not in TIERS and status in RETRYABLE_TANDEM_STATUS
                and unwritten is not None and fallback_plan):
            # One bounded sibling attempt. The candidate resolver already
            # removed jev/auto and incompatible/offline local routes.
            fallback = fallback_plan.pop(0)
            model, effort = fallback, tandem_effort(effort, native_model)
            model, effort = apply_route(model, effort)
            gate = f"codex_dry(fallback):{native_model}"
            status, out_kind, ctype, quota_hit, unwritten, _resets_at = forward(model, effort)
        if (executor and model == executor["model"] and len(self._attempts) == 1
                and status >= 400 and unwritten is not None and not self._response_started
                and allowed_efforts(SOL, bounds, sol_cap) and not native_dry()):
            # Local outage/empty output: a single bounded Sol attempt before bytes escape.
            model, effort = clef_route(SOL, "medium", mode, sol_cap, bounds, executor)
            model, effort = apply_route(model, effort)
            retried = True
            gate = "local_executor_retry"
            status, out_kind, ctype, quota_hit, unwritten, _resets_at = forward(model, effort)
        if (not dry_reason and model in TIERS and len(self._attempts) == 1
                and status == 502 and unwritten is not None
                and self._attempts[-1].get("completion") == "empty_completion"):
            # Native-only technical recovery, once and before any bytes escape.
            # Do not re-enter native service after a quota/provider fallback.
            recovery_model, recovery_effort = (SOL if provider == "clef" else ASTRA), "medium"
            if mode is not None:
                recovery_model, recovery_effort = clef_route(recovery_model, recovery_effort, mode, sol_cap, bounds, executor)
            if (model, effort) != (recovery_model, recovery_effort):
                model, effort = recovery_model, recovery_effort
                model, effort = apply_route(model, effort)
                retried = True
                gate = "empty_completion_retry"
                status, out_kind, ctype, quota_hit, unwritten, _resets_at = forward(
                    model, effort, exact=provider == "clef")
        if unwritten is not None:
            # Every model that could have served this turn refused it, and the
            # refusal was held back only because another attempt might have
            # followed. None did, so the caller gets the refusal instead of a
            # request nobody ever answers.
            self._relay_refusal(status, ctype, unwritten)

        final_attempt = None
        observed_attempt = None
        for attempt in reversed(self._attempts):
            if attempt.get("model") != model:
                continue
            if observed_attempt is None:
                observed_attempt = attempt
            if attempt.get("status") == 200:
                final_attempt = attempt
                break
        completed_status = (
            200 if final_attempt
            and final_attempt.get("terminal_type") == "response.completed"
            else status if status != 200 else 502
        )
        remember_cache_model(
            scope, payload, model, completed_status,
            usage=final_attempt.get("usage") if final_attempt else None,
            effort=effort,
            signature=canonical_signature,
            updates=applied_updates, permitted_models=permitted_models,
            transport_identity=config.get("local_executor_transport") if executor else None,
        )
        # A recovery validates the serving model, never the failed original route.
        lease_decision = decision if (
            decision and not retried and not fallback and not shadow_enabled
            and decision.get("model") == model and decision.get("effort") == effort
        ) else None
        remember_route_lease(lease_scope, lease_payload, step, lease_decision, completed_status,
                             signature=lease_signature)
        route_failure_evidence(scope, payload, self._attempts)
        self._record_feedback_attempts()
        log_line({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "policy_version": POLICY_VERSION,
            "route_probabilities": decision["probabilities"] if decision else None,
            "chosen_probability": decision["chosen_probability"] if decision else None,
            "astra_policy": decision["astra_policy"] if decision else None,
            "base_tier": decision["base_model"] if decision else None,
            "jev_usage": jev_usage if provider == "jev" else None,
            "decision_usage": jev_usage,
            "decision_cache": decision_cache,
            "attempts": self._attempts,
            "decision_source": decision_source,
            "decision_provider": provider,
            "auto_mode": mode,
            "clef_profile": config.get("clef_profile") if mode == "auto" else None,
            "effort_policy": CLEF_EFFORT_POLICY if mode is not None else None,
            "sol_effort_cap": sol_cap,  # Legacy field for prior reports.
            "effort_cap": sol_cap,
            "effort_bounds": bounds,
            "local_executor": executor["model"] if executor else None,
            "local_eligible": local_eligible if executor else None,
            "local_unavailable_reason": local_error,
            "verification": verification,
            "tool_output_preview": output_preview,
            "lease": decision.get("lease") if decision else None,
            "lease_hit": decision_source == "lease",
            "gate": gate,
            "tier": tier,
            "conf": conf,
            "depth": depth,
            "model": model,
            "effort": effort,
            "speed": speed,
            "native": native_model,
            "dry": dry_reason,
            "routing_scope": decision.get("lease") if decision else "call",
            "effort_transport": effort_transport,
            "cache_scope": scope,
            "cache_state": affinity,
            "cache_key_present": isinstance(payload.get("prompt_cache_key"), str)
                                 and bool(payload["prompt_cache_key"].strip()),
            "retried": retried,
            "fallback": fallback,
            "fallback_candidates": [attempt["model"] for attempt in self._attempts
                                    if attempt["model"] not in TIERS],
            "jev_ms": decision_ms if provider == "jev" else None,
            "decision_ms": decision_ms,
            "total_ms": int((time.time() - t0) * 1000),
            "status": status,
            "outcome_status": completed_status,
            "completion_status": (
                observed_attempt.get("completion") if observed_attempt else None
            ),
            "stream": stream_requested,
            "out": out_kind,
            "uctype": ctype,
            "n_items": signals.get("n_items"),
            "img": signals.get("has_image"),
            "step": step["step_type"],
            "errored": step["errored"],
            "digest_len": len(step["digest"]),
            "stripped": stripped,
            "would": would,
            "task_chars": len(task),
        })

    def _forward(
        self, payload, out_path, stream_requested, debug, marker, model,
        signature=None, effective_effort=None, exact_route=False, pinned_native=False,
    ):
        """One relay attempt to the local caller edge, streamed straight back.

        Returns (status, out_kind, ctype, quota_hit, unwritten, resets_at).
        ``quota_hit`` is True only for a >=400 response whose body looks like
        exhausted usage; in that case nothing has been written to the client
        yet, so the caller can retry the same payload on another model.
        ``unwritten`` carries that response's body for the caller to relay if no
        retry follows, and is None whenever the response already reached the
        client. ``resets_at`` is the instant that refusal said the window
        reopens, when it announced one.
        """
        body = json.dumps(payload).encode("utf-8")
        relay_started = time.monotonic()
        conn = http.client.HTTPConnection(*ROUTER, timeout=900)
        status = 0
        out_kind = ""
        ctype = ""
        attempt = {"model": model, "effort": effective_effort,
                   "speed": payload.get("service_tier"), "status": None,
                   "http_status": None, "completion": None,
                   "terminal_type": None, "transport_error": None, "usage": None}
        self._attempts.append(attempt)
        markerer = None
        try:
            headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
            headers.update(native_replay_headers(payload, self.headers))
            # The selected model must receive this exact canonical replay even
            # when the parent router's global aging/windowing knobs are enabled.
            # The local caller capability authenticates this internal contract;
            # the parent consumes the marker and never forwards it upstream.
            headers["x-codex-router-canonical-replay"] = "1"
            if pinned_native:
                headers["x-codex-router-pinned-native"] = "1"
            if exact_route:
                # This request is already one hop of Jev's bounded recovery
                # plan. Disable the parent router's own cross-model failover so
                # it cannot recurse through jev/auto or duplicate candidates.
                headers["x-codex-router-exact-route"] = "1"
            conn.request(
                "POST",
                f"/_codex-router/{caller_secret()}{out_path}",
                body=body,
                headers=headers,
            )
            resp = conn.getresponse()
            status = resp.status
            attempt["http_status"] = status
            ctype = (resp.getheader("Content-Type") or "").strip()
            # The local caller edge sets NO Content-Type on SSE streams. For a
            # streaming request, a 200 response IS an SSE stream: force the
            # outgoing header, because the forwarder picks its parser from it
            # (text/event-stream → SSE relay, application/json → JSON parse).
            is_sse = status == 200 and (
                "text/event-stream" in ctype or (not ctype and stream_requested))
            out_kind = ""

            if is_sse and stream_requested:
                out_kind = "sse"
                markerer = SummaryMarker(marker, signature, commentary_only=pinned_native)
                pending = bytearray()
                stream_started = False
                client_connected = True
                transport_error = None

                def write_piece(piece):
                    nonlocal stream_started, client_connected
                    if not piece or not client_connected:
                        return client_connected
                    try:
                        if not stream_started:
                            self.send_response(status)
                            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                            self.send_header("Transfer-Encoding", "chunked")
                            self.end_headers()
                            stream_started = True
                        self.wfile.write(
                            f"{len(piece):X}\r\n".encode("ascii") + piece + b"\r\n"
                        )
                        self.wfile.flush()
                        return True
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        client_connected = False
                        return False

                try:
                    while True:
                        chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                        if not chunk:
                            break
                        if debug:
                            try:
                                # Capture only transport counters, never generated text,
                                # tool arguments or raw streams which may contain secrets.
                                append_private(
                                    os.path.join(STATE, "jev-router-debug-stream.log"),
                                    json.dumps({"model": model, "bytes": len(chunk)}) + "\n",
                                )
                            except OSError:
                                pass
                        piece = markerer.feed(chunk).encode("utf-8")
                        if piece:
                            pending.extend(piece)
                        local_failed = (model == getattr(self, "_local_executor_model", None)
                                        and markerer.terminal_type == "response.failed"
                                        and not markerer.exposed)
                        if markerer.exposed or (
                            markerer.terminal_type and not markerer.empty_completion and not local_failed
                        ):
                            connected = write_piece(bytes(pending))
                            pending.clear()
                            if not connected:
                                break
                except (OSError, http.client.HTTPException) as exc:
                    transport_error = f"{type(exc).__name__}: upstream stream interrupted"

                if not client_connected:
                    attempt["completion"] = "client_disconnected"
                    attempt["transport_error"] = "downstream_client_disconnected"
                    return status, out_kind, ctype, False, None, None

                piece = markerer.flush().encode("utf-8")
                if piece:
                    pending.extend(piece)
                if markerer.empty_completion:
                    attempt["completion"] = "empty_completion"
                if markerer.empty_completion and not stream_started:
                    status = 502
                    attempt["completion"] = "empty_completion"
                    markerer.terminal_source = "local_empty_completion"
                    markerer.terminal_error_code = "empty_completion"
                    data = b'{"error":{"code":"empty_completion","message":"model completed without output"}}'
                    return status, "json", "application/json", False, data, None
                if (model == getattr(self, "_local_executor_model", None)
                        and markerer.terminal_type == "response.failed" and not stream_started):
                    status = 502
                    attempt["completion"] = "response.failed"
                    data = b'{"error":{"message":"local executor failed before output"}}'
                    return status, "json", "application/json", False, data, None
                if markerer.terminal_type:
                    write_piece(bytes(pending))
                    pending.clear()
                elif not markerer.exposed:
                    # No user-visible output or tool call crossed the relay, so
                    # the caller can safely retry this exact canonical request.
                    status = 502
                    attempt["completion"] = "interrupted_precontent"
                    attempt["transport_error"] = transport_error or "upstream_eof"
                    data = b'{"error":{"message":"upstream stream ended before a terminal event"}}'
                    return status, "json", "application/json", False, data, None
                else:
                    write_piece(bytes(pending))
                    pending.clear()
                    attempt["transport_error"] = transport_error or "upstream_eof"
                    failure = markerer.fail_transport(
                        "upstream stream ended before a terminal event"
                    ).encode("utf-8")
                    write_piece(failure)

                if stream_started and client_connected:
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        client_connected = False
                if not client_connected:
                    attempt["completion"] = "client_disconnected"
                    attempt["transport_error"] = "downstream_client_disconnected"
            else:
                out_kind = "json"
                data = resp.read()
                out_ctype = ctype or "application/json"
                head = data[:64].lstrip()
                if status >= 400:
                    # Held back, not written: the caller decides whether another
                    # model gets this call first. The refusal also carries the
                    # instant the window reopens, which is how long the flip lasts.
                    quota = bool(status == 429 or QUOTA_RX.search(data.decode("utf-8", "replace")))
                    attempt["completion"] = "http_error"
                    return status, out_kind, ctype, quota, data, quota_reset_at(resp.headers, data)
                buffered_sse = status == 200 and head.startswith((b"event:", b"data:"))
                if status == 200:
                    checked = SummaryMarker("")
                    if buffered_sse:
                        checked.feed(data)
                        checked.flush()
                    else:
                        # A Responses-native endpoint may already have returned
                        # the final JSON object. Keep its original wire bytes.
                        try:
                            obj = json.loads(data)
                        except (ValueError, RecursionError):
                            obj = None
                        if isinstance(obj, dict) and (
                            obj.get("object") == "response" or
                            ("object" not in obj and "type" not in obj and isinstance(obj.get("output"), list))
                        ):
                            state = obj.get("status")
                            if state in ("completed", "incomplete", "failed", "canceled", "cancelled"):
                                checked.observe_terminal(f"response.{state}", obj)
                    attempt.update(terminal_source=checked.terminal_source,
                                   terminal_error_code=checked.terminal_error_code,
                                   usage=checked.usage)
                    if not buffered_sse or checked.empty_completion:
                        attempt["terminal_type"] = checked.terminal_type
                    if checked.empty_completion:
                        status = 502
                        attempt.update(completion="empty_completion", terminal_source="local_empty_completion",
                                       terminal_error_code="empty_completion")
                        failure = b'{"error":{"code":"empty_completion","message":"model completed without output"}}'
                        return status, "json", "application/json", False, failure, None
                if buffered_sse:
                    assembled = assemble_sse(data)
                    if assembled is None:
                        status = 502
                        assembled = {"error": {"message": "upstream stream ended before a terminal event"}}
                        attempt["completion"] = "interrupted_precontent"
                        attempt["transport_error"] = "upstream_eof"
                    if assembled is not None:
                        attempt["usage"] = usage_counts(assembled.get("usage"))
                        response_status = assembled.get("status")
                        if response_status in ("completed", "incomplete", "failed"):
                            attempt["terminal_type"] = f"response.{response_status}"
                        headerer = SummaryMarker("", signature)
                        for item in assembled.get("output") or []:
                            headerer._sign_message_item(item)
                        data = json.dumps(assembled).encode("utf-8")
                        out_ctype = "application/json"
                self.send_response(status)
                self.send_header("Content-Type", out_ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            return status, out_kind, ctype, False, None, None
        except (OSError, http.client.HTTPException):
            if self._response_started:
                attempt["completion"] = "transport_failed"
                attempt["transport_error"] = "upstream_transport_unavailable"
                return status or 502, out_kind or "sse", ctype, False, None, None
            status = 502
            data = b'{"error":{"message":"upstream transport unavailable"}}'
            attempt["completion"] = "transport_unavailable"
            attempt["transport_error"] = "upstream_transport_unavailable"
            return status, "json", "application/json", False, data, None
        finally:
            attempt["status"] = status
            attempt["latency_ms"] = round((time.monotonic() - relay_started) * 1000)
            if markerer is not None:
                if pinned_native:
                    attempt["route_announced"] = markerer.signature_shown
                attempt["output_exposed"] = markerer.exposed
                attempt["preterminal_actionable"] = markerer.actionable
                attempt["usage"] = markerer.usage
                attempt["terminal_type"] = markerer.terminal_type
                attempt["terminal_source"] = markerer.terminal_source
                attempt["terminal_error_code"] = markerer.terminal_error_code
                attempt["transport_error"] = (
                    attempt["transport_error"] or markerer.transport_error
                )
            if attempt["completion"] is None:
                attempt["completion"] = attempt["terminal_type"] or "no_terminal"
            conn.close()


def main():
    # Fail before binding when a requested local profile is malformed.
    config = decision_config()
    server = LocalServer(LISTEN, Handler)
    protect_logs([LOG_PATH, os.path.join(STATE, "jev-router-debug.jsonl"),
                  os.path.join(STATE, "jev-router-debug-stream.log")])
    warn_if_key_missing()
    print(f"[jev-router] ready on {LISTEN[0]}:{LISTEN[1]}; "
          f"decision_provider={config['provider']}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
