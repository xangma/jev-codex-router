import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))
import calibration_review as review
import calibrate_clef as calibration
from routing_policy import LUNA  # Historical receipts only


class ReviewPacketTests(unittest.TestCase):
    def test_identity_is_only_in_separate_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = root / "campaign"
            case = calibration.SMOKE_CASES[0]
            calibration.private_json(campaign / "plan.json", {"fixture_sha256": calibration.digest([case]), "campaign_sha256": "a"})
            calibration.private_json(campaign / "fixtures.json", [case])
            trial = campaign / f"rename-{LUNA}-low-0"
            trial.mkdir()
            calibration.materialize(case, trial / "workspace-snapshot")
            calibration.private_text(trial / "events.jsonl", json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Finished " + str(trial)}}))
            calibration.private_json(trial / "result.json", {"case_id": "rename", "model": LUNA,
                "effort": "low", "repeat": 0, "campaign_sha256": "a", "turns": [{"turn": 0}]})
            output = root / "blind"
            self.assertEqual(review.prepare(campaign, output), 1)
            packet = json.loads((output / "packets.json").read_text())["packets"][0]
            self.assertNotIn("model", packet)
            self.assertNotIn("effort", packet)
            self.assertNotIn("success", packet)
            self.assertEqual(packet["assistant_text"], "Finished <trial>")
            self.assertNotIn(LUNA, json.dumps(packet))
            mapping = json.loads((output / "mapping.json").read_text())["mapping"]
            self.assertEqual(mapping[packet["artifact_id"]]["model"], LUNA)
            self.assertEqual((output / "packets.json").stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                review.prepare(campaign, output)

    def test_symlinks_are_not_read_even_inside_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "link").symlink_to("/etc/passwd")
            with self.assertRaises(ValueError):
                review.files_at(workspace)

    def test_overlarge_artifact_is_not_silently_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "file").write_text("x" * (128 * 1024 + 1))
            with self.assertRaises(ValueError):
                review.files_at(workspace)


if __name__ == "__main__":
    unittest.main()
