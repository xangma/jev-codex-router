"""Offline tests for the held-out prompt comparison. No server or model needed."""
import copy
import unittest

import bench_clef_shadow as bench
import clef_text_references as refs
import tune_clef_text as tune
from clef_text_prompts import choices, depth_question, prompt, tier_question


class FixedWorker:
    def __init__(self, *answers):
        self.requests = []
        self.answers = iter(answers)

    def infer(self, request):
        self.requests.append(request)
        return {"answers": {"route": {"choice": next(self.answers)},
                            "lease": {"choice": "one_call"}}, "tokens": 12}


class Experiments(unittest.TestCase):
    def setUp(self):
        self.plan = {"bounds": bench.validate_bounds({})}
        self.executor = {"model": "example", "name": "test", "description": "local",
                         "efforts": ["medium", "high"]}
        self.data = refs.payload("auto", refs.TASKS[0], self.plan, self.executor)

    def test_unique_disjoint_splits(self):
        self.assertEqual(len(set(c["id"] for c in refs.TASKS)), len(refs.TASKS))
        self.assertEqual(len(set(bench.digest(c["input"]) for c in refs.TASKS)), len(refs.TASKS))
        self.assertEqual([sum(c["split"] == s for c in refs.TASKS)
                          for s in ("development", "validation", "fresh")], [16, 16, 32])

    def test_extra_effort_tasks_are_disjoint(self):
        tasks = refs.TASKS + refs.EFFORT_CHECK
        self.assertEqual(len(tasks), 88)
        self.assertEqual(len({bench.digest(c["input"]) for c in tasks}), 88)
        self.assertEqual(len({c["id"] for c in tasks}), 88)
        self.assertEqual({c["split"] for c in refs.EFFORT_CHECK}, {"effort"})

    def test_focused_followup_offers_all_efforts(self):
        data = refs.payload("wide", refs.EFFORT_CHECK[0], self.plan, self.executor)
        for variant in tune.FOCUSED:
            for level in bench.jev.EFFORTS:
                w = FixedWorker("sol", level)
                row = tune.infer(w, data, variant)
                self.assertEqual(row["text"], "sol_" + level)
                self.assertEqual(set(choices(w.requests[1])), set(bench.jev.EFFORTS))
                for request in w.requests:
                    self.assertEqual(request["state"], data["state"])
                    self.assertEqual(request["questions"]["lease"], data["questions"]["lease"])

    def test_no_target_or_split_leakage(self):
        c = dict(refs.TASKS[0], id="changed", expected="sol", split="fresh", flash="sol_medium")
        self.assertEqual(self.data, refs.payload("auto", c, self.plan, self.executor))

    def test_reference_must_match_exact_request(self):
        c = refs.TASKS[0]
        record = dict(id=c["id"], input_hash=bench.digest(self.data), split=c["split"],
                      flash="sol_medium", flash_lease="user_turn", flash_ms=1)
        self.assertEqual(refs.reference(record, c, self.data), record)
        for k, v in [("flash", "sol_max"), ("flash_lease", "always"), ("input_hash", "x"),
                     ("id", "another"), ("split", "fresh")]:
            with self.assertRaises(ValueError):
                refs.reference({**record, k: v}, c, self.data)

    def test_variants_only_reword_question(self):
        for profile in refs.PROFILES:
            data = refs.payload(profile, refs.TASKS[2], self.plan, self.executor)
            original = copy.deepcopy(data)
            for name in (*tune.VARIANTS, "compact"):
                if name == "compact" and profile == "local":
                    continue
                with self.subTest(profile=profile, variant=name):
                    if name.startswith("split-"):
                        body = tier_question(data, name.removeprefix("split-"))
                        options = {f"{tier}_{level}" for tier in choices(body)
                                   for level in choices(depth_question(data, tier))}
                    else:
                        body = bench.compact_text(data) if name == "compact" else prompt(data, name)
                        options = set(choices(body))
                    self.assertEqual(options, set(choices(data)))
                    self.assertEqual(body["state"], original["state"])
                    self.assertEqual(body["questions"]["lease"], original["questions"]["lease"])
                    self.assertEqual(data, original)

    def test_selected_prompts_have_one_pass_and_no_flash_input(self):
        for profile, variant in tune.SELECTED.items():
            data = refs.payload(profile, refs.TASKS[1], self.plan, self.executor)
            for label in choices(data):
                w = FixedWorker(label)
                result = tune.infer(w, data, variant)
                self.assertEqual(result["text"], label)
                self.assertEqual(result["passes"], 1)
                self.assertEqual(set(w.requests[0]), {"questions", "state"})
                self.assertEqual(w.requests[0]["state"], data["state"])

    def test_no_credit_for_errors_or_ineligible_answers(self):
        class Error:
            def infer(self, request):
                return {"error": "context_limit"}
        for worker in (FixedWorker("sol_xhigh"), Error()):
            with self.assertRaises(ValueError):
                tune.infer(worker, self.data, tune.SELECTED["auto"])

    def test_split_never_reads_reference(self):
        for labels, result in [(("astra", "medium"), "astra_medium"), (("sol", "low"), "sol_low")]:
            w = FixedWorker(*labels)
            row = tune.infer(w, self.data, "split-intent")
            self.assertEqual(row["text"], result)
            self.assertEqual(row["passes"], len(labels))
            self.assertEqual(row["tokens"], 12 * len(labels))
        with self.assertRaises(ValueError):
            tune.infer(FixedWorker("sol", "high"), self.data, "split-intent")

    def test_scores_effort_separately(self):
        a = dict(flash="sol_medium", text="local_medium", text_ms=3, tokens=123,
                 flash_lease="user_turn", text_lease="one_call")
        score = tune.group([a, dict(a, text="sol_high"), dict(a, text="sol_medium")])
        self.assertEqual((score["model"], score["effort"], score["both"], score["miss_sol"]),
                         (2, 2, 1, 1))
        self.assertEqual((score["same_sol"], score["exact_sol"]), (2, 1))
