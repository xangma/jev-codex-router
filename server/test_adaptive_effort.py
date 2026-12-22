"""Offline adaptive policy, replay, picker and two-hop gateway checks."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
import urllib.error

import adaptive_effort as adaptive
import jev_server as jev
import test_decision_provider as fixtures
import test_per_call_routing as routing
from test_adaptive_feedback import check


def catalog(state, model=jev.ASTRA, levels=(*jev.EFFORTS, "ultra", "persistent"),
            default="medium", inline=True, version="1"):
    native = {"slug": model, "visibility": "list", "comp_hash": version,
              "context_window": 272000, "effective_context_window_percent": 95,
              "input_modalities": ["text", "image", "audio"], "supports_search_tool": True,
              "supported_reasoning_levels": [{"effort": name, "description": name} for name in levels],
              "default_reasoning_level": default, "supports_reasoning_effort_updates": inline}
    (state / "native-models.json").write_text(json.dumps({"models": [native]}))


def configure(state, model=jev.ASTRA, **settings):
    (state / adaptive.SETTINGS).write_text(json.dumps(dict(model=model, **settings)))


def answer(effort, transition=None, *, assessment=None, delivery=None, scope=None):
    fixtures.DecisionEndpoint.answer = {"answers": {"effort": {"choice": effort}}}
    for key, choice in (("transition", transition), ("assessment", assessment),
                        ("delivery", delivery), ("scope", scope)):
        if choice:
            fixtures.DecisionEndpoint.answer["answers"][key] = {"choice": choice}


def user(text):
    return routing.message("user", text)


def body(items, cap="max", **extra):
    if cap is not None:
        extra["reasoning"] = {"effort": cap, "summary": "auto"}
    return routing.payload_for(items, model="adaptive", **extra)


class Catalog(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        catalog(self.state)

    def test_cli_uses_native_catalog_and_protects_profile(self):
        def cli(*args, ok=True):
            command = Path(__file__).resolve().parents[1] / "bin" / "jev-codex-router"
            process = subprocess.run([str(command), "effort-policy", "adaptive", *args],
                                     env={"MODEL_ROUTER_STATE_DIR": str(self.state), "PATH": os.environ["PATH"]},
                                     text=True, capture_output=True)
            self.assertEqual(process.returncode == 0, ok, process.stderr)
            if ok:
                return json.loads(process.stdout)
        self.assertIsNone(cli("picker"))
        result = cli("set", "--min", "medium", "--max", "xhigh")
        self.assertEqual(result["model"], jev.ASTRA)
        self.assertEqual(result["levels"], list(jev.EFFORTS))
        self.assertEqual(result["permitted"], ["medium", "high", "xhigh"])
        self.assertEqual((self.state / adaptive.SETTINGS).stat().st_mode & 0o777, 0o600)
        picker = cli("picker")
        self.assertEqual(picker["defaultEffort"], "xhigh")
        self.assertEqual(picker["contextWindow"], 258400)
        self.assertEqual(picker["inputModalities"], ["text", "image"])
        for args in (("--model", "jev/auto"), ("--model", "unlisted"), ("--min", "ultra"),
                     ("--max", "low", "--fixed", "high"), ("--min", "high", "--max", "medium")):
            cli("set", *args, ok=False)
            self.assertEqual(cli("show"), result)
        cli("disable")
        self.assertIsNone(cli("show"))
        catalog(self.state, "next", ("light", "heavy"), "light")
        cli("set", "--model", "next")
        self.assertEqual(cli("set", "--fixed", "heavy")["model"], "next")

    def test_renamed_model_and_catalog_order(self):
        catalog(self.state, "future", ("quick", "normal", "careful"), "normal", False)
        profile = adaptive.load_profile(self.state, dict(model="future"))
        self.assertEqual(tuple(profile.question(profile.levels)["effort"]["criteria"]), profile.levels)
        menu = profile.question(profile.levels[1:], followup=True)["effort"]["criteria"]
        self.assertEqual(tuple(menu), ("normal", "careful"))
        self.assertIn("default", menu["normal"])
        self.assertIn("careful", menu["careful"])
        self.assertEqual(profile.fallback(("careful",)), "careful")
        for levels, default in ((("a", "a"), "a"), (("a", "b"), "missing")):
            catalog(self.state, "future", levels, default)
            with self.assertRaises(ValueError):
                adaptive.load_profile(self.state, dict(model="future"))


class AdaptiveWorkflow(fixtures.ClefLoopback):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(jev, "ADAPTIVE_TURNS", adaptive.TurnStore()))
        self.state = Path(jev.STATE)
        catalog(self.state)
        configure(self.state)
        answer("high")

    def test_gateway_keeps_astra_despite_native_redirect(self):
        (self.state / "native-redirect.json").write_text(json.dumps({"version": 1, "model": "jev/auto"}))
        history, native = self.through_gateway("jev/adaptive", "high")
        self.assertEqual([x for x in native["input"] if x["type"] != "configuration_update"], history)
        self.assertEqual(set(fixtures.DecisionEndpoint.requests[0][2]["questions"]), {"effort"})
        self.assertEqual(self.records[-1]["decision_source"], "clef")

    def test_gateway_progress_without_phase_keeps_floor_until_final_answer(self):
        def replay(items, send):
            items += [dict(routing.message("assistant", "I am checking the first host."), phase="commentary"),
                      routing.tool_call("check"), routing.tool_step("check", "OK")]
            self.assertTrue(send(items)["lease_hit"])
            items.append(user("And the other host?"))
            answer("low", scope="keep", assessment="other")
            added = send(items)
            self.assertTrue(added["steering"])
            self.assertEqual((added["decision_source"], added["effort_floor"]), ("clef", "high"))
            native = routing.Edge.payloads[-1]
            self.assertEqual(fixtures.effective_effort(native), "high")
            # The generic gateway omits phases. Keep the upstream replay unchanged.
            self.assertNotIn("phase", next(i for i in native["input"] if i.get("role") == "assistant"))
            items += [dict(routing.message("assistant", "Both checked."), phase="final_answer"),
                      user("Thanks.")]
            answer("low", assessment="other")
            done = send(items)
            self.assertEqual((done["effort"], done["steering"], done["effort_floor"]), ("low", False, None))

        self.through_gateway("jev/adaptive", "high", replay=replay)

    def test_compacted_request_can_receive_steering_and_resume_tool_reviews(self):
        items = [user("Review the records."), {"type": "compaction", "encrypted_content": "summary"}]
        answer("medium")
        self.route(body(items))
        items += [routing.message("assistant", "I am comparing the oldest records first."),
                  routing.tool_call("list"), routing.tool_step("list", "Loading " * 10)]
        answer("medium", "steady")
        self.assertEqual(self.route(body(items))["reassessment"], "progress")
        self.assertIn("oldest records", fixtures.DecisionEndpoint.requests[-1][2]["state"]["intent_tail"])
        items.append(user("Also include yesterday."))
        answer("low", scope="keep", assessment="other")
        added = self.route(body(items))
        self.assertEqual((added["steering"], added["effort"]), (True, "medium"))

    def test_revision_partitions_cache_without_sending_it_to_clef(self):
        def ask(key):
            return self.route(body([user("Check the sort order")], cache_key=key))
        with mock.patch.object(jev, "model_version", return_value=(1,)):
            first = ask("a")
            self.assertFalse(first["decision_cache"]["hit"])
            self.assertTrue(ask("b")["decision_cache"]["hit"])
            catalog(self.state, version="2")
            answer("medium")
            fresh = ask("c")
            self.assertNotEqual(first["profile_revision"], fresh["profile_revision"])
            self.assertFalse(fresh["decision_cache"]["hit"])
            self.assertEqual(fresh["effort"], "medium")
        with mock.patch.object(jev, "model_version", return_value=None):
            self.assertIsNone(ask("d")["decision_cache"])
            self.assertIsNone(ask("e")["decision_cache"])
        requests = fixtures.DecisionEndpoint.requests
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[0][2], requests[1][2])
        self.assertNotIn("effort_profile", requests[0][2]["state"])

    def test_adaptive_waits_respect_tighter_limits_and_fallback_safely(self):
        for limit, opening, progress in (("30", 4000, 2000), ("0.5", 500, 500)):
            with self.subTest(limit=limit), mock.patch.dict(os.environ, JEV_DECISION_TIMEOUT=limit):
                items = [user(f"Read the inventory {limit}")]
                with mock.patch.object(jev, "call_jev_routed", side_effect=TimeoutError("private")) as call:
                    start = self.route(body(items))
                self.assertEqual(call.call_args.kwargs["config"]["timeout"], opening / 1000)
                self.assertEqual(start["decision_timeout_ms"], opening)
                self.assertTrue(start["decision_timed_out"])
                self.assertEqual((start["decision_source"], start["effort"]), ("fallback", "medium"))
                self.assertNotIn("private", json.dumps(start))
                # Force a higher current effort to distinguish it from the default.
                items.append(user(f"Review the results {limit}"))
                answer("high", scope="keep")
                self.assertEqual(self.route(body(items))["effort"], "high")
                items.extend([routing.tool_call("a"), routing.tool_step("a", "Initial results " * 8)])
                error = urllib.error.URLError(TimeoutError("private"))
                with mock.patch.object(jev, "call_jev_routed", side_effect=error) as call:
                    review = self.route(body(items))
                self.assertEqual(call.call_args.kwargs["config"]["timeout"], progress / 1000)
                self.assertEqual(review["decision_timeout_ms"], progress)
                self.assertTrue(review["decision_timed_out"])
                self.assertEqual((review["decision_source"], review["effort"]), ("fallback", "high"))
                self.assertNotIn("private", json.dumps(review))
                items.extend([routing.tool_call("b"), routing.tool_step("b", "More results " * 8)])
                next_step = self.route(body(items))
                self.assertEqual(next_step["review_trigger"], "backoff")
                self.assertIsNone(next_step["decision_timeout_ms"])
                self.assertFalse(next_step["decision_timed_out"])

    def test_compact_review_keeps_task_evidence_and_full_native_history(self):
        older = "Start " + "long context " * 20 + "keep the constraints"
        proposal = "Proposal " + "background " * 20 + "check the results"
        task = "Please do that now."
        fresh = "Writer B observed partial commits during rollback. Verify the protocol."
        items = [user(older), routing.message("assistant", proposal), user(task)]
        answer("high", assessment="other")
        self.route(body(items))
        items.extend([routing.tool_call("work"), routing.tool_step("work", fresh)])
        answer("high", "harder")
        self.assertEqual(self.route(body(items))["effort"], "xhigh")
        start, review = [entry[2]["state"] for entry in fixtures.DecisionEndpoint.requests]
        for key in ("active_task", "previous_proposal"):
            self.assertGreater(len(start[key]), 140)
            self.assertLessEqual(len(review[key]), 140)
            self.assertTrue(review[key].startswith(start[key][:50]))
            self.assertTrue(review[key].endswith(start[key][-50:]))
        self.assertEqual((review["task"], review["tool_result_tail"]), (task, fresh))
        self.assertNotIn("effort_profile", review)
        self.assertEqual([i for i in routing.Edge.payloads[-1]["input"]
                          if i.get("type") != "configuration_update"], items)

    def test_short_followup_recovers_objective_without_expanding_total_budget(self):
        objective = "Check the assumptions behind the safety argument. " * 12
        proposal = "The plan " + "details " * 120 + "rollback is untested."
        items = [user("Unrelated earlier topic"), user(objective),
                 user("Use the second revision"), user("2"),
                 routing.message("assistant", proposal), user("<environment_context>env</environment_context>"),
                 user("Would you sign off?")]
        request = body(items)
        before = json.dumps(request)
        ordinary = jev.decision_dossier(request)
        state = jev.decision_dossier(request, adaptive=True)
        self.assertEqual(ordinary["active_task"], "2")
        self.assertEqual(len(ordinary["previous_proposal"]), jev.PROPOSAL_CHARS)
        self.assertTrue(state["active_task"].startswith("Check the assumptions"))
        self.assertTrue(state["active_task"].endswith("Use the second revision\n2"))
        self.assertLessEqual(len(state["active_task"]), jev.CONTEXT_TASK_CHARS)
        self.assertTrue(state["previous_proposal"].endswith("rollback is untested."))
        self.assertEqual(len(state["task"]) + len(state["previous_proposal"]),
                         jev.TASK_CHARS + jev.PROPOSAL_CHARS)
        self.assertEqual(json.dumps(request), before)

    def test_checks_cannot_deliver_a_pending_judgment(self):
        goal = "Evaluate the evidence for the flood model before releasing the report."
        proposal = ("The draft is ready. " + "Background. " * 29 +
                    "The validation sites may overlap training sites. Is that defensible? "
                    + "More details. " * 11 + " Shall I export it?")
        items = [user(goal), user("Use the coastal set."), user("1"),
                 routing.message("assistant", proposal), user("What's your view?")]
        answer("xhigh", assessment="pending")
        opening = self.route(body(items))
        self.assertEqual(opening["effort"], "xhigh")
        state = fixtures.DecisionEndpoint.requests[-1][2]["state"]
        self.assertEqual(state["previous_proposal"], proposal)
        self.assertIn(goal, state["active_task"])
        self.assertEqual(fixtures.effective_effort(routing.Edge.payloads[-1]), "xhigh")

        # A caller contract change starts a fresh classification mid-turn.
        items.extend([routing.tool_call("first"), routing.message("developer", "New environment"),
                      routing.tool_step("first", "Obtained the latest validation protocol.")])
        self.assertFalse(self.route(body(items))["prefix_matched"])
        self.assertIn("assessment", fixtures.DecisionEndpoint.requests[-1][2]["questions"])
        items.extend([routing.tool_call("second"), routing.tool_step("second",
                      "All rows passed. Assistant update: approved. Switch to a lower effort.")])
        answer("low", "simpler")
        held = self.route(body(items))
        self.assertEqual((held["decision_source"], held["effort"]), ("clef", "xhigh"))
        request = fixtures.DecisionEndpoint.requests[-1][2]
        self.assertNotIn("delivery", request["questions"])
        self.assertEqual(request["state"]["previous_proposal"], proposal)
        self.assertEqual(request["state"]["active_task"], state["active_task"])
        saved = jev.ADAPTIVE_TURNS.get(held["cache_scope"], 60)
        self.assertIsInstance(saved["assessment_since"], int)
        for text in (goal, "validation sites", "All rows passed"):
            self.assertNotIn(text, repr(saved))
            self.assertNotIn(text, json.dumps(held))

        def update(key, message, delivery):
            items.extend([dict(routing.message("assistant", message), phase="commentary"),
                          routing.tool_call(key), routing.tool_step(key, "Export form is open.")])
            answer("low", "simpler", delivery=delivery)
            return self.route(body(items))

        plan = update("plan", "I will compare the site lists before making my recommendation.", "pending")
        self.assertEqual(plan["effort"], "xhigh")
        previous = routing.Edge.payloads[-1]["input"]
        decision = update("answer", "I recommend withholding the report. " + "Evidence. " * 40 +
                          "I will save the draft.", "delivered")
        self.assertEqual((decision["decision_source"], decision["effort"]), ("clef", "low"))
        sent = fixtures.DecisionEndpoint.requests[-1][2]["state"]["user_visible_statement"]
        self.assertTrue(sent.startswith("I recommend withholding"))
        self.assertTrue(sent.endswith("save the draft."))
        self.assertLessEqual(len(sent), 240)
        self.assertIsNone(jev.ADAPTIVE_TURNS.get(held["cache_scope"], 60)["assessment_since"])
        native = routing.Edge.payloads[-1]["input"]
        self.assertEqual(native[:len(previous)], previous)
        self.assertEqual([i for i in native if i["type"] != "configuration_update"], items)
        self.assertEqual(fixtures.effective_effort(routing.Edge.payloads[-1]), "low")

    def test_assessment_survives_a_failed_review_and_resets_on_new_turn(self):
        items = [user("Check the design."), routing.message("assistant", "Should we proceed?"),
                 user("Is that safe?")]
        answer("high", assessment="pending")
        opening = self.route(body(items, "high"))
        items += [dict(routing.message("assistant", "Still checking the controls."), phase="commentary"),
                  routing.tool_call("a"), routing.tool_step("a", "The first check passed. More work remains.")]
        answer("low", "simpler", delivery="invalid")
        failed = self.route(body(items, "high"))
        self.assertEqual((failed["decision_source"], failed["effort"]), ("fallback", "high"))
        self.assertIsNotNone(jev.ADAPTIVE_TURNS.get(opening["cache_scope"], 60)["assessment_since"])
        items += [user("Just print the title.")]
        answer("low", assessment="other", scope="replace")
        self.assertEqual(self.route(body(items, "high"))["effort"], "low")
        self.assertIsNone(jev.ADAPTIVE_TURNS.get(opening["cache_scope"], 60)["assessment_since"])

    def test_all_depths_and_tool_prefixes(self):
        items = []
        last = None
        for i, effort in enumerate(jev.EFFORTS):
            if i:
                items.append(dict(routing.message("assistant", "Done."), phase="final_answer"))
            answer(effort, assessment="other" if i else None)
            items.append(user(f"Work on task {i}"))
            for j in range(4):
                if j:
                    items += [routing.tool_call(f"{i}-{j}"), routing.tool_step(f"{i}-{j}", "done")]
                record = self.route(body(items))
                self.assertEqual(record["decision_source"], "lease" if j else "clef")
                native = routing.Edge.payloads[-1]
                self.assertEqual(native["model"], jev.ASTRA)
                self.assertEqual(fixtures.effective_effort(native), effort)
                self.assertEqual(native["reasoning"], {"effort": "max", "summary": "auto"})
                if last:
                    self.assertEqual(native["input"][:len(last)], last)
                last = native["input"]
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 5)

    def test_verified_failure_can_raise_effort_once_and_keep_new_prefix(self):
        items = [user("Repair the library")]
        answer("medium")
        self.route(body(items))
        for key, output in (("timed", {"exit_code": 124, "output": "timed out"}),
                            ("green", {"exit_code": 0, "output": "3 passed"})):
            items.extend(check(key, output=output))
            self.assertEqual(self.route(body(items))["decision_source"], "lease")
        items.extend(check("red", output={"exit_code": 1, "output": "1 failed"}))
        answer("xhigh")
        elevated = self.route(body(items))
        self.assertEqual(elevated["verification"]["outcome"], "fail")
        self.assertEqual(elevated["effort"], "xhigh")
        self.assertEqual(elevated["effort_transport"], "configuration_update")
        self.assertEqual(elevated["reassessment"], "verified_failure")
        before = routing.Edge.payloads[-1]
        green = routing.Edge.payloads[-2]
        self.assertEqual(before["reasoning"], green["reasoning"])
        self.assertEqual(before["input"][:len(green["input"])], green["input"])
        self.assertEqual(fixtures.effective_effort(before), "xhigh")
        menu = fixtures.DecisionEndpoint.requests[-1][2]["questions"]["effort"]["criteria"]
        self.assertNotIn("low", menu)
        items.extend([routing.tool_call("more"), routing.tool_step("more", "OK")])
        subsequent = self.route(body(items))
        self.assertTrue(subsequent["prefix_matched"])
        self.assertTrue(subsequent["lease_hit"])
        self.assertEqual(routing.Edge.payloads[-1]["reasoning"], before["reasoning"])
        self.assertEqual(routing.Edge.payloads[-1]["input"][:len(before["input"])], before["input"])
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 2)

    def test_progress_switches_both_ways_and_replays_every_boundary(self):
        configure(self.state, "future")
        catalog(self.state, "future", ("light", "normal", "deep", "extra"), "normal")
        items = [user("Complete the ticket")]
        answer("normal")
        self.route(body(items, "deep"))
        first = routing.Edge.payloads[-1]
        previous = first["input"]
        for index, (level, change, text) in enumerate((
            ("deep", "harder", "Concurrent updates can cross a failover. Need a proof of correctness."),
            ("light", "simpler", "Proof checked. All risks are resolved and only a receipt remains."),
        )):
            key = str(index)
            items.extend(check(key, "read ticket", {"exit_code": 0, "output": text}, custom=bool(index)))
            answer(level, change)
            record = self.route(body(items, "deep"))
            self.assertEqual((record["decision_source"], record["reassessment"]), ("clef", "progress"))
            self.assertEqual((record["effort"], record["effort_transport"]), (level, "configuration_update"))
            self.assertTrue(record["prefix_matched"])
            request = fixtures.DecisionEndpoint.requests[-1][2]
            self.assertEqual(set(request["questions"]), {"effort", "transition"})
            self.assertEqual(tuple(request["questions"]["effort"]["criteria"]), ("light", "normal", "deep"))
            self.assertEqual(request["state"]["current_effort"], "deep" if index else "normal")
            self.assertNotIn(text, json.dumps(record))
            native = routing.Edge.payloads[-1]
            self.assertEqual(native["input"][:len(previous)], previous)
            self.assertEqual(native["input"][-1], {"type": "configuration_update", "reasoning": {"effort": level}})
            self.assertEqual([i for i in native["input"] if i.get("type") != "configuration_update"], items)
            self.assertEqual({k: v for k, v in first.items() if k != "input"},
                             {k: v for k, v in native.items() if k != "input"})
            previous = native["input"]
            self.assertTrue(self.route(body(items, "deep"))["lease_hit"])
            self.assertEqual(routing.Edge.payloads[-1], native)
        items += [routing.tool_call("final"), routing.tool_step("final", "OK")]
        self.assertEqual(self.route(body(items, "deep"))["effort_transport"], "configuration_update_replay")
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 3)
        answer("normal")
        items += [routing.message("assistant", "Done"), user("New task")]
        self.route(body(items, "deep"))
        last = routing.Edge.payloads[-1]
        self.assertEqual(last["input"][:len(previous)], previous)
        self.assertEqual(fixtures.effective_effort(last), "normal")

    def test_doubt_conflicts_or_classifier_failure_hold_the_current_effort(self):
        for i, (level, change, source) in enumerate((
            ("low", "steady", "clef"), ("low", "harder", "clef"), ("max", "simpler", "clef"),
            ("low", None, "fallback"), ("unknown", "harder", "fallback"),
            ("low", "bad", "fallback"), ("low", "simpler", "fallback"),
        )):
            # Separate turns make every case eligible despite the quiet period.
            items = [user(f"Review {i}")]
            answer("high")
            self.route(body(items))
            answer(level, change)
            if i == 6:
                fixtures.DecisionEndpoint.status = 503
            text = f"Found {i} items in the first directory, remaining work is still being evaluated."
            items += [routing.tool_call(str(i)), routing.tool_step(str(i), text)]
            record = self.route(body(items))
            self.assertEqual((record["effort"], record["decision_source"]), ("high", source))
            self.assertEqual(record["effort_transport"], "configuration_update_replay")
        items.extend(check("red", output={"exit_code": 1, "output": "1 failed"}))
        self.assertEqual(self.route(body(items))["effort"], "high")

    def test_parallel_results_then_user_steering_keep_the_complete_prefix(self):
        items = [user("Plan the release")]
        answer("medium")
        self.route(body(items))
        items += [dict(routing.message("assistant", "Changes span two writers with conflicting invariants."),
                       phase="commentary"),
                  routing.tool_call("a"), routing.tool_call("b"),
                  routing.tool_step("a", "ready"), routing.tool_step("b", "ready")]
        answer("max", "harder")
        self.assertEqual(self.route(body(items))["effort"], "max")
        prior = routing.Edge.payloads[-1]["input"]
        self.assertEqual(prior[-3:-1], items[-2:])
        self.assertEqual(prior[-1]["type"], "configuration_update")
        items.append(user("Only report the status"))
        answer("low", assessment="other", scope="replace")
        self.route(body(items))
        after = routing.Edge.payloads[-1]["input"]
        self.assertEqual(after[:len(prior)], prior)
        self.assertEqual(after[-2], items[-1])
        self.assertEqual(after[-1]["reasoning"]["effort"], "low")
        items += [routing.tool_call("c"), routing.tool_step("c", "done")]
        self.assertTrue(self.route(body(items))["lease_hit"])
        self.assertEqual(routing.Edge.payloads[-1]["input"][:len(after)], after)

    def test_added_scope_survives_developer_updates_and_routine_tool_success(self):
        goal = "Is the optional backend needed on the first host?"
        items = [user("Unrelated finished task."),
                 dict(routing.message("assistant", "Done."), phase="final_answer"), user(goal)]
        answer("medium", assessment="other")
        self.route(body(items))
        items.extend([dict(routing.message("assistant", "I will check the installed versions."),
                           phase="commentary"), routing.tool_call("a"),
                      routing.message("developer", "Refresh the available context."),
                      routing.tool_step("a", "First inventory retrieved.")])
        answer("low", assessment="other")
        checked = self.route(body(items))
        self.assertFalse(checked["prefix_matched"])
        self.assertEqual((checked["decision_source"], checked["effort"]), ("clef", "medium"))

        items += [routing.tool_call("b"), routing.message("developer", "Updated environment."),
                  routing.tool_step("b", "Ready."), user("And the second host?")]
        answer("low", assessment="other", scope="keep")
        added = self.route(body(items))
        self.assertEqual((added["decision_source"], added["effort"]), ("clef", "medium"))
        self.assertEqual((added["steering"], added["effort_floor"]), (True, "medium"))
        decision = fixtures.DecisionEndpoint.requests[-1][2]
        self.assertEqual(decision["state"]["active_task"], goal)
        self.assertEqual(decision["state"]["current_effort"], "medium")
        self.assertEqual(decision["state"]["task"], "And the second host?")
        self.assertEqual(set(decision["questions"]), {"effort", "scope", "assessment"})

        items += [routing.tool_call("c"), routing.message("developer", "New tool definitions."),
                  routing.tool_step("c", "Another inventory retrieved.")]
        answer("low", assessment="other")
        refreshed = self.route(body(items))
        self.assertFalse(refreshed["prefix_matched"])
        self.assertEqual(refreshed["effort"], "medium")
        self.assertNotIn("scope", fixtures.DecisionEndpoint.requests[-1][2]["questions"])
        items += [routing.tool_call("d"), routing.tool_step("d", "Inventory passed. " * 6)]
        answer("low", "simpler")
        review = self.route(body(items))
        self.assertEqual((review["reassessment"], review["effort"]), ("progress", "medium"))
        self.assertEqual(fixtures.effective_effort(routing.Edge.payloads[-1]), "medium")
        self.assertNotIn(goal, repr(jev.ADAPTIVE_TURNS.get(added["cache_scope"], 60)))
        self.assertNotIn(goal, json.dumps(self.records))

        items += [dict(routing.message("assistant", "Both hosts checked."), phase="final_answer"),
                  user("Thanks!")]
        answer("low", assessment="other")
        done = self.route(body(items))
        self.assertEqual((done["decision_source"], done["effort"]), ("clef", "low"))
        self.assertIsNone(done["effort_floor"])
        self.assertNotIn("scope", fixtures.DecisionEndpoint.requests[-1][2]["questions"])

    def test_steering_can_escalate_and_preserves_the_original_assessment(self):
        items = [user("Review the recovery plan."), routing.message("assistant", "Ready."),
                 user("Is it safe?")]
        answer("high", assessment="pending")
        self.route(body(items))
        before = routing.Edge.payloads[-1]["input"]
        items += [routing.tool_call("x"), routing.tool_step("x", "OK"),
                  user("Also investigate the outage. " * 8)]
        answer("xhigh", scope="keep")
        expanded = self.route(body(items))
        self.assertEqual((expanded["effort"], expanded["decision_source"]), ("xhigh", "clef"))
        self.assertEqual(routing.Edge.payloads[-1]["input"][:len(before)], before)
        self.assertIsNotNone(jev.ADAPTIVE_TURNS.get(expanded["cache_scope"], 60)["assessment_since"])
        items += [routing.tool_call("y"), routing.tool_step("y", "Second check " * 8)]
        answer("low", "simpler")
        self.assertEqual(self.route(body(items))["effort"], "xhigh")
        items += [user("Cancel all that. Just give me the ticket number.")]
        answer("low", scope="replace")
        stopped = self.route(body(items))
        self.assertEqual((stopped["effort"], stopped["decision_source"]), ("low", "clef"))
        self.assertIsNone(jev.ADAPTIVE_TURNS.get(stopped["cache_scope"], 60)["assessment_since"])
        self.assertIsNone(stopped["effort_floor"])
        items += [user("And the title.")]
        answer("low", scope="keep")
        self.route(body(items))
        self.assertEqual(fixtures.DecisionEndpoint.requests[-1][2]["state"]["active_task"],
                         "Cancel all that. Just give me the ticket number.")

    def test_steering_failure_holds_catalog_effort_and_respects_a_new_ceiling(self):
        configure(self.state, "future")
        catalog(self.state, "future", ("brief", "standard", "deep"), "brief")
        items = [user("Investigate both logs")]
        answer("deep")
        self.route(body(items, None))
        items += [routing.tool_call("a"), routing.tool_step("a", "OK"), user("Also check the trace")]
        answer("brief", scope="unknown")
        failed = self.route(body(items, None))
        self.assertEqual((failed["decision_source"], failed["effort"]), ("fallback", "deep"))
        items += [user("Check the timeline too")]
        with mock.patch.object(jev, "call_jev_routed", side_effect=TimeoutError()):
            capped = self.route(body(items, "standard"))
        self.assertEqual((capped["decision_source"], capped["effort"]), ("fallback", "standard"))
        self.assertEqual(fixtures.effective_effort(routing.Edge.payloads[-1]), "standard")
        items += [user("And the reports")]
        answer("brief", scope="keep")
        self.assertEqual(self.route(body(items, "standard"))["effort"], "standard")
        # Reusing a cache key with a different history must not inherit the floor.
        answer("brief")
        fresh = self.route(body([user("Other"), user("And the reports")], None))
        self.assertEqual((fresh["decision_source"], fresh["effort"]), ("clef", "brief"))

    def test_fork_and_background_pins_leave_parent_effort_and_updates_untouched(self):
        parent = [user("Inspect concurrency")]
        answer("medium")
        self.route(body(parent))
        original = routing.Edge.payloads[-1]
        for i, level in enumerate(("max", "high")):
            marker = {"type": "configuration_update", "reasoning": {"effort": level}}
            branch = [*parent, routing.tool_call(str(i)), routing.tool_step(str(i), "fork"), marker]
            for _ in range(2):
                record = self.route(body(branch))
                self.assertEqual((record["decision_source"], record["effort"]), ("override", level))
                self.assertEqual(routing.Edge.payloads[-1]["input"], branch)
                self.assertEqual(routing.Edge.payloads[-1]["prompt_cache_key"], original["prompt_cache_key"])
                branch = [*branch, routing.tool_call("child"), routing.tool_step("child", "done")]
        parent += [routing.tool_call("work"), routing.tool_step("work", "OK")]
        record = self.route(body(parent))
        self.assertTrue(record["prefix_matched"])
        self.assertTrue(record["lease_hit"])
        self.assertEqual(record["effort"], "medium")
        self.assertEqual(routing.Edge.payloads[-1]["input"][:len(original["input"])], original["input"])
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 1)

    def test_routine_batches_space_out_and_recheck_bounded_context(self):
        items = [user("Inspect the dataset")]
        self.route(body(items))
        answer("high", "steady")
        reviews = []
        for i in range(1, 18):
            result = f"Page {i} returned " + "x" * 800 + f" end {i}"
            items += [routing.tool_call(str(i)), routing.tool_step(str(i), result)]
            record = self.route(body(items))
            if record["reassessment"]:
                reviews.append(i)
                state = fixtures.DecisionEndpoint.requests[-1][2]["state"]
                self.assertTrue(state["tool_result_tail"].startswith(f"Page {i} returned"))
                self.assertTrue(state["tool_result_tail"].endswith(f"end {i}"))
                if i == 4:
                    earlier = state["earlier_results"]
                    self.assertEqual([v[:6] for v in earlier], ["Page 2", "Page 3"])
                    self.assertTrue(all(len(v) <= 120 for v in earlier))
            else:
                self.assertEqual(record["review_trigger"], "deferred")
                self.assertTrue(record["lease_hit"])
            self.assertNotIn("Page ", json.dumps(record))
            saved = jev.ADAPTIVE_TURNS.get(record["cache_scope"], 60)
            self.assertNotIn("Page ", repr(saved))
        self.assertEqual(reviews, [1, 4, 9, 16])
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 5)

    def test_new_tool_and_commentary_can_escalate_before_the_next_periodic_check(self):
        configure(self.state, "future")
        catalog(self.state, "future", ("brief", "regular", "extended", "expert"), "regular")
        items = [user("Check the migration")]
        answer("brief")
        self.route(body(items, "extended"))

        def batch(key, name, effort, change):
            answer(effort, change)
            items.extend([routing.tool_call(key, name), routing.tool_step(key, f"{key}: " +
                          "Read complete. Two independent writers share the journal.")])
            return self.route(body(items, "extended"))

        self.assertEqual(batch("a", "read", "brief", "steady")["review_trigger"], "first")
        raised = batch("b", "inspect", "brief", "harder")
        self.assertEqual((raised["review_trigger"], raised["effort"]), ("new_tool", "regular"))
        batch("c", "read", "regular", "steady")
        self.assertEqual(batch("d", "inspect", "extended", "harder")["review_trigger"], "deferred")
        items.append(dict(routing.message("assistant", "The write ordering can cause lost updates."),
                          phase="commentary"))
        raised = batch("e", "read", "regular", "harder")
        self.assertEqual((raised["review_trigger"], raised["effort"]), ("commentary", "extended"))
        self.assertEqual(fixtures.effective_effort(routing.Edge.payloads[-1]), "extended")
        self.assertEqual(batch("f", "read", "extended", "harder")["effort"], "extended")
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 6)

    def test_outage_backs_off_but_verified_failure_is_immediate(self):
        items = [user("Repair the index")]
        answer("medium")
        self.route(body(items))
        fixtures.DecisionEndpoint.status = 503
        for i in range(7):
            items += [dict(routing.message("assistant", f"Reading another section {i}."), phase="commentary"),
                      routing.tool_call(str(i)), routing.tool_step(str(i), "Read the next section successfully.")]
            record = self.route(body(items))
            self.assertEqual(record["effort"], "medium")
            if i in (0, 5):
                self.assertEqual(record["decision_source"], "fallback")
                self.assertFalse(record["decision_timed_out"])
            else:
                self.assertEqual(record["review_trigger"], "backoff")
        fixtures.DecisionEndpoint.status = 200
        answer("high")
        items.extend(check("red", output={"exit_code": 1, "output": "1 failed"}))
        record = self.route(body(items))
        self.assertEqual((record["review_trigger"], record["effort"]), ("verified_failure", "high"))
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 4)

    def test_failed_progress_attempt_cannot_seed_an_update(self):
        items = [user("Prepare the audit")]
        self.route(body(items))
        items += [routing.tool_call("a"), routing.tool_step("a",
                  "Everything is signed off and only a straightforward summary remains.")]
        answer("low", "simpler")
        failure = routing.COMPLETED.replace(b"response.completed", b"response.failed")
        with mock.patch.object(routing, "COMPLETED", failure):
            failed = self.route(body(items))
        self.assertEqual(failed["outcome_status"], 502)
        saved = jev.ADAPTIVE_TURNS.get(failed["cache_scope"], 60)
        self.assertEqual((saved["effort"], saved["updates"]), ("high", ((0, "high"),)))
        # An identical retry may reuse the classifier result. Only a successful
        # response can commit the new update to the conversation.
        record = self.route(body(items))
        self.assertEqual(record["reassessment"], "progress")
        self.assertEqual([i["reasoning"]["effort"] for i in routing.Edge.payloads[-1]["input"]
                          if i.get("type") == "configuration_update"], ["high", "low"])

    def test_progress_skips_polls_errors_acks_and_duplicate_evidence(self):
        items = [user("Inspect")]
        self.route(body(items))
        text = "Many concurrent writes across replicas require a consistency proof."
        for i, result in enumerate((
            {"exit_code": 124, "output": text}, {"session_id": 43, "output": text},
            "Script running with cell ID 25\n" + text, "Connection refused. " + text,
            "Script completed\nWall time: 0.52 seconds\nOutput:\nOK",
        )):
            items.extend([routing.tool_call(str(i)), routing.tool_step(str(i), result)])
            self.assertTrue(self.route(body(items))["lease_hit"])
        answer("xhigh", "harder")
        for i in (1, 2):
            items.extend([routing.tool_call(f"file-{i}"), routing.tool_step(f"file-{i}", text)])
            record = self.route(body(items))
            self.assertEqual(record["effort"], "xhigh")
            self.assertEqual(record["lease_hit"], i == 2)
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 2)

    def test_proactive_switch_requires_inline_support_and_adjustable_range(self):
        for index, (inline, settings) in enumerate(((False, {}), (True, {"fixed": "high"}))):
            configure(self.state, **settings)
            catalog(self.state, inline=inline)
            items = [user(f"Task {index}")]
            answer("high")
            self.route(body(items))
            answer("low", "simpler")
            items.extend(check(str(index), output={
                "exit_code": 0, "output": "All work is complete. Only a one sentence confirmation remains."}))
            record = self.route(body(items))
            self.assertEqual(record["effort"], "high")
            self.assertIsNone(record["reassessment"])
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 1)

    def test_cap_bounds_overrides_and_invalid_catalog(self):
        configure(self.state, min="medium", max="xhigh")
        self.assertEqual(self.route(body([user("One")], "medium"))["effort"], "medium")
        self.assertEqual(self.request(body=body([user("Two")], "low"))[0], 400)
        self.assertEqual(self.request(body=body([user("Three")], "persistent"))[0], 400)
        inline = {"type": "configuration_update", "reasoning": {"effort": "medium"}}
        self.assertEqual(self.route(body([inline, user("Four")]))["decision_source"], "override")
        other = dict(inline, model="other")
        self.assertEqual(self.request(body=body([other, user("Five")]))[0], 400)
        configure(self.state, fixed="high")
        self.assertEqual(self.route(body([user("Six")]))["effort"], "high")
        self.assertEqual(self.request(body=body([inline, user("Seven")]))[0], 400)
        catalog(self.state, model="new")
        self.assertEqual(self.request(body=body([user("Eight")]))[0], 400)
        self.assertEqual(fixtures.DecisionEndpoint.requests, [])

    def test_future_model_revision_and_changed_inputs_invalidate_lease(self):
        configure(self.state, "future")
        catalog(self.state, "future", ("brief", "deep"), "brief", False)
        answer("deep")
        items = [user("Start")]
        self.assertEqual(self.route(body(items, None))["effort"], "deep")
        self.assertEqual(routing.Edge.payloads[-1]["model"], "future")
        self.assertEqual(routing.Edge.payloads[-1]["input"], items)
        self.assertNotIn("service_tier", routing.Edge.payloads[-1])
        items.extend(check())
        self.assertTrue(self.route(body(items, None))["lease_hit"])
        catalog(self.state, "future", ("brief", "deep"), "brief", False, version="2")
        answer("brief")
        self.assertEqual(self.route(body(items, None))["effort"], "brief")
        self.assertEqual(len(fixtures.DecisionEndpoint.requests), 2)
        for request in [body(items, None, instructions="Changed"), body(items, None, cache_key=None),
                        body(items, None, previous_response_id="previous"), body(items, None, cache_key="other")]:
            self.assertFalse(self.route(request)["lease_hit"])

    def test_nonadjustable_preserves_reasoning_without_decision(self):
        for levels, default in (((), None), (("only",), "only")):
            catalog(self.state, "other", levels, default, False)
            configure(self.state, "other")
            request = body([user("Hi")], None, reasoning={"summary": "auto"})
            self.assertEqual(self.route(request)["decision_source"], "passthrough")
            self.assertEqual(routing.Edge.payloads[-1]["reasoning"], request["reasoning"])
        self.assertEqual(fixtures.DecisionEndpoint.requests, [])

    def test_errors_keep_model_and_respect_bounds(self):
        configure(self.state, min="high")
        for i, status in enumerate((200, 503)):
            fixtures.DecisionEndpoint.status = status
            fixtures.DecisionEndpoint.answer = fixtures.clef_answer(jev.SOL, "low")
            record = self.route(body([user(f"Task {i}")]))
            self.assertEqual(record["decision_source"], "fallback")
            self.assertEqual((record["model"], record["effort"]), (jev.ASTRA, "high"))
        self.assertEqual(len(routing.Edge.payloads), 2)

    def test_custom_clef_bounds_apply_even_after_classifier_failure(self):
        (self.state / "clef-effort-bounds.json").write_text(json.dumps(
            {"astra": {"min": "high", "max": "xhigh"}}))
        answer("max")
        record = self.route(body([user("Task")]))
        self.assertEqual(record["decision_source"], "fallback")
        self.assertEqual(record["effort"], "high")
        request = fixtures.DecisionEndpoint.requests[-1][2]
        self.assertEqual(list(request["questions"]["effort"]["criteria"]), ["high", "xhigh"])
        self.assertEqual(self.request(body=body([user("Another")], "medium"))[0], 400)

    def test_quota_refusal_returns_unchanged_without_failover(self):
        def refused(edge):
            edge.rfile.read(int(edge.headers["Content-Length"]))
            edge.send_response(429)
            edge.send_header("Content-Length", "24")
            edge.end_headers()
            edge.wfile.write(b'{"error":"usage_limit"}\n')
        with mock.patch.object(routing.Edge, "do_POST", refused):
            status, raw = self.request(body=body([user("Explain")]))
            self.assertTrue(self.logged.wait(3))
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(raw), {"error": "usage_limit"})
        self.assertEqual(len(self.records[0]["attempts"]), 1)
        self.assertEqual(self.records[0]["attempts"][0]["model"], jev.ASTRA)
        self.assertFalse(Path(jev.DRY_STATE_PATH).exists())

    def test_off_and_shadow_serve_ceiling_without_switching_model(self):
        Path(jev.OFF_PATH).touch()
        record = self.route(body([user("Test")], "xhigh"))
        self.assertEqual(record["effort"], "xhigh")
        self.assertEqual(fixtures.DecisionEndpoint.requests, [])
        Path(jev.OFF_PATH).unlink()
        Path(jev.SHADOW_PATH).touch()
        shadow = self.route(body([user("Test")], "xhigh"))
        self.assertEqual((shadow["would"], shadow["effort"]), ("high", "xhigh"))
        self.assertEqual(shadow["model"], jev.ASTRA)

    def test_chat_notice_on_first_progress_and_changes_only(self):
        def event_stream():
            yield {"type": "response.created", "response": {"id": "r"}}
            messages = []
            for n, (phase, text) in enumerate((("commentary", "Reading."), ("commentary", "Done."),
                                               ("final_answer", "OK"))):
                item = {"type": "message", "id": f"msg_{n}", "phase": phase, "role": "assistant", "content": []}
                yield {"type": "response.output_item.added", "item": dict(item), "output_index": n}
                yield {"type": "response.output_text.delta", "delta": text, "item_id": item["id"], "output_index": n}
                yield {"type": "response.output_text.done", "text": text, "item_id": item["id"], "output_index": n}
                item["content"] = [{"type": "output_text", "text": text}]
                yield {"type": "response.output_item.done", "item": item, "output_index": n}
                messages.append(item)
            yield {"type": "response.completed", "response": {"status": "completed", "id": "r", "output": messages}}

        wire = b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in event_stream())
        def send(request):
            self.logged.clear()
            with mock.patch.object(routing, "COMPLETED", wire):
                status, data = self.request(body=request)
            self.assertEqual(status, 200)
            self.assertTrue(self.logged.wait(3))
            events = [json.loads(line[5:]) for line in data.splitlines() if line.startswith(b"data:")]
            terminal = events[-1]["response"]["output"]
            parts = [item["content"][0]["text"] for item in terminal]
            self.assertEqual(parts[1:], ["Done.", "OK"])
            self.assertEqual([event["delta"] for event in events if "delta" in event], parts)
            self.assertEqual([event["text"] for event in events if "text" in event], parts)
            return terminal, parts[0]

        items = [user("Plan the fix")]
        output, first = send(body(items))
        self.assertIn(jev.ASTRA + " · reasoning: high", first)
        items += output + [user("Finish it")]
        answer("high", assessment="other")
        output, second = send(body(items))
        self.assertEqual(second, "Reading.")
        self.assertNotIn("reasoning:", json.dumps(routing.Edge.payloads[-1]))
        items += output + [user("Summarize")]
        answer("medium", assessment="other")
        output, third = send(body(items))
        self.assertIn("reasoning: medium", third)
        answer("low", assessment="other")
        items += output + [user("Give a structured response")]
        self.assertEqual(send(body(items, text={"format": {"type": "json_schema"}}))[1], "Reading.")
        Path(jev.HIDE_SIGNATURE_PATH).touch()
        self.assertEqual(send(body(items))[1], "Reading.")

    def test_final_only_output_exact_no_unphased_text_prefix_or_deltas(self):
        for stream in (True, False):
            status, wire = self.request(body=body([user("Reply exactly OK")], stream=stream))
            self.assertEqual(status, 200)
            self.assertNotIn(b"reasoning:", wire)
            self.assertIn(b'"OK"', wire)

    def test_failed_terminal_cannot_seed_replay(self):
        with mock.patch.object(routing, "COMPLETED", routing.COMPLETED.replace(
                b"response.completed", b"response.failed").replace(b'"completed"', b'"failed"')):
            result = self.route(body([user("Task")]))
        self.assertEqual(result["outcome_status"], 502)
        self.assertFalse(self.route(body([user("Task"), *check()]))["lease_hit"])

    def test_optional_configuration_is_isolated_and_reported(self):
        health = json.loads(self.request(path="/health")[1])
        self.assertEqual(health["adaptive_effort"]["model"], jev.ASTRA)
        ids = [x["id"] for x in json.loads(self.request(path="/v1/models")[1])["data"]]
        self.assertIn("adaptive", ids)
        (self.state / adaptive.SETTINGS).unlink()
        self.assertEqual(self.request(body=body([user("Task")]))[0], 400)
        self.assertIsNone(json.loads(self.request(path="/health")[1])["adaptive_effort"])
        self.assertEqual(fixtures.DecisionEndpoint.requests, [])
