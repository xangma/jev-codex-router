"""User-editable ranges and the picker ceiling must agree at execution time."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import effort_bounds as bounds


class EffortBounds(unittest.TestCase):
    def test_old_luna_pin_is_discarded_without_touching_sol_or_disk(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "old.json"
            original = json.dumps({"luna": {"min": "max"}, "sol": {"max": "high"}})
            path.write_text(original)
            self.assertEqual(bounds.load_bounds(path), bounds.validate_bounds({"sol": {"max": "high"}}))
            self.assertEqual(path.read_text(), original)
            with self.assertRaises(ValueError):
                bounds.write_bounds({"luna": {"min": "max"}}, path)

    def test_missing_file_permits_astra_low_without_creating_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bounds.json"
            value = bounds.load_bounds(path)
            self.assertEqual(bounds.allowed_efforts("astra", value), ["low", "medium", "high", "xhigh", "max"])
            self.assertEqual(bounds.allowed_efforts("sol", value, "low"), ["low"])
            self.assertFalse(path.exists())

    def test_partial_settings_and_native_model_ids(self):
        value = bounds.validate_bounds({"astra": {"min": "high", "max": "xhigh"}})
        self.assertEqual(bounds.allowed_efforts(bounds.ASTRA, value), ["high", "xhigh"])
        self.assertEqual(bounds.clamp_effort(bounds.ASTRA, "low", value), "high")
        self.assertEqual(bounds.clamp_effort(bounds.ASTRA, "max", value), "xhigh")
        self.assertEqual(bounds.allowed_efforts(bounds.SOL, value, "medium"), ["low", "medium"])

    def test_sol_floor_above_picker_ceiling_disables_sol(self):
        value = bounds.validate_bounds({"sol": {"min": "high"}})
        self.assertEqual(bounds.allowed_efforts("sol", value, "low"), [])
        with self.assertRaises(ValueError):
            bounds.clamp_effort("sol", "high", value, "low")

    def test_rejects_invalid_settings(self):
        for value in ([], {"other": {}}, {"astra": []}, {"astra": {"floor": "high"}},
                      {"astra": {"min": "high", "max": "medium"}},
                      {"sol": {"max": "ultra"}}, {"astra": {"min": None}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bounds.validate_bounds(value)

    def test_reload_and_invalid_config_do_not_silently_use_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bounds.json"
            with mock.patch.dict(os.environ, {"CLEF_EFFORT_BOUNDS_FILE": str(path)}):
                bounds.write_bounds({"astra": {"min": "low"}})
                self.assertEqual(bounds.allowed_efforts("astra", bounds.load_bounds())[0], "low")
                bounds.write_bounds({"astra": {"min": "high"}})
                self.assertEqual(bounds.allowed_efforts("astra", bounds.load_bounds())[0], "high")
                path.write_text("{broken")
                with self.assertRaises(ValueError):
                    bounds.load_bounds()

    def test_cli_rejects_inverted_ranges_without_overwriting_valid_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bounds.json"
            command = [sys.executable, str(Path(bounds.__file__)), "--file", str(path)]
            result = subprocess.run([*command, "set", "--astra-min", "high", "--astra-max", "xhigh"],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            original = path.read_bytes()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            result = subprocess.run([*command, "set", "--astra-max", "medium"], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), original)
            result = subprocess.run([*command, "show"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["bounds"]["astra"]["min"], "high")
            result = subprocess.run([*command, "reset"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["bounds"], bounds.DEFAULT_BOUNDS)


if __name__ == "__main__":
    unittest.main()
