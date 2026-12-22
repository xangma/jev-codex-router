"""Exercise client installation without touching the real user profile."""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install


class Installation(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory(prefix="profile with spaces ")
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.bin = self.home / ".local/bin"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch("shutil.which", side_effect=lambda name: name))
        self.enterContext(patch("builtins.print"))

    def test_repeatable_and_standalone(self):
        for _ in range(2):
            install.main(["--adaptive"])
        mods = list((self.home / ".local/share/clef/claude-mods").iterdir())
        self.assertEqual(len(mods), 1)
        mod = mods[0]
        self.assertEqual(
            json.loads((mod / "hooks/hooks.json").read_text())["modules"], ["./register.js"]
        )
        self.assertTrue((mod / ".claude-plugin/plugin.json").is_file())
        hook = (mod / "hooks/register.js").read_text()
        self.assertIn(json.dumps(sys.executable), hook)
        self.assertIn(json.dumps(str(install.ROOT / "native_effort.py")), hook)
        for name in ("claude-adaptive", "agy-adaptive"):
            launcher = self.bin / name
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o700)
            result = subprocess.run([launcher, "--help"], capture_output=True, check=True)
            self.assertIn(b"--doctor", result.stdout)
        self.assertIn(str(mod), shlex.split((self.bin / "claude-adaptive").read_text()))

    def test_unrelated_launcher_blocks_pair_before_first_write(self):
        self.bin.mkdir(parents=True)
        target = self.bin / "agy-adaptive"
        target.write_text("unrelated\n" + install.MARKER)
        with self.assertRaises(RuntimeError):
            install.main(["--adaptive"])
        self.assertFalse((self.bin / "claude-adaptive").exists())
        self.assertTrue(target.read_text().startswith("unrelated"))

    def test_does_not_follow_old_temporary_symlink(self):
        self.bin.mkdir(parents=True)
        dest = self.home / "untouched"
        (self.bin / "agy-adaptive.install").symlink_to(dest)
        install.main(["--adaptive", "--antigravity"])
        self.assertFalse(dest.exists())
        self.assertFalse((self.bin / "claude-adaptive").exists())
