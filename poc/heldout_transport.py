"""Run each experimental Auto workflow in a fresh instance of the real adapter."""
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
import tempfile
import time

from heldout_swe import CheckError, private_dir, private_json, require

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from local_runtime import STATE
from jev_server import usage_counts
from adaptive_effort import load_profile, SETTINGS

SOL, ASTRA = "gpt-6.2-sol", "gpt-6.3-astra"
BOUNDS = {"astra": {"min": "low", "max": "max"}, "sol": {"min": "low", "max": "max"}}
ARMS = {"auto": ("auto", "high"), "astra": (ASTRA, "high"), "sol": (SOL, "high")}


def adaptive_profile(state):
    profile = load_profile(state)
    require(profile and len(profile.permitted) > 1, "configure an adjustable adaptive profile first")
    return json.loads(json.dumps(profile.public()))


def comparison_arms(profile):
    if profile is None:
        return ARMS
    ceiling = profile["permitted"][-1]
    return {"auto": ("adaptive", ceiling), "fixed": (profile["model"], ceiling)}


def serve(state, gateway_state, gateway_port):
    # This child was launched with its own state and policy before Python imported them.
    import jev_server as jev
    require(Path(STATE) == state and jev.CLEF_MODELS == (SOL, ASTRA), "wrong experimental policy")
    jev.ROUTER = ("127.0.0.1", gateway_port)
    jev.CALLER_SECRET_PATH = str(gateway_state / "caller-secret")
    private_json(state / "startup.json", "configuration")
    jev.decision_config()
    adaptive = load_profile(state)
    permitted = (adaptive.model,) if adaptive else (SOL, ASTRA)

    class ExperimentalHandler(jev.Handler):
        def _forward(self, payload, out_path, stream_requested, debug, marker, model,
                     signature=None, effective_effort=None, exact_route=False, **options):
            require(model in permitted, "executor outside the frozen comparison")
            return super()._forward(payload, out_path, stream_requested, debug, marker, model,
                                    signature, effective_effort, exact_route=True, **options)

    private_json(state / "startup.json", "binding loopback")
    with jev.LocalServer(("127.0.0.1", 0), ExperimentalHandler) as server:
        private_json(state / "startup.json", server.server_port)
        server.serve_forever()


def classifier_environment():
    plist = Path.home() / "Library/LaunchAgents/com.thibaultsaintjean.jev-router.plist"
    return plistlib.loads(plist.read_bytes())["EnvironmentVariables"] if plist.exists() else os.environ


@contextmanager
def endpoint(arm, gateway_state, *, gateway_port=4202, classifier_env=None, expected_classifier=None,
             profile=None):
    if profile:
        require(adaptive_profile(gateway_state) == profile, "adaptive catalog or bounds changed since freeze")
    if arm != "auto":
        secret = (gateway_state / "caller-secret").read_text().strip()
        yield gateway_port, "/_codex-router/" + secret + "/v1/responses", {}, None
        return
    if classifier_env is None:
        classifier_env = classifier_environment()
    require(not expected_classifier or classifier_env.get("CLEF_MODEL") == expected_classifier, "classifier differs from freeze")
    with tempfile.TemporaryDirectory(prefix="clef-heldout-") as scratch:
        state = Path(scratch).resolve()
        credential = private_dir(state / "generic-provider-credentials") / "jev.key"
        token = secrets.token_hex(32)
        credential.write_text(token)
        credential.chmod(0o600)
        (state / "clef-effort-bounds.json").write_text(json.dumps(BOUNDS))
        if profile:
            native = load_profile(gateway_state).native
            private_json(state / "native-models.json", {"models": [native]})
            private_json(state / SETTINGS, {"model": profile["model"], "min": profile["permitted"][0],
                                            "max": profile["permitted"][-1]})
            require(adaptive_profile(state) == profile, "isolated profile differs from freeze")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLEF_", "JEV_"))}
        for key in ("CLEF_ENDPOINT", "CLEF_MODEL", "CLEF_API_KEY_FILE", "JEV_DECISION_TIMEOUT"):
            if key in classifier_env:
                env[key] = classifier_env[key]
        env.update(MODEL_ROUTER_STATE_DIR=str(state), JEV_DECISION_PROVIDER="clef",
                   CLEF_SOL_MODEL=SOL, JEV_BASELINE_MODEL=SOL, PYTHONDONTWRITEBYTECODE="1",
                   JEV_FALLBACK_STANDARD=SOL, JEV_FALLBACK_FRONTIER=ASTRA, CLEF_AUTO_POLICY="compact")
        process = subprocess.Popen([sys.executable, __file__, str(state), str(gateway_state), str(gateway_port)],
                                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        try:
            # The child atomically replaces this file in its unique private directory.
            # Keep subprocess output private and bound the entire readiness handshake.
            startup = state / "startup.json"
            deadline = time.monotonic() + 10
            while True:
                stage = json.loads(startup.read_text()) if startup.exists() else "initialization"
                require(process.poll() is None, f"experimental adapter exited during {stage}")
                if isinstance(stage, int) and 0 < stage < 65536:
                    break
                require(time.monotonic() < deadline, f"experimental adapter startup timed out during {stage}")
                time.sleep(0.025)
            yield stage, "/v1/responses", {"Authorization": "Bearer " + token}, state / "jev-router-live.jsonl"
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def check_endpoints(gateway_state, classifier, profile=None):
    fixed = [profile["model"]] if profile else [SOL, ASTRA]
    with endpoint("fixed", gateway_state, profile=profile) as (port, path, headers, _):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", path.removesuffix("/responses") + "/models", headers=headers)
            reply = conn.getresponse()
            require(reply.status == 200, "native catalog unavailable")
            models = {entry["id"] for entry in json.load(reply)["data"]}
        finally:
            conn.close()
    require(set(fixed) <= models, "fixed model missing from native catalog")
    with endpoint("auto", gateway_state, expected_classifier=classifier, profile=profile) as (port, _, _, _):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/health")
            health = json.load(conn.getresponse())
        finally:
            conn.close()
    require(health.get("ok") and health.get("decision_provider") == "clef" and health.get("decision_configured")
            and health.get("allowed_execution_models") == [SOL, ASTRA] and health.get("effort_bounds") == BOUNDS
            and health.get("decision_model") == classifier, "experimental adapter differs from manifest")
    require(health.get("adaptive_effort") == profile, "adaptive profile differs from freeze")
    return {"fixed_models": fixed, "classifier": classifier,
            "policy": profile["policy"] if profile else health["policy_version"]}


def read_stream(response, deadline=None):
    done, models, efforts = {}, set(), set()
    terminal = None
    size = 0
    while True:
        if deadline is not None and response.fp is None:
            break
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("response deadline expired")
            response.fp.raw._sock.settimeout(remaining)
        line = response.readline(8 * 1024 * 1024 + 1)
        if not line:
            break
        require(len(line) <= 8 * 1024 * 1024, "response event exceeded size budget")
        size += len(line)
        require(size <= 32 * 1024 * 1024, "response exceeded size budget")
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        event = json.loads(line[5:])
        kind, data = event.get("type"), event.get("response") or {}
        if kind in ("response.failed", "response.incomplete", "response.cancelled", "error"):
            raise CheckError("upstream response did not complete")
        if kind in ("response.created", "response.completed"):
            if data.get("model"):
                models.add(data["model"])
            effort = (data.get("reasoning") or {}).get("effort")
            if effort:
                efforts.add(effort)
        if kind == "response.output_item.done":
            done[event["output_index"]] = event["item"]
        if kind == "response.completed":
            require(terminal is None and data.get("status") == "completed", "invalid terminal response")
            terminal = data
    require(terminal is not None and len(models) == 1, "missing or inconsistent terminal model")
    items = terminal.get("output") or [done[i] for i in sorted(done)]
    return items, {"model": models.pop(), "wire_efforts": sorted(efforts), "usage": usage_counts(terminal.get("usage"))}


def decision_receipt(path, offset, cache_key):
    scope = hashlib.sha256(("prompt:" + cache_key).encode()).hexdigest()[:16]
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if path.exists():
            with path.open("rb") as log:
                log.seek(offset if path.stat().st_size >= offset else 0)
                for line in log:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("cache_scope") == scope:
                        return row
        time.sleep(.03)
    raise CheckError("no correlated Auto decision")


def request(target, payload, cache_key, arm, timeout, profile=None):
    port, path, headers, log = target
    model, effort = comparison_arms(profile)[arm]
    offset = log.stat().st_size if log and log.exists() else 0
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    body = {**payload, "model": model, "reasoning": {"effort": effort}, "stream": True,
            "store": False, "prompt_cache_key": cache_key}
    headers = {**headers, "Content-Type": "application/json", "x-codex-router-exact-route": "1",
               "x-codex-router-canonical-replay": "1"}
    if profile and not log:
        headers["x-codex-router-pinned-native"] = "1"
    started = time.monotonic()
    try:
        conn.request("POST", path, json.dumps(body), headers)
        response = conn.getresponse()
        require(response.status == 200, "gateway HTTP " + str(response.status))
        items, receipt = read_stream(response, started + timeout)
    finally:
        conn.close()
    receipt["seconds"] = time.monotonic() - started
    if log:
        route = decision_receipt(log, offset, cache_key)
        attempts = route.get("attempts") or []
        if profile:
            allowed = profile["permitted"]
            valid = (route.get("profile_revision") == profile["revision"] and route.get("effort_cap") == effort
                     and route.get("model") == profile["model"] and route.get("gate") != "shadow")
        else:
            allowed = ("low", "medium", "high")
            valid = (route.get("model") in (SOL, ASTRA) and route.get("effort_bounds") == BOUNDS
                     and route.get("sol_effort_cap") == effort)
        require(valid and route.get("decision_source") in ("clef", "lease") and route.get("outcome_status") == 200
                and route.get("completion_status") == "response.completed" and len(attempts) == 1
                and route.get("model") == attempts[0].get("model") == receipt["model"]
                and route.get("effort") == attempts[0].get("effort"),
                "unverified Auto decision, retry or fallback")
        require(route["effort"] in allowed, "Auto effort outside the frozen bounds")
        receipt.update({k: route.get(k) for k in ("effort", "decision_source", "decision_ms", "effort_transport")})
        receipt["classifier_usage"] = usage_counts(route.get("decision_usage"))
    else:
        require(receipt["model"] == model and receipt["wire_efforts"] == [effort], "fixed model or effort mismatch")
        receipt["effort"] = effort
    return items, receipt


if __name__ == "__main__":
    serve(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
