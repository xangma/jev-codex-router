"""Offline controls for the public Clef benchmark. No network or model dependencies."""
import json
import tempfile
import unittest
from pathlib import Path

from calibrate_clef import digest, private_json
from prepare_public_effort import EFFORTS, beam_rows, jev_rows, project, step_messages
from public_effort_replay import VARIANTS, questions

try:
    import numpy as np
except ImportError:
    np = None
else:
    import calibrate_text as trainer
    import score_public_effort as score


def beam_case(task, category="code"):
    return {"id": task, "category": category, "prompt": "Use the provided helper.",
            "tests": "hidden tests", "answer": "solution", "tier": "hard"}


def runs(task):
    return [{"task_id": task, "effort": effort, "correct": i > 0,
             "completion_tokens": 10 * (i+1)} for i, effort in enumerate(EFFORTS)]


def demo(step, action, result, task="Fix a parser"):
    return f"TASK: {task}\n\nSTEPS SO FAR: {step}\n[{step}] ACTION: {action}\n    RESULT: {result}"


class PublicInputs(unittest.TestCase):
    def test_task_repair_and_tool_projection(self):
        src = {"task": "parser", "step": 1, "harness": "dsh", "p_hard": .9,
               "state": demo(1, "read()", "other run")}
        codex = dict(src, harness="codex", state=demo(1, 'exec_command("secret arg")',
                                                       "expected 3", "<environment_context>"))
        rows = list(jev_rows([src, codex], "max"))
        self.assertEqual(len(rows), 1)
        state, label = rows[0]
        self.assertEqual(state["task"], "Fix a parser")
        self.assertEqual(state["tool"], "exec_command")
        self.assertEqual(state["tool_result_tail"], "expected 3")
        self.assertEqual(state["step"], "tool_step")
        self.assertEqual(label["source"], "dsh")
        self.assertEqual(label["harness"], "codex")
        for field in ("p_hard", "other run", "secret arg", "harness", "environment_context"):
            self.assertNotIn(field, json.dumps(state))

    def test_no_missing_or_invalid_context(self):
        row = {"task": "parser", "step": 2, "harness": "codex", "p_hard": .1,
               "state": demo(2, "test()", "success")}
        self.assertFalse(list(jev_rows([row], "max")))
        with self.assertRaises(ValueError):
            step_messages("user", row["state"], 3)
        with self.assertRaises(ValueError):
            project([{"role": "user", "content": ""}], "max")

    def test_no_answer_key_in_prompt(self):
        rows = list(beam_rows([beam_case("code-example")], runs("code-example"), "max"))
        state, label = rows[0]
        self.assertEqual(state["task"], "Use the provided helper.")
        self.assertEqual(label["outcomes"]["medium"], [[1, 20]])
        self.assertEqual(set(state), {"step", "task", "effort_policy"})
        with self.assertRaises(ValueError):
            list(beam_rows([beam_case("a")], runs("a")[:-1], "max"))
        with self.assertRaises(ValueError):
            list(beam_rows([beam_case("a")], runs("b"), "max"))

    def test_menu_and_cap_consistency(self):
        for cap in ("xhigh", "max"):
            raw = questions(cap, "flash")
            self.assertEqual(raw, questions(cap, "text"))
            binary = questions(cap, "binary")
            self.assertEqual(binary["model"], raw["model"])
            self.assertEqual(binary["lease"], raw["lease"])
            self.assertEqual(binary["effort"]["criteria"],
                             {e: raw["effort"]["criteria"][e] for e in ("medium", "high")})
            for v in VARIANTS:
                asked = questions(cap, v)
                self.assertEqual(list(asked["effort"]["criteria"]), EFFORTS[:EFFORTS.index(cap)+1])
                self.assertEqual(asked["model"], raw["model"])
                self.assertEqual(asked["lease"], raw["lease"])
                self.assertEqual(set(asked["model"]["criteria"]), {"sol", "astra"})


@unittest.skipUnless(np is not None, "NumPy needed for offline calibration only")
class PublicScoring(unittest.TestCase):
    def test_calibration_does_not_see_held_out_references_or_outcomes(self):
        examples, folds = [], []
        for j, step in enumerate(("user_turn", "tool_step")):
            for i in range(12):
                p = {k: {v: 1/len(q["criteria"]) for v in q["criteria"]}
                     for k, q in questions("max", "text").items()}
                examples.append(trainer.Example(
                    {"task": str(j * 12 + i), "p_hard": .1, "outcomes": {}},
                    {"step": step, "task": "private input" + "!" * i, "tool": "bash"},
                    {"p": p, "effort": "low"},
                    {"model": "sol" if i < 6 else "astra", "effort": "low" if i < 6 else "high"}))
                folds.append(i % 3)
        expected, _ = trainer.crossfit(EFFORTS, examples, folds)
        fit = trainer.train(EFFORTS, examples)
        self.assertNotIn("private input", json.dumps(fit))
        for e in examples:
            e.label.update(p_hard=.99, outcomes={"high": [[0, 90]]})
        self.assertEqual(trainer.train(EFFORTS, examples), fit)
        for e, fold in zip(examples, folds):
            if fold == 0:
                e.flash.update(model="astra", effort="max")
        actual, _ = trainer.crossfit(EFFORTS, examples, folds)
        self.assertEqual(expected[::3], actual[::3])
        self.assertGreater(len(set(actual)), 1)
        examples[0].label["task"] = examples[1].label["task"]
        with self.assertRaisesRegex(ValueError, "split"):
            trainer.crossfit(EFFORTS, examples, folds)

    def test_unscaled_coefficients_match_the_offline_logistic_fit(self):
        x = np.random.default_rng(5).normal(size=(24, 3))
        x[:, 2] = .3
        y = x[:, 0] > .2
        w = np.ones(24)
        mean, scale, coef = score.fit_logistic(x, y, w)
        slopes = coef[1:] / scale
        logits = x @ slopes + (coef[0] - mean @ slopes)
        np.testing.assert_allclose(1/(1 + np.exp(-logits)), score.predict(x, y, x, w))

    def test_public_policy_ignores_teacher_effort(self):
        features = np.random.default_rng(6).normal(size=(30, 6))
        raw = np.arange(30) % 5
        for dataset in ("jev", "beam"):
            labels = [{"dataset": dataset, "task": str(i), "p_hard": float(i % 2),
                       "outcomes": {e: [[int(j > i % 3), 30]] for j, e in enumerate(EFFORTS)}}
                      for i in range(30)]
            first = score.crossfit(labels, EFFORTS, features, raw, raw=raw)["public"]
            other = score.crossfit(labels, EFFORTS, features, 4-raw, raw=raw)["public"]
            np.testing.assert_array_equal(first, other)
            if dataset == "jev":
                for before, after in zip(raw, first):
                    self.assertIn(after, {before, 2 if before < 2 else 1})

    def test_zero_paired_difference(self):
        labels = [{"dataset": "beam", "task": str(i),
                   "outcomes": {e: [[1, 30]] for e in EFFORTS}} for i in range(10)]
        choices = {"flash": np.arange(10) % 4, "text": np.arange(10) % 4}
        result = score.paired_intervals(labels, EFFORTS, choices, repeats=20)
        self.assertTrue(all(v == [0, 0] for v in result["flash"].values()))

    def test_outcomes_are_task_weighted(self):
        # Three attempts on an easier prompt must not triple its weight.
        a = {"dataset": "beam", "task": "a", "outcomes": {e: [[1, 20]]*3 for e in EFFORTS}}
        b = {"dataset": "beam", "task": "b", "outcomes": {e: [[0, 40]] for e in EFFORTS}}
        s = score.metrics([a, b], EFFORTS, np.array([0, 1]), np.array([2, 2]), np.ones(2, bool))
        self.assertEqual(s["pass_rate"], .5)
        self.assertEqual(s["tokens"], 30)
        self.assertEqual(s["severe"], 1)
        self.assertEqual(s["regret"], 0)

    def test_jev_boundary_and_task_weight(self):
        labels = [{"dataset": "jev", "task": t, "p_hard": p}
                  for t, p in (("a", .499), ("b", .5), ("b", .75), ("c", .8))]
        c = np.array([1, 1, 1, 2])
        stats = score.metrics(labels, EFFORTS, c, c, np.ones(4, bool))
        self.assertEqual(stats["steps"]["missed"], 2)
        self.assertAlmostEqual(stats["steps"]["balanced"], 2/3)
        self.assertAlmostEqual(stats["task_weighted"]["balanced"], .75)

    def test_crossfit_held_out_labels_do_not_affect_prediction(self):
        for dataset in ("jev", "beam"):
            labels = [{"dataset": dataset, "task": str(i//2), "p_hard": .2 if i % 2 else .9,
                       "outcomes": {e: [[int(i % 4 != j), 20]] for j, e in enumerate(EFFORTS)}}
                      for i in range(40)]
            f = score.folds(labels)
            self.assertEqual(set(f), set(range(5)))
            np.testing.assert_array_equal(f[::2], f[1::2])
            x = np.random.default_rng(9).normal(size=(len(labels), 4))
            y = np.arange(len(labels)) % 5
            first = score.crossfit(labels, EFFORTS, x, y)
            for i in np.flatnonzero(f == 2):
                labels[i]["p_hard"] = .99
                labels[i]["outcomes"] = {e: [[0, 1]] for e in EFFORTS}
                y[i] = 0
            second = score.crossfit(labels, EFFORTS, x, y)
            for method in first:
                np.testing.assert_array_equal(first[method][f == 2], second[method][f == 2])

    def test_replay_missing_mismatched_or_repeated_inputs_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"step": "user_turn", "task": "Translate"}
            key = digest(state)
            private_json(root/"inputs.json", {"cap": "max", "states": [state]})
            private_json(root/"targets.json", {"rows": [{"key": key, "task": "one"}]})

            def record(v):
                hashed = digest({"state": state, "questions": questions("max", v)})
                return json.dumps(dict(key=key, variant=v, input_hash=hashed,
                                       model="sol", effort="low")) + "\n"

            (root/"flash.jsonl").write_text(record("flash"))
            text = root/"text.jsonl"
            data = "".join(record(v) for v in VARIANTS if v != "flash")
            text.write_text(data)
            score.load(root)
            both = score.load(root, paired_only=True)[-1]
            text.write_text(record("text"))
            self.assertEqual(score.load(root, paired_only=True)[-1], both)
            self.assertEqual(set(both), {"text", "flash"})
            with self.assertRaises(ValueError):
                score.load(root)
            for bad in ("", data+data, data.replace('"input_hash": "', '"input_hash": "altered')):
                text.write_text(bad)
                with self.assertRaises(ValueError):
                    score.load(root)
                with self.assertRaises(ValueError):
                    score.load(root, paired_only=True)


if __name__ == "__main__":
    unittest.main()
