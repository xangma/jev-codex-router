"""Native profile, user configuration preservation and opt-in picker checks."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import threading

from unittest.mock import patch
import test_per_call_routing as routing

from clef_profile import codex_status, create_profile


class Profile(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home / "codex-router"
        self.state.mkdir()
        self.config = self.home / "config.toml"
        self.config.write_text('model = "gpt-6.3-astra"\n[model_providers.codex-router]\n'
                               'name = "Codex Router"\nbase_url = "http://127.0.0.1:4202/v1"\n'
                               'wire_api = "responses"\nrequires_openai_auth = true\n')
        self.catalog = self.state / "merged-models.json"
        self.model = {"slug": "jev/auto", "display_name": "Auto (Clef)", "visibility": "list"}
        self.catalog.write_text(json.dumps({"models": [self.model]}))

    def test_bypassed_picker_can_use_native_profile_without_default_changes(self):
        original = self.config.read_bytes()
        self.assertFalse(codex_status(self.home, self.state)["picker_ready"])
        for _ in range(2):
            create_profile(self.home, self.state, "xhigh")
        status = codex_status(self.home, self.state)
        self.assertTrue(status["profile_ready"])
        self.assertFalse(status["picker_ready"])
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual((self.home / "clef.config.toml").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            create_profile(self.home, self.state, "medium")

    def test_only_an_active_catalog_and_local_transport_make_picker_ready(self):
        self.config.write_text(f'model_catalog_json = {json.dumps(str(self.catalog))}\n' + self.config.read_text())
        self.assertFalse(codex_status(self.home, self.state)["picker_ready"])
        self.config.write_text('openai_base_url = "http://127.0.0.1:4202/v1"\n' + self.config.read_text())
        self.assertTrue(codex_status(self.home, self.state)["picker_ready"])
        self.catalog.write_text(json.dumps({"models": [{**self.model, "visibility": "hide"}]}))
        self.assertFalse(codex_status(self.home, self.state)["picker_ready"])
        with self.assertRaises(ValueError):
            create_profile(self.home, self.state, "high")

    def test_wrong_provider_is_rejected(self):
        self.config.write_text(self.config.read_text().replace("127.0.0.1", "external.invalid"))
        with self.assertRaises(ValueError):
            create_profile(self.home, self.state, "xhigh")
        self.assertFalse((self.home / "clef.config.toml").exists())

    def test_linked_profile_is_preserved(self):
        path = self.home / "clef.config.toml"
        path.symlink_to(self.config)
        with self.assertRaises(FileExistsError):
            create_profile(self.home, self.state, "xhigh")
        self.assertTrue(path.is_symlink())

    @unittest.skipUnless(shutil.which("codex"), "Codex CLI is optional")
    def test_real_cli_resolves_native_profile_catalog_in_temporary_home(self):
        env = {"HOME": str(self.home), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"],
               "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": "127.0.0.1"}

        def run(*args):
            return subprocess.run(["codex", *args], cwd=self.home, env=env, timeout=15,
                                  check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout
        if "<CONFIG_PROFILE_V2>" not in run("--help"):
            self.skipTest("Codex does not support named file profiles")
        model = json.loads(run("debug", "models", "--bundled"))["models"][0]
        self.catalog.write_text(json.dumps({"models": [{**model, **self.model}]}))
        create_profile(self.home, self.state, "xhigh")
        # Use a disposable local gateway. No user credentials or hosted executor.
        class Fixture(routing.Edge):
            payloads = []
            headers_seen = []
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            self.config.write_text('openai_base_url = "http://127.0.0.1:1/v1"\n'
                                   + self.config.read_text().replace(":4202", f":{server.server_port}")
                                   .replace("requires_openai_auth = true", "requires_openai_auth = false"))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                completed = routing.COMPLETED.replace(b'"usage":{', b'"usage":{"total_tokens":1010,')
                with patch.object(routing, "COMPLETED", completed):
                    run("exec", "-p", "clef", "--skip-git-repo-check", "--sandbox", "read-only",
                        "--ephemeral", "--json", "Reply OK")
            finally:
                server.shutdown()
        self.assertEqual(len(Fixture.payloads), 1)
        self.assertEqual(Fixture.payloads[0]["model"], "jev/auto")
        self.assertEqual(Fixture.payloads[0]["reasoning"]["effort"], "xhigh")
