import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from wechat_cli.keys import common, scanner_macos


class KeyLoggingTests(unittest.TestCase):
    def test_python_scanner_does_not_log_keys_for_any_pattern(self):
        key = "ab" * 32
        salt = "cd" * 16
        patterns = (key, key + salt, key + "ef" * 8 + salt)
        for pattern in patterns:
            with self.subTest(length=len(pattern)):
                logs = []
                key_map = {}
                with patch.object(common, "verify_enc_key", return_value=True):
                    common.scan_memory_for_keys(
                        f"x'{pattern}'".encode(),
                        re.compile(b"x'([0-9a-fA-F]{64,192})'"),
                        [("message.db", "unused", 4096, salt, b"unused")],
                        {salt: ["message.db"]}, key_map, {salt}, 0, 1,
                        logs.append,
                    )
                self.assertEqual(key_map, {salt: key})
                self.assertNotIn(key, "\n".join(logs))
                self.assertTrue(any("FOUND" in line for line in logs))

    def test_macos_binary_output_never_reaches_logs_or_errors(self):
        key = "ab" * 32
        salt = "cd" * 16
        for produces_file in (True, False):
            with self.subTest(produces_file=produces_file), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                db_dir = root / "db_storage"
                db_dir.mkdir()
                destination = root / "saved_keys.json"
                if produces_file:
                    (root / "all_keys.json").write_text(json.dumps({
                        "message.db": {"enc_key": key, "salt": salt},
                    }), encoding="utf-8")
                result = SimpleNamespace(stdout=f"Key: {key}", stderr=f"Error: {key}")
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(scanner_macos, "_find_binary", return_value="unused"), \
                        patch.object(scanner_macos.subprocess, "run", return_value=result), \
                        contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    if produces_file:
                        self.assertEqual(scanner_macos.extract_keys(str(db_dir), str(destination)),
                                         {salt: key})
                        self.assertEqual(json.loads(destination.read_text())["message.db"]["enc_key"], key)
                    else:
                        with self.assertRaises(RuntimeError) as error:
                            scanner_macos.extract_keys(str(db_dir), str(destination))
                        self.assertNotIn(key, str(error.exception))
                self.assertNotIn(key, stdout.getvalue() + stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
