"""Independent compact Flash choices and fixed ranges."""
import unittest

import clef_compact as compact
from effort_bounds import validate_bounds
from routing_policy import EFFORTS, MODEL_IDS


class CompactDecision(unittest.TestCase):
    def test_only_sol_and_astra_are_eligible_even_in_the_legacy_joint_schema(self):
        from jev_server import CLEF_MODES, clef_questions
        self.assertEqual(MODEL_IDS, {"sol": "gpt-6.2-sol", "astra": "gpt-6.3-astra"})
        bounds = validate_bounds({})
        for i, cap in enumerate(EFFORTS):
            self.assertEqual(compact.menus(bounds, cap), {tier: EFFORTS[:i+1] for tier in MODEL_IDS})
            questions = compact.questions(bounds, cap)
            self.assertEqual(set(questions["model"]["criteria"]), set(MODEL_IDS))
            self.assertEqual(set(questions), {"model", "effort", "lease"} if i else {"model", "lease"})
            for mode in CLEF_MODES:
                choices = clef_questions(mode, cap, bounds)["route"]["criteria"]
                self.assertEqual(set(choices), {tier + "_" + level for tier in MODEL_IDS for level in EFFORTS[:i+1]})

    def test_stale_lease_normalizes_to_sol_in_both_providers(self):
        from jev_server import execution_decision, LUNA, SOL
        for provider in ("jev", "clef"):
            result = execution_decision({"model": LUNA, "effort": "medium"}, provider,
                                        bounds=validate_bounds({}))
            self.assertEqual(result["model"], SOL)
            self.assertEqual(result["gate"], "retired_model")

    def test_incompatible_floors_are_rejected(self):
        with self.assertRaises(ValueError):
            compact.questions(validate_bounds({k: {"min": "high"} for k in MODEL_IDS}), "low")


    def test_compact_questions_and_conditional_answers_follow_both_ranges(self):
        for bounds in (validate_bounds({}),
                       {"astra": {"min": "low", "max": "high"}, "sol": {"min": "high", "max": "xhigh"}}):
            for cap in EFFORTS:
                questions = compact.questions(bounds, cap)
                menus = compact.menus(bounds, cap)
                self.assertEqual("model" in questions, len(menus) > 1)
                for tier, levels in menus.items():
                    self.assertEqual(compact.effort_field(menus, tier) in questions, len(levels) > 1)
                    for level in levels:
                        answers = {k: {"choice": next(iter(q["criteria"]))} for k, q in questions.items()}
                        if "model" in questions:
                            answers["model"]["choice"] = tier
                        if len(levels) > 1:
                            answers[compact.effort_field(menus, tier)]["choice"] = level
                        for name, answer in answers.items():
                            answer["probabilities"] = {k: int(answer["choice"] == k)
                                                       for k in questions[name]["criteria"]}
                        decision = compact.decision(answers, bounds, cap)
                        self.assertEqual((decision["model"], decision["effort"]),
                                         (MODEL_IDS[tier], level))
                        with self.assertRaises(ValueError):
                            compact.decision({**answers, "extra": {"choice": "astra"}}, bounds, cap)
