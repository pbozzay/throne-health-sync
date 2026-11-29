"""Synthetic-only security tests; no real token or network access."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from throne_health_sync.errors import SafeError
from throne_health_sync.security import load_token, store_token, token_status, validate_token

TOKEN = "thr_pat_live_SYNTHETIC_NOT_A_REAL_CREDENTIAL"


class TokenTests(unittest.TestCase):
    def test_exact_validation(self):
        self.assertEqual(validate_token(TOKEN), TOKEN)
        for value in ("", " " + TOKEN, TOKEN + "\n", "thr_pat_test_abc", "thr_pat_live_", TOKEN + "\r\nX: a"):
            with self.subTest(value=value), self.assertRaises(SafeError):
                validate_token(value)

    def test_store_permissions_replace_and_load(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "auth" / "token"
            store_token(TOKEN, path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(load_token(path), TOKEN)
                self.assertTrue(token_status(path)["configured"])
            with self.assertRaises(SafeError):
                store_token(TOKEN, path)
            store_token(TOKEN + "2", path, replace=True)
            self.assertEqual(path.read_text(), TOKEN + "2")

    def test_insecure_and_symlink_files_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "token"
            path.write_text(TOKEN)
            path.chmod(0o644)
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(SafeError):
                load_token(path)
            path.chmod(0o600)
            link = Path(directory).resolve() / "link"
            link.symlink_to(path)
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(SafeError):
                load_token(link)
            with self.assertRaises(SafeError):
                store_token(TOKEN, link, replace=True)

    def test_environment_is_not_repaired_and_status_never_discloses(self):
        with patch.dict(os.environ, {"THRONE_TOKEN": TOKEN + "\n"}, clear=True):
            self.assertNotIn(TOKEN, str(token_status()))
            with self.assertRaises(SafeError):
                load_token()


if __name__ == "__main__":
    unittest.main()
