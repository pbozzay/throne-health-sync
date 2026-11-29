"""Real CLI subprocess executions against explicitly synthetic test transport."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import TOKEN

from throne_health_sync.cli import main

ROOT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.directory = self.base / "data"
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("THRONE_")}
        self.environment.update(THRONE_TOKEN_FILE=str(self.base / "no-token"), PYTHONPATH=str(ROOT / "src"))

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, scenario, *args, expected=0):
        result = subprocess.run([sys.executable, str(ROOT / "tests/cli_harness.py"), scenario, "--data-dir", str(self.directory), *args],
                                check=False, capture_output=True, text=True, env=self.environment, timeout=20)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected == 0:
            self.assertEqual(result.stderr, "")
            return json.loads(result.stdout)
        self.assertEqual(result.stdout, "")
        return json.loads(result.stderr)

    def test_actual_cli_smoke_all_key_commands(self):
        status = self.run_cli("offline", "status")
        self.assertFalse(status["cache"]["cache_exists"])
        self.assertFalse(self.directory.exists())
        self.assertFalse(self.run_cli("offline", "auth", "status")["configured"])
        self.assertEqual(self.run_cli("offline", "auth", "set", expected=2)["error"]["code"], "interactive_required")
        self.assertEqual(self.run_cli("me", "me")["id"], "synthetic-user")
        self.assertFalse(self.directory.exists())
        synced = self.run_cli("sync", "sync", "--all")
        self.assertEqual(synced["synced"], 1)
        self.assertEqual(self.run_cli("offline", "sessions", "--since", "30d", "--kind", "stool", "--limit", "1")["count"], 1)
        self.assertEqual(self.run_cli("offline", "summary", "--days", "7", "--timezone", "America/Denver")["current"]["recorded_sessions"], 0)
        self.assertEqual(self.run_cli("offline", "session", "SE-synthetic", expected=2)["error"]["code"], "detail_missing")
        refreshed = self.run_cli("refresh", "session", "SE-synthetic", "--refresh")
        self.assertEqual(refreshed["session"]["bathroomHabits"]["numberOfEvacuations"], "2")
        self.assertEqual(self.run_cli("offline", "session", "SE-synthetic")["session"]["id"], "SE-synthetic")
        self.assertEqual(self.run_cli("offline", "status")["cache"]["session_count"], 1)

    def test_subprocess_failed_attempt_redacted_and_atomic(self):
        self.run_cli("sync", "sync", "--since", "30d")
        failure = self.run_cli("failure", "sync", expected=2)
        self.assertNotIn("UNTRUSTED", str(failure))
        self.assertEqual(failure["error"]["code"], "http_401")
        status = self.run_cli("offline", "status")["cache"]
        self.assertEqual(status["session_count"], 1)
        self.assertEqual(status["last_failure"]["code"], "http_401")
        self.run_cli("sync", "sync", "--since", "30d")
        self.assertIsNone(self.run_cli("offline", "status")["cache"]["last_failure"])

    def test_cli_argument_validation_no_network_or_raw_echo(self):
        for args in (("sync", "--since", "0d"), ("sync", "--all", "--since", "30d"),
                     ("sync", "--start-after", "2026-11-01"), ("summary", "--days", "0"),
                     ("session", "../me", "--refresh"), ("--token", TOKEN),
                     ("sync", "--start-after", "2026-12-01T00:00:00Z")):
            result = self.run_cli("offline", *args, expected=2)
            self.assertNotIn(TOKEN, str(result))
        self.assertFalse(self.directory.exists())

    def test_auth_set_uses_hidden_input_only_with_tty(self):
        env = {"THRONE_TOKEN_FILE": str(self.base / "auth/token")}
        with patch.dict(os.environ, env, clear=True), patch("sys.stdin.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), patch("getpass.getpass", return_value=TOKEN) as hidden, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["auth", "set"]), 0)
            hidden.assert_called_once()
            self.assertNotIn(TOKEN, output.getvalue())
        self.assertEqual((self.base / "auth/token").read_text(), TOKEN)

    def test_module_entrypoint_offline(self):
        result = subprocess.run([sys.executable, "-m", "throne_health_sync", "--data-dir", str(self.directory), "status"],
                                check=False, capture_output=True, text=True, env=self.environment, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)["cache"]["cache_exists"])


if __name__ == "__main__":
    unittest.main()
