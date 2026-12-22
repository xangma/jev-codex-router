"""Clef provider isolation and real loopback decision/routing workflows."""
import hashlib
import json
import os
import socket
import secrets
import subprocess
import time
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlunsplit
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jev_server as jev
import test_per_call_routing as routing


def clef_env(key_file="/not/read/in/config", endpoint="http://127.0.0.1:8082/v1/systemone"):
    return {"JEV_DECISION_PROVIDER": "clef", "CLEF_ENDPOINT": endpoint,
            "CLEF_MODEL": "clef-flash", "CLEF_API_KEY_FILE": key_file,
            "JEV_DECISION_TIMEOUT": "30", "JEV_BASELINE_MODEL": jev.SOL}


def clef_answer(model, effort, lease="one_call"):
    name = {jev.ASTRA: "astra", jev.SOL: "sol"}[model]
    return {"model": "clef-test", "answers": {
        "route": {"choice": f"{name}_{effort}", "confidence": 0.3},
        "lease": {"choice": lease, "confidence": 0.3}},
        "usage": {"input_tokens": 100, "output_tokens": 5}}


def effective_effort(payload):
    effort = (payload.get("reasoning") or {}).get("effort")
    for item in payload.get("input", []):
        if (isinstance(item, dict) and item.get("type") == "configuration_update"
                and isinstance(item.get("reasoning"), dict) and "effort" in item["reasoning"]):
            effort = item["reasoning"]["effort"]
    return effort


class DecisionConfiguration(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(jev, "STATE", tmp))
        self.enterContext(mock.patch.dict(os.environ, {"CLEF_EFFORT_BOUNDS_FILE": os.path.join(tmp, "bounds.json")}))

    def test_default_profile_preserves_jev_and_astra(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(jev, "call_jev", return_value={"answers": {}}) as hosted:
            config = jev.decision_config()
            self.assertEqual(config, {"provider": "jev", "endpoint": jev.API,
                                     "model": jev.MODEL, "timeout": 4.0, "baseline": jev.ASTRA})
            jev.call_jev_routed("hosted-fixture", "state", timeout=15)
            hosted.assert_called_once_with("hosted-fixture", "state", None, timeout=15)

    def test_rejects_malformed_local_configuration_before_loading_credentials(self):
        cases = [
            {"JEV_DECISION_PROVIDER": "unknown"}, {"CLEF_ENDPOINT": ""},
            {"CLEF_ENDPOINT": "https://example.com/v1/systemone"},
            {"CLEF_ENDPOINT": "http://localhost/v1/systemone"},
            {"CLEF_ENDPOINT": "http://0.0.0.0/v1/systemone"},
            {"CLEF_ENDPOINT": "file://127.0.0.1/v1/systemone"},
            {"CLEF_ENDPOINT": "http://127.0.0.1/v1/chat/completions"},
            {"CLEF_ENDPOINT": urlunsplit(("http", f"private:{secrets.token_hex()}@127.0.0.1", "/v1/systemone", "", ""))},
            {"CLEF_ENDPOINT": "http://127.0.0.1:99999/v1/systemone"},
            {"CLEF_ENDPOINT": "http://127.0.0.1:0/v1/systemone"},
            {"CLEF_ENDPOINT": "http://127.0.0.1/v1/systemone?key=private"},
            {"CLEF_ENDPOINT": "http://127.0.0.1/v1/systemone#private"},
            {"CLEF_MODEL": ""}, {"CLEF_API_KEY_FILE": ""},
            {"JEV_DECISION_TIMEOUT": "nan"}, {"JEV_DECISION_TIMEOUT": "inf"},
            {"JEV_DECISION_TIMEOUT": "-1"}, {"JEV_DECISION_TIMEOUT": "0"},
            {"JEV_DECISION_TIMEOUT": "bad"}, {"JEV_BASELINE_MODEL": "external/model"},
        ]
        for override in cases:
            with self.subTest(override=override), \
                 mock.patch.dict(os.environ, {**clef_env(), **override}, clear=True), \
                 mock.patch.object(jev, "load_key") as hosted_key, \
                 mock.patch.object(jev, "load_clef_key") as local_key, \
                 mock.patch.object(jev.urllib.request, "build_opener") as opener:
                with self.assertRaises(ValueError) as error:
                    jev.call_jev_routed("hosted-fixture", "state")
                self.assertNotIn("private", str(error.exception))
                hosted_key.assert_not_called()
                local_key.assert_not_called()
                opener.assert_not_called()

    def test_accepts_ipv6_loopback_and_alias_baseline(self):
        env = {**clef_env(endpoint="http://[::1]:8082/v1/systemone"), "JEV_BASELINE_MODEL": "sol"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(jev.decision_config()["baseline"], jev.SOL)

    def test_clef_honors_explicit_astra_baseline_and_new_two_choice_answers(self):
        with mock.patch.dict(os.environ, {**clef_env(), "JEV_BASELINE_MODEL": jev.ASTRA}, clear=True):
            self.assertEqual(jev.decision_config()["baseline"], jev.ASTRA)
        answers = routing.answer(jev.SOL, "high")["answers"]
        answers.pop("astra_policy")
        answers["model"]["probabilities"] = {"astra": 0.1, "sol": 0.9}
        self.assertEqual(jev.provider_decision(answers, "clef")["model"], jev.SOL)
        old = routing.answer(jev.SOL, "high", astra_required=True)["answers"]
        self.assertEqual(jev.provider_decision(old, "clef")["model"], jev.ASTRA)
        self.assertEqual(jev.provider_decision(old, "jev")["model"], jev.ASTRA)

    def test_installed_baselines_follow_current_tiers_and_clef_ceiling(self):
        for provider in ("jev", "clef"):
            for old, current in (("gpt-6-sol", jev.SOL), ("gpt-6.1-sol", jev.SOL),
                                 ("gpt-6-astra", jev.ASTRA), ("gpt-6.2-astra", jev.ASTRA),
                                 ("gpt-6-luna", jev.SOL)):
                env = {**clef_env(), "JEV_DECISION_PROVIDER": provider, "JEV_BASELINE_MODEL": old}
                with self.subTest(provider=provider, old=old), mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(jev.decision_config()["baseline"], current)
                    self.assertIn(old, jev.NATIVE_MODELS)

    def test_normalized_clef_profile_keeps_its_selected_generation(self):
        env = {**os.environ, **clef_env(), "JEV_DECISION_PROVIDER": " Clef ", "CLEF_SOL_MODEL": "gpt-6.1-sol"}
        observed = subprocess.check_output(
            [sys.executable, "-Bc", "import jev_server as j; print(j.decision_config()['baseline'], j.POLICY_VERSION)"],
            cwd=Path(jev.__file__).parent, env=env, text=True,
        )
        self.assertEqual(observed.strip(), "gpt-6.1-sol split-v19-clef-gpt-6.1-sol-astra63")

    def test_joint_options_include_both_models_up_to_cap(self):
        for mode, profile in jev.CLEF_MODES.items():
            for cap in jev.EFFORTS:
                question = jev.clef_questions(mode, cap)["route"]
                expected = {f"{name}_{effort}" for name in ("sol", "astra")
                            for effort in jev.EFFORTS[:jev.EFFORTS.index(cap) + 1]}
                self.assertEqual(set(question["criteria"]), expected)
                self.assertIn(profile["preference"], question["instructions"])
                for model in jev.CLEF_MODELS:
                    for effort in jev.EFFORTS:
                        with self.subTest(mode=mode, cap=cap, model=model, effort=effort):
                            answers = clef_answer(model, effort)["answers"]
                            if jev.EFFORTS.index(effort) > jev.EFFORTS.index(cap):
                                with self.assertRaises(ValueError):
                                    jev.provider_decision(answers, "clef", mode, cap)
                            else:
                                decision = jev.provider_decision(answers, "clef", mode, cap)
                                self.assertEqual((decision["model"], decision["effort"]), (model, effort))
                            legacy = routing.answer(model, effort)["answers"]
                            self.assertEqual(jev.provider_decision(legacy, "jev")["effort"], effort)
        self.assertNotEqual(jev.clef_questions("auto-cheap"), jev.clef_questions("auto-deep"))

    def test_joint_distribution_is_validated_without_marginal_argmax_assumptions(self):
        bounds = {"astra": {"min": "low", "max": "max"}, "sol": {"min": "low", "max": "max"}}
        answers = clef_answer(jev.ASTRA, "low")["answers"]
        choices = jev.clef_questions(sol_cap="medium", bounds=bounds)["route"]["criteria"]
        probabilities = {choice: 0 for choice in choices}
        probabilities.update(astra_low=0.4, sol_low=0.3, sol_medium=0.3)
        answers["route"]["probabilities"] = probabilities
        decision = jev.provider_decision(answers, "clef", sol_cap="medium", bounds=bounds)
        self.assertEqual((decision["model"], decision["effort"]), (jev.ASTRA, "low"))
        self.assertEqual(decision["chosen_probability"], 0.4)
        self.assertEqual(decision["probabilities"]["model"]["sol"], 0.6)
        for invalid in ({**probabilities, "sol_max": 0}, {**probabilities, "astra_low": float("nan")},
                        {**probabilities, "astra_low": 0.2, "sol_low": 0.5}):
            answers["route"]["probabilities"] = invalid
            with self.assertRaises(ValueError):
                jev.provider_decision(answers, "clef", sol_cap="medium", bounds=bounds)

    def test_picker_defaults_and_historical_routes_cap_both_models(self):
        for mode, default in jev.CLEF_DEFAULT_CAPS.items():
            self.assertEqual(jev.clef_sol_cap({}, mode), default)
            for cap in jev.EFFORTS:
                self.assertEqual(jev.clef_sol_cap({"reasoning": {"effort": cap}}, mode), cap)
                for model in jev.TIERS:
                    decision = jev.provider_decision(routing.answer(model, "max")["answers"], "clef", mode, cap)
                    self.assertEqual(decision["model"], model)
                    self.assertEqual(decision["effort"], cap)

    def test_clef_key_is_explicit_protected_and_never_discovers_hosted_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "clef.key")
            path.write_text("local-fixture\n")
            path.chmod(0o600)
            env = {**clef_env(str(path)), "JEV_API_KEY": "hosted-fixture",
                   "TYPESAFE_API_KEY": "hosted-fixture", "JEV_API_KEY_FILE": str(path)}
            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(jev, "load_key") as hosted:
                self.assertEqual(jev.load_decision_key(), "local-fixture")
                path.chmod(0o644)
                self.assertEqual(jev.load_decision_key(), "")
                path.chmod(0o600)
                link = Path(tmp, "link")
                link.symlink_to(path)
                with mock.patch.dict(os.environ, {"CLEF_API_KEY_FILE": str(link)}):
                    self.assertEqual(jev.load_decision_key(), "")
                path.unlink()
                self.assertEqual(jev.load_decision_key(), "")
                hosted.assert_not_called()

    def test_local_timeout_overrides_ask_timeout_without_proxy_or_redirect_handlers(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"answers":{}}'
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.dict(os.environ, clef_env(), clear=True), \
             mock.patch.object(jev, "load_clef_key", return_value="local-fixture"), \
             mock.patch.object(jev, "model_version", return_value=(1,)), \
             mock.patch.object(jev.urllib.request, "build_opener", return_value=opener) as build:
            jev.call_jev_routed("hosted-fixture", "state", timeout=15)
        self.assertGreater(opener.open.call_args.kwargs["timeout"], 29)
        self.assertLessEqual(opener.open.call_args.kwargs["timeout"], 30)
        self.assertEqual(build.call_args.args[0].proxies, {})
        self.assertIsInstance(build.call_args.args[1], jev._NoDecisionRedirect)


class DecisionEndpoint(BaseHTTPRequestHandler):
    requests = []
    answer = None
    status = 200
    redirect = None
    before_answer = None

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append((self.path, dict(self.headers), body))
        if type(self).before_answer is not None:
            type(self).before_answer()
        data = json.dumps(type(self).answer).encode()
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if type(self).redirect:
            self.send_header("Location", type(self).redirect)
        self.end_headers()
        self.wfile.write(data)


class ClefLoopback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        for handler in (DecisionEndpoint, routing.Edge, jev.Handler):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
        cls.provider, cls.edge, cls.router = cls.servers

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(jev, "CLEF_CACHE", jev.DecisionCache()))
        key = Path(tmp, "clef.key")
        key.write_text("local-fixture\n")
        key.chmod(0o600)
        endpoint = f"http://127.0.0.1:{self.provider.server_address[1]}/v1/systemone"
        # These fixtures exercise the original joint schema and rollback path.
        self.enterContext(mock.patch.dict(os.environ, {**clef_env(str(key), endpoint),
                                                       "CLEF_AUTO_POLICY": "classic"}, clear=True))
        self.hosted = self.enterContext(mock.patch.object(jev, "call_jev"))
        self.hosted_key = self.enterContext(mock.patch.object(jev, "load_key"))
        self.enterContext(mock.patch.object(jev, "local_secret", return_value="caller-fixture"))
        self.enterContext(mock.patch.object(jev, "caller_secret", return_value="edge-fixture"))
        self.enterContext(mock.patch.object(jev, "ROUTER", self.edge.server_address))
        self.enterContext(mock.patch.object(jev, "native_dry", return_value=None))
        self.enterContext(mock.patch.object(jev, "STATE", tmp))
        for name in ("OFF_PATH", "SHADOW_PATH", "DEBUG_PATH", "HIDE_SIGNATURE_PATH",
                     "LOG_PATH", "DRY_STATE_PATH", "DRY_MANUAL_PATH"):
            self.enterContext(mock.patch.object(jev, name, os.path.join(tmp, name)))
        self.records = []
        self.logged = threading.Event()

        def record(entry):
            self.records.append(entry)
            self.logged.set()

        self.enterContext(mock.patch.object(jev, "log_line", side_effect=record))
        with jev._cache_affinity_lock:
            jev._cache_affinity.clear()
        with jev._route_lease_lock:
            jev._route_leases.clear()
            jev._route_failures.clear()
        DecisionEndpoint.requests = []
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "medium")
        DecisionEndpoint.status = 200
        DecisionEndpoint.redirect = None
        DecisionEndpoint.before_answer = None
        routing.Edge.payloads = []
        routing.Edge.headers_seen = []

    def tearDown(self):
        self.hosted.assert_not_called()
        self.hosted_key.assert_not_called()

    def request(self, path="/v1/responses", body=None, authorization="Bearer caller-fixture"):
        if body is None and path == "/v1/responses":
            body = routing.payload_for([routing.message("user", "Explain this simple supplied fact.")])
        headers = {"Content-Type": "application/json"}
        if authorization:
            headers["Authorization"] = authorization
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.router.server_address[1]}{path}",
            data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()

    def route(self, body=None):
        self.logged.clear()
        status, _ = self.request(body=body)
        self.assertEqual(status, 200)
        self.assertTrue(self.logged.wait(3))
        return self.records[-1]

    def through_gateway(self, model, effort, *, replay=None):
        repo = Path(__file__).resolve().parents[1]
        state = Path(jev.STATE)
        codex = state / "codex"
        codex.mkdir()
        caller = "fixture-caller-with-enough-length-for-the-gateway"
        access = "fixture-native-access"
        (codex / "auth.json").write_text(json.dumps({"tokens": {
            "access_token": access, "account_id": "fixture-account"}}))
        (state / "generic-providers.json").write_text(json.dumps({"version": 1, "providers": [{
            "id": "jev", "displayName": "Jev", "adapter": "openai-responses", "allowPrivate": True,
            "enabled": True, "headers": {}, "baseUrl": f"http://127.0.0.1:{self.router.server_port}/v1",
        }]}))
        credentials = state / "generic-provider-credentials"
        credentials.mkdir(mode=0o700)
        key = credentials / "jev.key"
        key.write_text("caller-fixture")
        key.chmod(0o600)
        env = {**os.environ, "HOME": str(codex), "CODEX_HOME": str(codex),
               "MODEL_ROUTER_STATE_DIR": str(state), "CODEX_ROUTER_NO_DISCOVERY": "1",
               "CODEX_ROUTER_CALLER_KEY": caller,
               "CODEX_ROUTER_INTERNAL_KEY": "fixture-internal-service-key-for-local-tests",
               "CODEX_NATIVE_BASE_URL": f"http://127.0.0.1:{self.edge.server_port}/backend-api/codex"}
        self.assertIsNotNone(routing.NODE, "the embedded gateway requires Node")
        for argv in (["server/configure-model.mjs"], ["server/configure-auth.mjs"],
                     ["router/src/chatgpt-session.mjs", "enable", "--json"]):
            subprocess.run([routing.NODE, *argv], cwd=repo, env=env, check=True, capture_output=True, timeout=15)

        def start(script, port_key):
            with socket.socket() as port_socket:
                port_socket.bind(("127.0.0.1", 0))
                port = port_socket.getsockname()[1]
            child = subprocess.Popen([routing.NODE, f"router/src/{script}.mjs"], cwd=repo,
                                     env={**env, port_key: str(port)}, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            def stop():
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            self.addCleanup(stop)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                self.assertIsNone(child.poll(), f"{script} exited during startup")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        return port
                except OSError:
                    time.sleep(0.05)
            self.fail(f"{script} did not listen on loopback")

        api = start("api-forwarder", "CODEX_ROUTER_API_PORT")
        env["CODEX_ROUTER_API_BASE_URL"] = f"http://127.0.0.1:{api}/v1"
        gateway = start("router", "CODEX_ROUTER_PORT")
        self.enterContext(mock.patch.object(jev, "ROUTER", ("127.0.0.1", gateway)))
        self.enterContext(mock.patch.object(jev, "caller_secret", return_value=caller))
        (state / "tool-result-aging.json").write_text(json.dumps(
            {"version": 1, "enabled": True, "nativeEnabled": True}))
        previous = [{"type": "function_call", "call_id": f"call-{n}", "name": "exec_command",
                     "arguments": "{}"} for n in range(6)]
        history = [routing.message("user", "Inspect these files.")]
        for n, call in enumerate(previous):
            history.extend([call, {"type": "function_call_output", "call_id": call["call_id"],
                                   "output": "file contents " * 4000 if n == 0 else "OK"}])
        history.append(routing.message("user", "Repeat the supplied text."))
        body = {"model": model, "stream": True, "prompt_cache_key": "gateway-fixture",
                "tools": [{"type": "function", "name": "exec_command",
                           "parameters": {"type": "object", "properties": {}}}],
                "input": history}
        def send(items):
            self.logged.clear()
            request = urllib.request.Request(
                f"http://127.0.0.1:{gateway}/_codex-router/{caller}/v1/responses",
                data=json.dumps(dict(body, input=items)).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=15) as response:
                events = [json.loads(line[5:]) for line in response if line.startswith(b"data: {")]
            completed = [event["response"] for event in events if event.get("type") == "response.completed"]
            self.assertEqual(len(completed), 1)
            self.assertIn("OK", completed[0]["output"][0]["content"][0]["text"])
            self.assertTrue(self.logged.wait(3))
            return self.records[-1]

        send(history)
        self.assertEqual(len(DecisionEndpoint.requests), 1)
        self.assertEqual(len(routing.Edge.payloads), 1)
        headers = {key.lower(): value for key, value in routing.Edge.headers_seen[0].items()}
        self.assertEqual(headers.get("authorization"), f"Bearer {access}")
        self.assertNotIn("x-codex-router-canonical-replay", headers)
        self.assertNotIn("x-codex-router-exact-route", headers)
        self.assertNotIn("x-codex-router-pinned-native", headers)
        native = routing.Edge.payloads[0]
        self.assertEqual(native["model"], jev.ASTRA)
        self.assertEqual(effective_effort(native), effort)
        self.assertEqual(native["prompt_cache_key"], body["prompt_cache_key"])
        self.assertIn(history[-1], native["input"])
        self.assertEqual(self.records[-1]["outcome_status"], 200)
        if replay:
            replay(history.copy(), send)
        return history, native


class ClefRoutingWorkflow(ClefLoopback):
    def test_auto_through_gateway_and_forwarder_with_discovery_disabled(self):
        state = Path(jev.STATE)
        history, native = self.through_gateway("jev/auto", "medium")
        original = history[2]["output"].encode()
        digest = hashlib.sha256(original).hexdigest()
        archive = state / "tool-output" / (digest + ".txt")
        self.assertTrue(archive.is_file(), "Clef must receive and archive the original tool result")
        self.assertEqual(archive.read_bytes(), original)
        outputs = [item["output"] for item in native["input"] if item.get("type") == "function_call_output"]
        self.assertIn(str(archive), outputs[0])
        self.assertEqual(outputs[1:], ["OK"] * 5)

    def write_bounds(self, astra_min="low", astra_max="max", sol_min="low", sol_max="max"):
        bounds = {"astra": {"min": astra_min, "max": astra_max}, "sol": {"min": sol_min, "max": sol_max}}
        Path(jev.STATE, "clef-effort-bounds.json").write_text(json.dumps(bounds))
        return bounds

    def test_local_duplicate_decision_reuses_result_and_changed_state_is_fresh(self):
        self.enterContext(mock.patch.object(jev, "model_version", return_value=(1,)))
        body = {"state": {"task": "Synthetic duplicate decision"}, "questions": jev.clef_questions()}
        first_status, first_raw = self.request(path="/ask", body=body)
        second_status, second_raw = self.request(path="/ask", body=body)
        first, second = json.loads(first_raw), json.loads(second_raw)
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual(len(DecisionEndpoint.requests), 1)
        self.assertEqual(first["answers"], second["answers"])
        self.assertFalse(first["decision_cache"]["hit"])
        self.assertTrue(second["decision_cache"]["hit"])
        self.assertEqual(second["usage"]["input_tokens"], 0)
        self.assertEqual(second["decision_cache"]["saved_input_tokens"], 100)
        body["state"]["task"] = "Changed decision"
        self.assertEqual(self.request(path="/ask", body=body)[0], 200)
        self.assertEqual(len(DecisionEndpoint.requests), 2)

    def test_required_provider_mismatch_does_not_forward_private_state(self):
        body = {"state": "private fixture", "questions": jev.clef_questions(),
                "required_decision_provider": "jev"}
        status, raw = self.request(path="/ask", body=body)
        self.assertEqual(status, 409)
        self.assertEqual(DecisionEndpoint.requests, [])
        self.assertNotIn("private fixture", raw.decode())

    def enable_compact(self, lease="tool_chain"):
        os.environ.pop("CLEF_AUTO_POLICY")
        DecisionEndpoint.answer = {"answers": {k: {"choice": v} for k, v in {
            "model": "sol", "effort": "high", "lease": lease}.items()}}

    def test_compact_preserves_exact_replies_history_and_nonblocking_shadow(self):
        self.enable_compact()
        items = [routing.message("user", "What was the exact status? Reply in JSON only.")]
        payload = routing.payload_for(items, reasoning={"effort": "xhigh"})
        reply = '{"status":"ok"}'
        completed = routing.COMPLETED.replace(b'"OK"', json.dumps(reply).encode())
        with mock.patch.object(routing, "COMPLETED", completed), \
                mock.patch("clef_text_shadow.observe", side_effect=OSError) as observer:
            status, wire = self.request(body=payload)
            self.assertTrue(self.logged.wait(3))
        self.assertEqual(status, 200)
        terminal, = [json.loads(line[6:]) for line in wire.splitlines()
                     if line.startswith(b"data: ") and b'"response.completed"' in line]
        self.assertEqual(terminal["response"]["output"][0]["content"][0]["text"], reply)
        self.assertEqual(self.records[-1]["clef_profile"], jev.clef_compact.PROFILE)
        self.assertEqual(self.records[-1]["decision_source"], "clef")
        self.assertEqual((self.records[-1]["model"], self.records[-1]["effort"]), (jev.SOL, "high"))
        self.assertEqual(len(DecisionEndpoint.requests), 1)
        body = DecisionEndpoint.requests[-1][2]
        self.assertNotIn("route_statistics", json.dumps(body))
        self.assertEqual(set(body["questions"]), {"model", "effort", "lease"})
        self.assertEqual(routing.Edge.payloads[-1]["input"][-1], items[-1])
        observer.assert_called_once()
        _, request, reference, _ = observer.call_args.args
        self.assertEqual(request["state"], body["state"])
        self.assertEqual(request["questions"], body["questions"])
        self.assertEqual(reference["answers"]["effort"]["choice"], "high")
        self.assertNotIn("answers", request)

    def test_compact_fixed_astra_is_the_only_route_below_sol_floor(self):
        self.enable_compact()
        bounds = Path(jev.STATE) / "clef-effort-bounds.json"
        bounds.write_text(json.dumps({"astra": {"min": "medium", "max": "medium"}, "sol": {"min": "high"}}))
        DecisionEndpoint.answer = {"answers": {"lease": {"choice": "one_call"}}}
        record = self.route()
        self.assertEqual(record["decision_source"], "clef")
        self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "medium"))
        self.assertEqual(set(DecisionEndpoint.requests[-1][2]["questions"]), {"lease"})

    def test_compact_reuses_clean_continuations_but_rechecks_history_tools_and_turns(self):
        self.enable_compact()
        items = [routing.message("assistant", "Initial context"), routing.message("user", "Check the files.")]

        def send():
            return self.route(routing.payload_for(items, reasoning={"effort": "xhigh"}))

        self.assertEqual(send()["decision_source"], "clef")
        for i in range(3):
            items.extend([routing.tool_call(str(i)), routing.tool_step(str(i), "Process exited with code 0")])
            self.assertTrue(send()["lease_hit"])
        self.assertEqual(len(DecisionEndpoint.requests), 1)
        items[0] = routing.message("assistant", "Changed earlier context")
        items.extend([routing.tool_call("4"), routing.tool_step("4", "OK")])
        self.assertFalse(send()["lease_hit"])
        items.extend([routing.tool_call("5", "different"), routing.tool_step("5", "OK")])
        self.assertFalse(send()["lease_hit"])
        items.append(routing.message("user", "Now review the recovery plan."))
        self.assertFalse(send()["lease_hit"])
        items.extend([dict(routing.tool_call("6"), arguments=json.dumps({"cmd": "python -m unittest"})),
                      routing.tool_step("6", json.dumps({"exit_code": 1, "output": "FAILED (failures=1)"}))])
        self.assertFalse(send()["lease_hit"])
        state = DecisionEndpoint.requests[-1][2]["state"]
        self.assertEqual(state["effort_policy"]["feedback"]["recent_verification"]["outcome"], "fail")
        self.assertNotIn("route_statistics", json.dumps(state))

    def test_invalid_compact_distribution_cannot_poison_the_next_decision(self):
        self.enable_compact(lease="one_call")
        self.enterContext(mock.patch.object(jev, "model_version", return_value=(1,)))
        data = routing.payload_for([routing.message("user", "Review this step.")], reasoning={"effort": "xhigh"})
        answer = DecisionEndpoint.answer["answers"]["model"]
        answer["probabilities"] = {"sol": 0.2, "astra": 0.8}
        self.assertEqual(self.route(data)["decision_source"], "technical_fallback")
        self.assertEqual(jev.CLEF_CACHE.statistics()["entries"], 0)
        answer.update(choice="astra")
        self.assertEqual(self.route(data)["model"], jev.ASTRA)
        self.assertEqual(len(DecisionEndpoint.requests), 2)

    def test_fresh_retired_choice_never_reaches_either_auto_transport(self):
        for classic in (True, False):
            if classic:
                DecisionEndpoint.answer = clef_answer(jev.SOL, "medium")
                DecisionEndpoint.answer["answers"]["route"]["choice"] = "luna_medium"
            else:
                self.enable_compact()
                DecisionEndpoint.answer["answers"]["model"]["choice"] = "luna"
            record = self.route()
            self.assertEqual(record["decision_source"], "technical_fallback")
            self.assertEqual(routing.Edge.payloads[-1]["model"], jev.SOL)

    def test_compact_invalid_effort_is_technical_fallback_and_legacy_alias_stays_classic(self):
        self.enable_compact()
        DecisionEndpoint.answer["answers"]["effort"]["choice"] = "max"
        record = self.route()
        self.assertEqual(record["decision_source"], "technical_fallback")
        self.assertEqual((record["model"], record["effort"]), (jev.SOL, "medium"))
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "medium")
        alias = self.route(routing.payload_for([routing.message("user", "OK?")], model="auto-cheap"))
        self.assertIsNone(alias["clef_profile"])
        self.assertEqual(set(DecisionEndpoint.requests[-1][2]["questions"]), {"route", "lease"})

    def test_local_body_auth_and_choice_decode_use_only_astra_sol_questions(self):
        record = self.route()
        path, headers, body = DecisionEndpoint.requests[0]
        self.assertEqual(path, "/v1/systemone")
        self.assertEqual(headers["Authorization"], "Bearer local-fixture")
        self.assertEqual(body["model"], "clef-flash")
        self.assertEqual(body["questions"], jev.clef_questions("auto"))
        self.assertEqual(set(body["questions"]), {"route", "lease"})
        self.assertEqual(set(body["questions"]["route"]["criteria"]), {
            "astra_low", "astra_medium", "sol_low", "sol_medium"})
        self.assertIn("task", body["state"])
        self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "medium"))
        self.assertEqual(record["decision_source"], "clef")
        self.assertEqual(record["decision_provider"], "clef")
        self.assertIsNotNone(record["decision_ms"])
        self.assertIsNone(record["jev_ms"])
        self.assertIsNone(record["jev_usage"])
        self.assertEqual(record["decision_usage"]["input_tokens"], 100)

    def test_valid_low_confidence_choice_is_not_replaced_by_baseline(self):
        for answer in DecisionEndpoint.answer["answers"].values():
            answer["confidence"] = 0.01
        self.assertEqual(self.route()["model"], jev.ASTRA)

    def test_default_bounds_include_both_models_through_medium(self):
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "medium")
        record = self.route()
        self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "medium"))
        criteria = DecisionEndpoint.requests[-1][2]["questions"]["route"]["criteria"]
        self.assertIn("astra_low", criteria)
        self.assertEqual({key for key in criteria if key.startswith("astra_")},
                         {"astra_low", "astra_medium"})

    def test_long_correction_reaches_clef_and_preserves_xhigh_cap_and_full_replay(self):
        task = "Diagnose intermittent duplicate writes, reproduce concurrent retries, fix and verify."
        response = "I have gathered initial logs. I can investigate the cause next."
        correction = ("Please carry on until the requested work is complete. I should not need "
                      "to prompt you between stages; finish the remaining work and establish "
                      "the result before replying.")
        opening = [routing.message("user", task), routing.message("assistant", response),
                   routing.message("user", correction)]
        DecisionEndpoint.answer = clef_answer(jev.SOL, "xhigh")
        for items in (opening, opening + [routing.message("assistant", "Inspecting retries."),
                      routing.tool_call("correction-read"),
                      routing.tool_step("correction-read", "source read succeeded")]):
            with self.subTest(tool_step=len(items) > len(opening)):
                record = self.route(routing.payload_for(items, reasoning={"effort": "xhigh"}))
                request = DecisionEndpoint.requests[-1][2]
                state = request["state"]
                self.assertEqual(state["task"], correction)
                self.assertEqual(state["active_task"], task)
                self.assertEqual(state["previous_proposal"], response)
                self.assertEqual(state["effort_policy"]["sol_effort_cap"], "xhigh")
                self.assertIn("sol_xhigh", request["questions"]["route"]["criteria"])
                self.assertNotIn("sol_max", request["questions"]["route"]["criteria"])
                self.assertEqual((record["model"], record["effort"]), (jev.SOL, "xhigh"))
                sent = routing.Edge.payloads[-1]
                self.assertEqual(effective_effort(sent), "xhigh")
                self.assertEqual([item for item in sent["input"]
                                  if item.get("type") != "configuration_update"], items)

    def test_safety_review_uses_joint_policy_through_successful_tool_steps(self):
        proposal = ("The experimental driver is staged; I plan to reboot. "
                    "Recovery without normal boot or SSH is unverified. "
                    "Preflight: /fixture/" + "directory/" * 60 + "report.log")
        question = "What exactly are we testing and what is the backup plan if it does not boot?"
        opening = [routing.message("user", "Build and test the experimental driver."),
                   routing.message("assistant", proposal), routing.message("user", question)]
        for cap in ("high", "xhigh"):
            DecisionEndpoint.answer = clef_answer(jev.ASTRA, cap)
            for items in (opening, opening + [routing.message("assistant", "Checking recovery."),
                          routing.tool_call("preflight-read"),
                          routing.tool_step("preflight-read", "hashes match")]):
                with self.subTest(cap=cap, tool_step=len(items) > len(opening)):
                    record = self.route(routing.payload_for(items, reasoning={"effort": cap}))
                    request = DecisionEndpoint.requests[-1][2]
                    self.assertEqual(set(request["questions"]), {"route", "lease"})
                    self.assertIn("independent final review or material risk", request["questions"]["route"]["instructions"])
                    self.assertIn("unverified", request["state"]["previous_proposal"])
                    criteria = request["questions"]["route"]["criteria"]
                    self.assertEqual("astra_xhigh" in criteria, cap == "xhigh")
                    self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, cap))
                    self.assertEqual(effective_effort(routing.Edge.payloads[-1]), cap)
                    self.assertEqual([item for item in routing.Edge.payloads[-1]["input"]
                                      if item.get("type") != "configuration_update"], items)
        self.assertEqual(len(DecisionEndpoint.requests), 4)

    def test_opted_in_astra_low_remains_available_for_mechanical_work(self):
        self.write_bounds(astra_min="low")
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low")
        record = self.route(routing.payload_for([
            routing.message("user", "Change the supplied label from Start to Run.")],
            reasoning={"effort": "xhigh"}))
        self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "low"))
        criteria = DecisionEndpoint.requests[-1][2]["questions"]["route"]["criteria"]
        self.assertIn("astra_low", criteria)
        self.assertIn("sol_xhigh", criteria)
        self.assertNotIn("sol_max", criteria)

    def test_custom_bounds_offer_only_allowed_pairs_and_bound_historical_updates(self):
        bounds = self.write_bounds(astra_min="high", astra_max="xhigh", sol_min="medium", sol_max="high")
        for model, raw, expected in ((jev.ASTRA, "low", "high"), (jev.ASTRA, "max", "xhigh"),
                                     (jev.SOL, "low", "medium"), (jev.SOL, "max", "high")):
            with self.subTest(model=model, raw=raw):
                DecisionEndpoint.answer = routing.answer(model, raw)
                body = routing.payload_for([
                    {"type": "configuration_update", "model": jev.ASTRA, "reasoning": {"effort": "low"}},
                    routing.message("user", "Preserve this supplied task."),
                    {"type": "reasoning", "encrypted_content": "synthetic-thinking"},
                    routing.tool_call("bounds-call"), routing.tool_step("bounds-call", "exact result"),
                    {"type": "configuration_update", "reasoning": {"effort": "max"}}],
                    reasoning={"effort": "max", "summary": "auto"})
                record = self.route(body)
                sent = routing.Edge.payloads[-1]
                self.assertEqual((record["model"], record["effort"]), (model, expected))
                self.assertEqual(effective_effort(sent), expected)
                self.assertEqual(record["effort_bounds"], bounds)
                self.assertEqual(sent["input"][1:5], body["input"][1:5])
                allowed = jev.allowed_efforts(model, bounds, "max")
                self.assertIn(sent["reasoning"]["effort"], allowed)
                for item in sent["input"]:
                    if item.get("type") == "configuration_update":
                        self.assertNotIn("model", item)
                        self.assertIn(item["reasoning"]["effort"], allowed)
                request = DecisionEndpoint.requests[-1][2]
                self.assertEqual(set(request["questions"]["route"]["criteria"]),
                                 {"astra_high", "astra_xhigh", "sol_medium", "sol_high"})
                self.assertEqual(request["state"]["effort_policy"]["effort_bounds"], bounds)

    def test_bounds_change_invalidates_lease_and_replayed_effort_without_losing_history(self):
        opening = [routing.message("user", "Complete this bounded task.")]
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "xhigh", lease="user_turn")
        first = self.route(routing.payload_for(opening, reasoning={"effort": "max"}))
        self.assertEqual(first["effort_transport"], "configuration_update")
        continuation = opening + [routing.tool_call("bounds-replay"), routing.tool_step("bounds-replay", "OK")]
        leased = self.route(routing.payload_for(continuation, reasoning={"effort": "max"}))
        self.assertEqual(leased["decision_source"], "lease")
        self.assertEqual(leased["effort_transport"], "configuration_update_replay")
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "xhigh")
        bounds = self.write_bounds(astra_min="medium", astra_max="high", sol_min="medium", sol_max="high")
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "high", lease="user_turn")
        changed = self.route(routing.payload_for(continuation, reasoning={"effort": "max"}))
        sent = routing.Edge.payloads[-1]
        self.assertEqual(changed["decision_source"], "clef")
        self.assertEqual(len(DecisionEndpoint.requests), 2)
        self.assertEqual(changed["cache_scope"], first["cache_scope"])
        self.assertEqual(changed["effort_bounds"], bounds)
        self.assertEqual(effective_effort(sent), "high")
        self.assertEqual([item for item in sent["input"] if item.get("type") != "configuration_update"], continuation)
        for item in sent["input"]:
            if item.get("type") == "configuration_update":
                self.assertIn(item["reasoning"]["effort"], ["medium", "high"])
        self.assertNotEqual(jev._lease_contract_fingerprint({"_router_effort_bounds": first["effort_bounds"]}),
                            jev._lease_contract_fingerprint({"_router_effort_bounds": bounds}))
        stale = jev.decision_from_answers(routing.answer(jev.ASTRA, "max")["answers"])
        with mock.patch.object(jev, "route_lease", return_value=stale):
            record = self.route(routing.payload_for(continuation, reasoning={"effort": "max"}))
        self.assertEqual((record["model"], effective_effort(routing.Edge.payloads[-1])), (jev.ASTRA, "high"))

    def test_bounds_are_one_snapshot_even_if_file_changes_during_classifier_call(self):
        initial = self.write_bounds(astra_min="low", astra_max="high")
        changed = {"astra": {"min": "max", "max": "max"}, "sol": {"min": "max", "max": "max"}}
        DecisionEndpoint.before_answer = lambda: Path(jev.STATE, "clef-effort-bounds.json").write_text(json.dumps(changed))
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "high", lease="user_turn")
        opening = [routing.message("user", "Continue this supplied task.")]
        with mock.patch.object(jev, "load_bounds", wraps=jev.load_bounds) as load:
            first = self.route(routing.payload_for(opening, reasoning={"effort": "max"}))
        self.assertEqual(load.call_count, 1)
        self.assertEqual((first["effort"], effective_effort(routing.Edge.payloads[-1])), ("high", "high"))
        self.assertEqual(first["effort_bounds"], initial)
        self.assertEqual(DecisionEndpoint.requests[-1][2]["state"]["effort_policy"]["effort_bounds"], initial)
        DecisionEndpoint.before_answer = None
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "max")
        continuation = opening + [routing.tool_call("snapshot"), routing.tool_step("snapshot", "OK")]
        second = self.route(routing.payload_for(continuation, reasoning={"effort": "max"}))
        self.assertEqual((second["decision_source"], second["effort"]), ("clef", "max"))
        self.assertEqual(second["effort_bounds"], changed)
        self.assertEqual(len(DecisionEndpoint.requests), 2)
        self.assertEqual(set(DecisionEndpoint.requests[-1][2]["questions"]["route"]["criteria"]), {"astra_max", "sol_max"})

    def test_invalid_bounds_fail_closed_before_classifier_or_executor(self):
        for raw in ("not JSON", json.dumps({"astra": {"min": "max", "max": "low"}}),
                    json.dumps({"sol": {"max": "unsupported"}})):
            with self.subTest(raw=raw):
                Path(jev.STATE, "clef-effort-bounds.json").write_text(raw)
                status, _ = self.request()
                self.assertEqual(status, 503)
                self.assertEqual(self.request("/ask", {"state": "synthetic", "questions": jev.QUESTIONS})[0], 503)
                _, response = self.request("/health")
                self.assertFalse(json.loads(response)["ok"])
        self.assertEqual(DecisionEndpoint.requests, [])
        self.assertEqual(routing.Edge.payloads, [])

    def test_ceiling_below_both_floors_rejects_before_any_routing(self):
        self.write_bounds(astra_min="high", sol_min="high")
        status, _ = self.request()
        self.assertEqual(status, 400)
        self.assertFalse(DecisionEndpoint.requests)
        self.assertFalse(routing.Edge.payloads)

    def test_no_sol_pairs_map_stale_lease_and_operational_baselines_to_astra(self):
        bounds = self.write_bounds(astra_min="low", sol_min="high")
        body = routing.payload_for([routing.message("user", "Continue this supplied task."),
                                   {"type": "configuration_update", "model": jev.SOL,
                                    "reasoning": {"effort": "max"}}], reasoning={"effort": "low"})
        for old_model in (jev.SOL, jev.ASTRA):
            stale = jev.decision_from_answers(routing.answer(old_model, "low")["answers"])
            with mock.patch.object(jev, "route_lease", return_value=stale):
                record = self.route(body)
            self.assertEqual((record["model"], effective_effort(routing.Edge.payloads[-1])), (jev.ASTRA, "low"))
            self.assertEqual(record["sol_effort_cap"], "low")
        for failure in ("technical", "missing_key", "off", "shadow"):
            with self.subTest(failure=failure):
                DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low")
                DecisionEndpoint.status = 503 if failure == "technical" else 200
                with mock.patch.dict(os.environ, {"CLEF_API_KEY_FILE": "/missing.key"} if failure == "missing_key" else {}):
                    sentinel = {"off": jev.OFF_PATH, "shadow": jev.SHADOW_PATH}.get(failure)
                    if sentinel:
                        Path(sentinel).touch()
                    try:
                        record = self.route(body)
                    finally:
                        if sentinel:
                            Path(sentinel).unlink()
                self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "low"))
                self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "low")
                self.assertEqual(record["effort_bounds"], bounds)
                self.assertEqual(record["sol_effort_cap"], "low")
                if failure == "shadow":
                    self.assertEqual(record["gate"], "shadow(astra)")
        self.assertTrue(DecisionEndpoint.requests)
        for _, _, request in DecisionEndpoint.requests:
            self.assertEqual(set(request["questions"]["route"]["criteria"]), {"astra_low"})

    def test_no_sol_empty_recovery_and_quota_paths_do_not_raise_picker_ceiling(self):
        self.write_bounds(astra_min="low", sol_min="high")
        for failure in ("empty_completion", "quota", "manual_dry"):
            with self.subTest(failure=failure):
                served = []

                def forward(handler, payload, path, stream, debug, marker, model, signature, effort, exact_route=False):
                    served.append((model, effort, effective_effort(payload)))
                    first = len(served) == 1 and failure != "manual_dry"
                    status = (429 if failure == "quota" else 502) if first else 200
                    handler._attempts.append({"model": model, "effort": effort, "status": status,
                        "completion": failure if first else "response.completed",
                        "terminal_type": None if first else "response.completed"})
                    return status, "json", "application/json", first and failure == "quota", b"{}", None

                DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low")
                body = routing.payload_for([routing.message("user", "Continue."),
                    {"type": "configuration_update", "model": jev.ASTRA, "reasoning": {"effort": "max"}}],
                    reasoning={"effort": "low"})
                with mock.patch.object(jev.Handler, "_forward", new=forward), \
                     mock.patch.object(jev, "fallback_candidates", return_value=[jev.SOL, jev.ASTRA]), \
                     mock.patch.object(jev, "native_dry", return_value="manual" if failure == "manual_dry" else None):
                    self.logged.clear()
                    status, _ = self.request(body=body)
                    self.assertTrue(self.logged.wait(3))
                self.assertEqual(status, {"quota": 429, "empty_completion": 502, "manual_dry": 200}[failure])
                self.assertTrue(all(model == jev.ASTRA and effort == actual for model, effort, actual in served))
                # No retry when both original and fallback normalize to the same route.
                self.assertEqual([effort for _, effort, _ in served], ["low"])
                self.assertEqual(self.records[-1]["sol_effort_cap"], "low")

    def test_picker_high_caps_both_models_without_forcing_effort(self):
        self.write_bounds(astra_min="low")
        body = routing.payload_for([routing.message("user", "Continue this bounded task.")],
                                   reasoning={"effort": "high"})
        DecisionEndpoint.answer = routing.answer(jev.SOL, "max")
        self.assertEqual(self.route(body)["effort"], "high")
        DecisionEndpoint.answer = routing.answer(jev.ASTRA, "low")
        self.assertEqual(self.route(body)["effort"], "low")

    def test_all_picker_caps_preserve_all_allowed_pairs(self):
        self.write_bounds(astra_min="low")
        for cap in jev.EFFORTS:
            for model in jev.CLEF_MODELS:
                for effort in jev.EFFORTS:
                    if jev.EFFORTS.index(effort) > jev.EFFORTS.index(cap):
                        continue
                    with self.subTest(cap=cap, model=model, effort=effort):
                        DecisionEndpoint.answer = clef_answer(model, effort)
                        body = routing.payload_for([routing.message("user", "Continue this supplied task.")],
                                                   reasoning={"effort": cap})
                        record = self.route(body)
                        sent = routing.Edge.payloads[-1]
                        self.assertEqual((record["model"], record["effort"]), (model, effort))
                        self.assertEqual(effective_effort(sent), effort)
                        self.assertEqual(record["sol_effort_cap"], cap)
                        state = DecisionEndpoint.requests[-1][2]["state"]["effort_policy"]
                        self.assertEqual(state["sol_effort_cap"], cap)
                        self.assertEqual(state["astra_efforts"], jev.EFFORTS[:jev.EFFORTS.index(cap) + 1])
                        if model == jev.SOL:
                            self.assertLessEqual(jev.EFFORTS.index(sent["reasoning"]["effort"]), jev.EFFORTS.index(cap))

    def test_cap_change_invalidates_lease_but_keeps_model_cache_scope(self):
        opening = [routing.message("user", "Continue this supplied task.")]
        DecisionEndpoint.answer = clef_answer(jev.SOL, "high", lease="user_turn")
        first = self.route(routing.payload_for(opening, reasoning={"effort": "high"}))
        continuation = opening + [routing.tool_call("cap-call"), routing.tool_step("cap-call", "OK")]
        leased = self.route(routing.payload_for(continuation, reasoning={"effort": "high"}))
        self.assertEqual(leased["decision_source"], "lease")
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "high")
        DecisionEndpoint.answer = clef_answer(jev.SOL, "low", lease="user_turn")
        changed = self.route(routing.payload_for(continuation, reasoning={"effort": "low"}))
        self.assertEqual(changed["decision_source"], "clef")
        self.assertEqual(len(DecisionEndpoint.requests), 2)
        self.assertEqual(changed["cache_scope"], first["cache_scope"])
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "low")
        self.assertNotEqual(jev._lease_contract_fingerprint({"_router_sol_effort_cap": "low"}),
                            jev._lease_contract_fingerprint({"_router_sol_effort_cap": "high"}))

    def test_cached_configuration_update_replay_remains_capped_after_picker_change(self):
        opening = [routing.message("user", "Complete this bounded task.")]
        DecisionEndpoint.answer = clef_answer(jev.SOL, "high", lease="user_turn")
        first = self.route(routing.payload_for(opening, reasoning={"effort": "max"}))
        self.assertEqual(first["effort_transport"], "configuration_update")
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "high")
        continuation = opening + [routing.tool_call("replay-cap"), routing.tool_step("replay-cap", "OK")]
        replay = self.route(routing.payload_for(continuation, reasoning={"effort": "max"}))
        self.assertEqual(replay["decision_source"], "lease")
        self.assertEqual(replay["effort_transport"], "configuration_update_replay")
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "high")
        DecisionEndpoint.answer = clef_answer(jev.SOL, "low", lease="user_turn")
        changed = self.route(routing.payload_for(continuation, reasoning={"effort": "low"}))
        self.assertEqual(changed["decision_source"], "clef")
        self.assertEqual(changed["effort_transport"], "request")
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "low")
        self.assertEqual(len(DecisionEndpoint.requests), 2)

    def test_unoffered_sol_pair_is_technical_fallback_within_picker_cap(self):
        DecisionEndpoint.answer = clef_answer(jev.SOL, "max")
        body = routing.payload_for([routing.message("user", "Continue.")], reasoning={"effort": "low"})
        record = self.route(body)
        self.assertEqual(record["decision_source"], "technical_fallback")
        self.assertEqual((record["model"], record["effort"]), (jev.SOL, "low"))
        self.assertEqual(effective_effort(routing.Edge.payloads[-1]), "low")
        self.assertNotIn("sol_max", DecisionEndpoint.requests[-1][2]["questions"]["route"]["criteria"])

    def test_changed_cap_changes_decision_cache_dossier_and_question_inventory(self):
        self.enterContext(mock.patch.object(jev, "model_version", return_value=(1,)))
        for cap in ("low", "high"):
            DecisionEndpoint.answer = clef_answer(jev.SOL, cap)
            body = {"state": {"task": "Synthetic repeated task", "effort_policy": {"sol_effort_cap": cap}},
                    "questions": jev.clef_questions(sol_cap=cap)}
            self.assertEqual(self.request("/ask", body)[0], 200)
            status, raw = self.request("/ask", body)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["decision_cache"]["hit"])
        self.assertEqual(len(DecisionEndpoint.requests), 2)
        self.assertNotEqual(DecisionEndpoint.requests[0][2]["questions"], DecisionEndpoint.requests[1][2]["questions"])

    def test_sol_inline_updates_and_cached_transport_do_not_override_chosen_effort(self):
        for cap in jev.EFFORTS:
            with self.subTest(cap=cap):
                DecisionEndpoint.answer = clef_answer(jev.SOL, "low")
                reasoning_item = {"type": "reasoning", "encrypted_content": "synthetic-opaque-thinking"}
                body = routing.payload_for([
                    {"type": "configuration_update", "model": jev.ASTRA, "reasoning": {"effort": "max", "summary": "auto"}},
                    routing.message("user", "Continue this task exactly."), reasoning_item,
                    routing.tool_call("inline"), routing.tool_step("inline", "exact result"),
                    {"type": "configuration_update", "reasoning": {"effort": "max"}}],
                    reasoning={"effort": cap, "summary": "auto"})
                record = self.route(body)
                sent = routing.Edge.payloads[-1]
                self.assertEqual(record["effort"], "low")
                self.assertEqual(effective_effort(sent), "low")
                self.assertEqual(sent["reasoning"]["summary"], "auto")
                self.assertEqual(sent["input"][2], reasoning_item)
                self.assertEqual(sent["input"][1], body["input"][1])
                self.assertEqual(sent["input"][4], body["input"][4])
                for item in sent["input"]:
                    if item.get("type") == "configuration_update":
                        self.assertNotIn("model", item)
                        self.assertLessEqual(jev.EFFORTS.index(item["reasoning"]["effort"]), jev.EFFORTS.index(cap))

    def test_missing_cap_defaults_legacy_aliases_and_invalid_cap_rejects_before_provider(self):
        for mode, cap in jev.CLEF_DEFAULT_CAPS.items():
            DecisionEndpoint.answer = clef_answer(jev.SOL, cap)
            record = self.route(routing.payload_for([routing.message("user", "Continue.")], model=mode))
            self.assertEqual(record["sol_effort_cap"], cap)
            self.assertEqual(effective_effort(routing.Edge.payloads[-1]), cap)
        calls = len(DecisionEndpoint.requests)
        for reasoning in ({"effort": "unsupported"}, {"effort": 3}, "high", ["high"]):
            body = routing.payload_for([routing.message("user", "Continue.")], reasoning=reasoning)
            self.assertEqual(self.request(body=body)[0], 400)
        self.assertEqual(len(DecisionEndpoint.requests), calls)

    def test_all_caps_bound_technical_off_shadow_and_mocked_historical_leases(self):
        for cap in jev.EFFORTS:
            body = routing.payload_for([routing.message("user", "Continue.")], reasoning={"effort": cap})
            legacy = jev.decision_from_answers(routing.answer(jev.SOL, "max")["answers"])
            with mock.patch.object(jev, "route_lease", return_value=legacy):
                record = self.route(body)
            self.assertEqual((record["model"], record["effort"]), (jev.SOL, cap))
            self.assertEqual(effective_effort(routing.Edge.payloads[-1]), cap)
            DecisionEndpoint.status = 503
            record = self.route(body)
            self.assertEqual(record["decision_source"], "technical_fallback")
            self.assertLessEqual(jev.EFFORTS.index(effective_effort(routing.Edge.payloads[-1])), jev.EFFORTS.index(cap))
            DecisionEndpoint.status = 200
            for sentinel in (jev.OFF_PATH, jev.SHADOW_PATH):
                Path(sentinel).touch()
                try:
                    record = self.route(body)
                finally:
                    Path(sentinel).unlink()
                self.assertEqual((record["model"], record["effort"]), (jev.SOL, cap))
                self.assertEqual(effective_effort(routing.Edge.payloads[-1]), cap)

    def test_every_cap_bounds_empty_recovery_and_quota_fallback_effective_effort(self):
        for cap in jev.EFFORTS:
            for failure in ("empty_completion", "quota", "manual_dry"):
                with self.subTest(cap=cap, failure=failure):
                    served = []

                    def forward(handler, payload, path, stream, debug, marker, model, signature, effort,
                                exact_route=False):
                        served.append((model, effort, effective_effort(payload), exact_route))
                        first = len(served) == 1 and failure != "manual_dry"
                        status = (429 if failure == "quota" else 502) if first else 200
                        handler._attempts.append({"model": model, "status": status,
                            "completion": failure if first else "response.completed",
                            "terminal_type": None if first else "response.completed"})
                        return status, "json", "application/json", first and failure == "quota", b"{}", None

                    DecisionEndpoint.answer = clef_answer(jev.ASTRA, cap)
                    body = routing.payload_for([routing.message("user", "Continue."),
                        {"type": "configuration_update", "model": jev.ASTRA, "reasoning": {"effort": "max"}}],
                        reasoning={"effort": cap})
                    with mock.patch.object(jev.Handler, "_forward", new=forward), \
                         mock.patch.object(jev, "fallback_candidates", return_value=[jev.LUNA, jev.SOL]), \
                         mock.patch.object(jev, "native_dry", return_value="manual" if failure == "manual_dry" else None):
                        self.route(body)
                    self.assertEqual([model for model, _, _, _ in served],
                                     [jev.SOL] if failure == "manual_dry" else [jev.ASTRA, jev.SOL])
                    for model, effort, actual, exact in served:
                        self.assertTrue(exact)
                        self.assertEqual(effort, actual)
                        self.assertLessEqual(jev.EFFORTS.index(actual), jev.EFFORTS.index(cap))

    def test_all_modes_preserve_both_models_and_bound_final_replayed_effort(self):
        for mode, profile in jev.CLEF_MODES.items():
            for model, requested in ((jev.ASTRA, "low"), (jev.SOL, "low")):
                with self.subTest(mode=mode, model=model):
                    DecisionEndpoint.answer = clef_answer(model, requested)
                    update = {"type": "configuration_update", "model": jev.ASTRA,
                              "reasoning": {"effort": "max" if requested == "low" else "low"}}
                    body = routing.payload_for([routing.message("user", "Continue."), update],
                                               model=mode, reasoning={"effort": "low"})
                    record = self.route(body)
                    sent = routing.Edge.payloads[-1]
                    self.assertEqual(record["model"], model)
                    self.assertEqual(record["auto_mode"], mode)
                    self.assertIn(record["effort"], profile["efforts"])
                    self.assertIn(sent["reasoning"]["effort"], profile["efforts"])
                    final_update = sent["input"][-1]
                    self.assertEqual(final_update["reasoning"]["effort"], record["effort"])
                    self.assertNotIn("model", final_update)

    def test_clef_dispatch_suppresses_nested_router_failover_and_jev_default_remains(self):
        for mode in jev.CLEF_MODES:
            self.route(routing.payload_for([routing.message("user", "Continue.")], model=mode))
            self.assertEqual(routing.Edge.headers_seen[-1].get("x-codex-router-exact-route"), "1")
        Path(jev.OFF_PATH).touch()
        with mock.patch.dict(os.environ, {"JEV_DECISION_PROVIDER": "jev"}):
            self.route()
        self.assertNotIn("x-codex-router-exact-route", routing.Edge.headers_seen[-1])

    def test_mode_switch_does_not_reuse_lease_and_keeps_cache_scope_shared(self):
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low", lease="user_turn")
        opening = [routing.message("user", "Complete this focused task.")]
        cheap = self.route(routing.payload_for(opening, model="auto-cheap"))
        continuation = opening + [routing.tool_call("c1"), routing.tool_step("c1", "OK")]
        leased = self.route(routing.payload_for(continuation, model="auto-cheap"))
        deep = self.route(routing.payload_for(continuation, model="auto-deep"))
        self.assertEqual(leased["decision_source"], "lease")
        self.assertEqual(deep["decision_source"], "clef")
        self.assertEqual(len(DecisionEndpoint.requests), 2)
        self.assertEqual(cheap["cache_scope"], deep["cache_scope"])
        self.assertEqual((cheap["effort"], deep["effort"]), ("low", "low"))
        self.assertNotEqual(jev._lease_contract_fingerprint({"_router_lease_mode": "auto-cheap"}),
                            jev._lease_contract_fingerprint({"_router_lease_mode": "auto-deep"}))

    def test_successful_diagnostic_words_keep_lease_but_nonzero_status_reconsiders(self):
        self.write_bounds(astra_min="low")
        opening = [routing.message("user", "Inspect these logs.")]
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low", lease="user_turn")
        self.route(routing.payload_for(opening, reasoning={"effort": "low"}))

        def continuation(code):
            return opening + [routing.tool_call("read"), routing.tool_step("read",
                f"Process exited with code {code}\nFinal output:\n"
                "ERROR: documentation example\nFAILED example\nexception handling")]

        clean = self.route(routing.payload_for(continuation(0), reasoning={"effort": "low"}))
        self.assertFalse(clean["errored"])
        self.assertEqual(clean["decision_source"], "lease")
        failed = self.route(routing.payload_for(continuation(1), reasoning={"effort": "low"}))
        self.assertTrue(failed["errored"])
        self.assertEqual(failed["decision_source"], "clef")
        self.assertEqual(len(DecisionEndpoint.requests), 2)

    def test_replay_restores_native_chat_identity_without_forwarding_local_auth(self):
        chat = "12345678-1234-1234-1234-123456789abc"
        opening = [routing.message("user", "Inspect the supplied fact.")]
        self.route(routing.payload_for(opening, cache_key=chat))
        headers = {key.lower(): value for key, value in routing.Edge.headers_seen[-1].items()}
        self.assertEqual(headers["session_id"], chat)
        self.assertEqual(headers["thread-id"], chat)
        self.assertNotIn("authorization", headers)
        self.assertNotIn("chatgpt-account-id", headers)
        self.assertEqual(routing.Edge.payloads[-1]["prompt_cache_key"], chat)

    def test_large_diagnostics_replay_stably_with_cache_affinity_and_retrievable_output(self):
        self.write_bounds(astra_min="low")
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "low")
        from diagnostic_output import MAX_OUTPUT_BYTES
        raw = "Process exited with code 0\nFinal output:\n" + "diagnostic row\n" * 5000
        opening = [routing.message("user", "Inspect these supplied diagnostics.")]
        history = opening + [routing.tool_call("read-1"), routing.tool_step("read-1", raw)]
        self.route(routing.payload_for(history, reasoning={"effort": "low"}))
        forwarded = routing.Edge.payloads[-1]
        preview = forwarded["input"][-1]["output"]
        self.assertLessEqual(len(preview.encode()), MAX_OUTPUT_BYTES)
        archives = list(Path(jev.STATE, "tool-output").glob("*.txt"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_text(), raw)
        self.assertEqual(history[-1]["output"], raw)
        extended = history + [routing.tool_call("read-2"), routing.tool_step("read-2", "ok")]
        record = self.route(routing.payload_for(extended, reasoning={"effort": "low"}))
        self.assertEqual(routing.Edge.payloads[-1]["input"][:len(history)], forwarded["input"])
        self.assertEqual(record["cache_state"]["models"]["astra"]["prefix"], "matched")
        self.assertEqual(record["cache_state"]["models"]["astra"]["state"], "hot")
        self.assertEqual(record["tool_output_preview"]["count"], 1)
        self.assertGreater(record["tool_output_preview"]["original_bytes"], MAX_OUTPUT_BYTES)
        self.assertNotIn(raw, json.dumps(record))

    def test_verified_checks_reconsider_leases_and_feed_actual_outcomes_to_clef(self):
        DecisionEndpoint.answer = clef_answer(jev.ASTRA, "medium", lease="user_turn")
        items = [routing.message("user", "Fix the failing unit test and verify it.")]
        self.route(routing.payload_for(items))
        initial = jev.feedback_for(jev.STATE).context("pck-thread-1")
        self.assertIsNone(initial["recent_verification"])
        self.assertEqual(sum(row["verified_passes"] for row in initial["route_statistics"]), 0)

        for number, code in enumerate((1, 1, 0), 1):
            call_id = f"check-{number}"
            items += [{"type": "function_call", "name": "exec_command", "call_id": call_id,
                       "arguments": json.dumps({"cmd": "python -m unittest"})},
                      {"type": "function_call_output", "call_id": call_id,
                       "output": json.dumps({"exit_code": code,
                                             "output": "FAILED (failures=1)" if code else "Ran 1 test\nOK"})}]
            DecisionEndpoint.answer = clef_answer(jev.SOL if code else jev.ASTRA, "medium", lease="user_turn")
            record = self.route(routing.payload_for(items))
            self.assertEqual(record["decision_source"], "clef")
            self.assertEqual(record["verification"]["outcome"], "fail" if code else "pass")
            context = DecisionEndpoint.requests[-1][2]["state"]["effort_policy"]["feedback"]
            self.assertEqual(context["consecutive_failures"], number if code else 0)
            self.assertEqual(context["recent_verification"], record["verification"])
            self.assertEqual(sum(row["verified_failures"] for row in context["route_statistics"]), min(number, 2))
            self.assertEqual(sum(row["verified_passes"] for row in context["route_statistics"]), int(not code))
            self.assertEqual(record["effort"], "medium")

        requests = len(DecisionEndpoint.requests)
        replay = self.route(routing.payload_for(items))
        self.assertIsNone(replay["verification"])
        self.assertEqual(replay["decision_source"], "lease")
        self.assertEqual(len(DecisionEndpoint.requests), requests)

    def test_scope_without_stable_cache_key_does_not_attribute_check_to_another_request(self):
        self.route(routing.payload_for([routing.message("user", "Check this task.")], cache_key=""))
        items = [routing.message("user", "Check this task."),
                 {"type": "function_call", "name": "exec_command", "call_id": "check",
                  "arguments": json.dumps({"cmd": "python -m unittest"})},
                 {"type": "function_call_output", "call_id": "check",
                  "output": json.dumps({"exit_code": 1, "output": "FAILED (failures=1)"})}]
        record = self.route(routing.payload_for(items, cache_key=""))
        self.assertIsNone(record["verification"])
        context = DecisionEndpoint.requests[-1][2]["state"]["effort_policy"]["feedback"]
        self.assertEqual(context["consecutive_failures"], 0)
        self.assertEqual(sum(row["verified_failures"] for row in context["route_statistics"]), 0)

    def test_fast_tool_result_waits_for_preceding_route_record(self):
        from contextlib import contextmanager
        store = jev.feedback_for(jev.STATE)
        original_record, original_handoff = store.record, store.handoff
        recording, release, next_handoff = threading.Event(), threading.Event(), threading.Event()
        finished = threading.Event()
        original_log = jev.log_line
        calls = 0

        def delayed_record(*args):
            recording.set()
            self.assertTrue(release.wait(3))
            return original_record(*args)

        def finished_log(entry):
            original_log(entry)
            if entry.get("verification"):
                finished.set()

        @contextmanager
        def observed_handoff(scope):
            nonlocal calls
            calls += 1
            if calls == 2:
                next_handoff.set()
            with original_handoff(scope):
                yield

        opening = [routing.message("user", "Check this unit test.")]
        continuation = opening + [
            {"type": "function_call", "name": "exec_command", "call_id": "fast-check",
             "arguments": json.dumps({"cmd": "python -m unittest"})},
            {"type": "function_call_output", "call_id": "fast-check",
             "output": json.dumps({"exit_code": 1, "output": "FAILED (failures=1)"})}]
        result = []
        with mock.patch.object(store, "record", side_effect=delayed_record), \
             mock.patch.object(store, "handoff", side_effect=observed_handoff), \
             mock.patch.object(jev, "log_line", side_effect=finished_log):
            self.assertEqual(self.request(body=routing.payload_for(opening))[0], 200)
            self.assertTrue(recording.wait(3))
            thread = threading.Thread(target=lambda: result.append(
                self.request(body=routing.payload_for(continuation))))
            thread.start()
            try:
                self.assertTrue(next_handoff.wait(3))
                self.assertEqual(result, [])
                self.assertEqual(len(DecisionEndpoint.requests), 1)
            finally:
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result[0][0], 200)
            self.assertTrue(finished.wait(3))
        context = DecisionEndpoint.requests[-1][2]["state"]["effort_policy"]["feedback"]
        self.assertEqual(context["recent_verification"]["attributed_route"],
                         {"model": jev.ASTRA, "effort": "medium"})
        self.assertEqual(sum(row["verified_failures"] for row in context["route_statistics"]), 1)

    def test_disconnected_error_response_still_records_attempt_cost(self):
        store = jev.feedback_for(jev.STATE)
        handler = object.__new__(jev.Handler)
        handler.path = "/v1/responses"
        handler._body = lambda _: routing.payload_for([routing.message("user", "Continue.")])

        def disconnected(payload, config, path):
            handler._attempts.append({"model": jev.ASTRA, "effort": "low", "usage": {"input_tokens": 7},
                                      "latency_ms": 12, "completion": "http_error"})
            raise BrokenPipeError("disconnected")

        handler._route_payload = disconnected
        with self.assertRaises(BrokenPipeError):
            handler._post()
        row = store.context(None)["route_statistics"][0]
        self.assertEqual(row["samples"], 1)
        self.assertEqual(row["token_totals"]["input_tokens"], 7)
        self.assertEqual(row["latency_ms_total"], 12)
        self.assertEqual(row["verified_passes"], 0)

    def test_leased_effort_and_baseline_paths_are_bounded_in_each_mode(self):
        for mode, profile in jev.CLEF_MODES.items():
            body = routing.payload_for([routing.message("user", "Continue.")], model=mode,
                                       reasoning={"effort": "max"})
            decision = jev.decision_from_answers(routing.answer(jev.SOL, "max")["answers"])
            with self.subTest(mode=mode, path="lease"), mock.patch.object(jev, "route_lease", return_value=decision):
                self.assertIn(self.route(body)["effort"], profile["efforts"])
            with self.subTest(mode=mode, path="error"):
                DecisionEndpoint.status = 503
                self.assertIn(self.route(body)["effort"], profile["efforts"])
                DecisionEndpoint.status = 200
            for sentinel in (jev.OFF_PATH, jev.SHADOW_PATH):
                with self.subTest(mode=mode, path=sentinel):
                    Path(sentinel).touch()
                    record = self.route(body)
                    Path(sentinel).unlink()
                    self.assertEqual(record["model"], jev.SOL)
                    self.assertIn(record["effort"], profile["efforts"])

    def test_empty_recovery_and_quota_retry_bound_every_attempt(self):
        for mode, profile in jev.CLEF_MODES.items():
            for failure in ("empty_completion", "quota"):
                with self.subTest(mode=mode, failure=failure):
                    served = []

                    def forward(handler, payload, path, stream, debug, marker, model, signature, effort,
                                exact_route=False):
                        served.append((model, effort, payload["reasoning"]["effort"], exact_route))
                        first = len(served) == 1
                        status = (429 if failure == "quota" else 502) if first else 200
                        handler._attempts.append({"model": model, "status": status,
                                                  "completion": failure if first else "response.completed",
                                                  "terminal_type": None if first else "response.completed"})
                        return status, "json", "application/json", first and failure == "quota", b"{}", None

                    DecisionEndpoint.answer = clef_answer(jev.ASTRA, jev.CLEF_DEFAULT_CAPS[mode])
                    body = routing.payload_for([routing.message("user", "Continue.")], model=mode)
                    with mock.patch.object(jev.Handler, "_forward", new=forward), \
                         mock.patch.object(jev, "fallback_candidates", return_value=[jev.SOL]):
                        record = self.route(body)
                    self.assertEqual([model for model, _, _, _ in served], [jev.ASTRA, jev.SOL])
                    self.assertTrue(all(effort in profile["efforts"] and base in profile["efforts"]
                                        for _, effort, base, _ in served))
                    self.assertTrue(all(exact_route for _, _, _, exact_route in served))
                    self.assertIn(record["effort"], profile["efforts"])

    def test_models_surface_has_one_auto_and_health_describes_sol_ceiling(self):
        status, raw = self.request("/v1/models")
        self.assertEqual(status, 200)
        entries = json.loads(raw)["data"]
        self.assertEqual({entry["id"] for entry in entries}, {"auto"})
        self.assertEqual({entry["name"] for entry in entries}, {"Auto (Clef)"})
        _, raw = self.request("/health")
        self.assertEqual(json.loads(raw)["auto_modes"]["auto"]["efforts"], list(jev.EFFORTS))
        health = json.loads(raw)
        self.assertEqual(health["effort_policy"], "effort-bounds-v2")
        self.assertEqual(health["astra_efforts"], list(jev.EFFORTS))
        self.assertEqual(health["effort_bounds"], {"astra": {"min": "low", "max": "max"},
                                                 "sol": {"min": "low", "max": "max"}})
        self.assertEqual(health["sol_effort_caps"], list(jev.EFFORTS))
        self.assertEqual(health["default_sol_effort_cap"], "medium")
        self.assertEqual(health["legacy_sol_effort_caps"], {"auto-cheap": "low", "auto-deep": "high"})

    def test_historical_mandatory_astra_respects_the_selected_effort_cap(self):
        DecisionEndpoint.answer = routing.answer(jev.SOL, "high", astra_required=True)
        record = self.route()
        self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "medium"))
        self.assertEqual(record["gate"], "astra_policy")
        self.assertEqual(record["decision_source"], "clef")

    def test_retired_luna_lease_maps_to_sol_without_a_new_decision(self):
        decision = jev.decision_from_answers(routing.answer(jev.SOL, "high")["answers"])
        decision["model"] = jev.LUNA
        with mock.patch.object(jev, "route_lease", return_value=decision):
            record = self.route()
        self.assertEqual(record["model"], jev.SOL)
        self.assertEqual(record["decision_source"], "lease")
        self.assertEqual(DecisionEndpoint.requests, [])

    def test_replayed_configuration_updates_cannot_reintroduce_luna(self):
        DecisionEndpoint.answer = clef_answer(jev.SOL, "medium")
        reasoning_update = {"type": "configuration_update", "model": jev.LUNA,
                            "reasoning": {"effort": "high"}}
        model_only_update = {"type": "configuration_update", "model": jev.LUNA}
        body = routing.payload_for([reasoning_update, model_only_update,
                                    routing.message("user", "Continue this work.")])
        status, _ = self.request(body=body)
        self.assertEqual(status, 200)
        self.assertTrue(self.logged.wait(3))
        sent = routing.Edge.payloads[-1]
        self.assertEqual(sent["model"], jev.SOL)
        self.assertEqual(sent["input"][0], {"type": "configuration_update", "reasoning": {"effort": "medium"}})
        self.assertEqual(len(sent["input"]), 2)
        self.assertNotIn(jev.LUNA, json.dumps(sent))

    def test_empty_completion_retry_uses_sol_after_astra(self):
        served = []

        def forward(handler, payload, path, stream, debug, marker, model, signature, effort,
                    exact_route=False):
            served.append(model)
            handler._attempts.append({"model": model, "status": 502 if len(served) == 1 else 200,
                                      "completion": "empty_completion" if len(served) == 1 else "response.completed",
                                      "terminal_type": None if len(served) == 1 else "response.completed"})
            return (502 if len(served) == 1 else 200, "json", "application/json", False, b"{}", None)

        with mock.patch.object(jev.Handler, "_forward", new=forward):
            record = self.route()
        self.assertEqual(served, [jev.ASTRA, jev.SOL])
        self.assertEqual(record["model"], jev.SOL)
        self.assertEqual(record["gate"], "empty_completion_retry")

    def test_quota_fallback_rejects_luna_and_opaque_aliases(self):
        with mock.patch.object(jev, "native_dry", return_value="manual"), \
             mock.patch.object(jev, "fallback_candidates", return_value=[jev.LUNA, "provider/alias"]):
            status, _ = self.request()
        self.assertEqual(status, 503)
        self.assertTrue(self.logged.wait(3))
        self.assertEqual(self.records[-1]["attempts"], [])
        self.assertEqual(routing.Edge.payloads, [])

    def test_quota_retry_cannot_reintroduce_luna(self):
        served = []

        def forward(handler, payload, path, stream, debug, marker, model, signature, effort,
                    exact_route=False):
            served.append(model)
            handler._attempts.append({"model": model, "status": 429, "completion": "quota"})
            return 429, "json", "application/json", True, b"{}", None

        with mock.patch.object(jev.Handler, "_forward", new=forward), \
             mock.patch.object(jev, "fallback_candidates", return_value=[jev.LUNA, "provider/alias"]):
            status, _ = self.request()
        self.assertEqual(status, 429)
        self.assertTrue(self.logged.wait(3))
        self.assertEqual(served, [jev.ASTRA])

    def test_bad_schema_and_provider_error_use_sol_medium_without_hosted_retry(self):
        for status, answer in ((200, {"answers": {"model": {"choice": "invalid"}}}),
                               (503, {"error": "unavailable"})):
            with self.subTest(status=status):
                DecisionEndpoint.status = status
                DecisionEndpoint.answer = answer
                self.logged.clear()
                record = self.route()
                self.assertEqual((record["model"], record["effort"]), (jev.SOL, "medium"))
                self.assertEqual(record["decision_source"], "technical_fallback")
                self.assertTrue(record["gate"].startswith("clef_error:"))
        self.assertEqual(len(DecisionEndpoint.requests), 2)

    def test_timeout_uses_technical_baseline_without_hosted_retry(self):
        with mock.patch.object(jev.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = TimeoutError("fixture timeout")
            record = self.route()
        self.assertEqual(record["model"], jev.SOL)
        self.assertEqual(record["gate"], "clef_error:TimeoutError")

    def test_redirect_is_not_followed(self):
        DecisionEndpoint.status = 307
        DecisionEndpoint.redirect = f"http://127.0.0.1:{self.provider.server_address[1]}/leak"
        record = self.route()
        self.assertEqual(len(DecisionEndpoint.requests), 1)
        self.assertEqual(record["decision_source"], "technical_fallback")

    def test_missing_clef_key_never_uses_jev_credentials(self):
        with mock.patch.dict(os.environ, {"CLEF_API_KEY_FILE": "/missing/clef.key",
                                          "JEV_API_KEY": "hosted-fixture"}):
            record = self.route()
        self.assertEqual(record["model"], jev.SOL)
        self.assertEqual(record["decision_source"], "technical_fallback")
        self.assertEqual(DecisionEndpoint.requests, [])

    def test_shadow_serves_configured_sol_even_for_hypothetical_mandatory_astra(self):
        Path(jev.SHADOW_PATH).touch()
        DecisionEndpoint.answer = routing.answer(jev.ASTRA, "high", astra_required=True)
        record = self.route()
        self.assertEqual(record["model"], jev.SOL)
        self.assertEqual(record["gate"], "shadow(sol)")
        self.assertEqual(record["would"]["model"], jev.ASTRA)
        self.assertEqual(record["decision_source"], "clef")

    def test_off_uses_configured_baseline_without_decision(self):
        Path(jev.OFF_PATH).touch()
        with mock.patch.dict(os.environ, {"JEV_BASELINE_MODEL": jev.ASTRA}):
            record = self.route()
        self.assertEqual(record["model"], jev.ASTRA)
        self.assertEqual(record["gate"], "off")
        self.assertEqual(DecisionEndpoint.requests, [])

    def test_ask_and_health_report_actual_provider_and_keep_caller_auth(self):
        status, raw = self.request("/ask", {"state": "fixture", "questions": jev.QUESTIONS})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["decision_provider"], "clef")
        status, raw = self.request("/health")
        health = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(health["decision_provider"], "clef")
        self.assertEqual(health["decision_model"], "clef-flash")
        self.assertEqual(health["baseline_model"], jev.SOL)
        self.assertEqual(health["allowed_execution_models"], [jev.SOL, jev.ASTRA])
        self.assertTrue(health["decision_configured"])
        count = len(DecisionEndpoint.requests)
        status, _ = self.request("/ask", {}, authorization=None)
        self.assertEqual(status, 401)
        self.assertEqual(len(DecisionEndpoint.requests), count)

    def test_health_configuration_errors_do_not_expose_endpoint_auth(self):
        password = secrets.token_hex()
        endpoint = urlunsplit(("http", f"private:{password}@example.com", "/v1/systemone", "", ""))
        with mock.patch.dict(os.environ, {"CLEF_ENDPOINT": endpoint}):
            status, raw = self.request("/health")
        self.assertEqual(status, 200)
        health = json.loads(raw)
        self.assertFalse(health["ok"])
        self.assertFalse(health["decision_configured"])
        self.assertNotIn("private", raw.decode())
        self.assertNotIn(password, raw.decode())


if __name__ == "__main__":
    unittest.main()
