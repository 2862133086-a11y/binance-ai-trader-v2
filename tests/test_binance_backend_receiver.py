from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import scripts.binance_backend_receiver as receiver


class BackendReceiverTests(unittest.TestCase):
    def _incoming(self, root: Path) -> Path:
        path = root / "incoming"
        path.mkdir(mode=0o700)
        path.chmod(0o700)
        return path

    def _account(self):
        return SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())

    def test_receives_bundle_atomically_without_running_privileged_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            incoming = self._incoming(Path(temp))
            stdout = io.StringIO()
            with (
                patch.object(receiver.pwd, "getpwnam", return_value=self._account()),
                patch.object(receiver.sys, "stdout", stdout),
            ):
                self.assertEqual(receiver.receive(io.BytesIO(b"signed-bundle"), incoming), 0)
            self.assertEqual((incoming / receiver.BUNDLE_NAME).read_bytes(), b"signed-bundle")
            self.assertFalse((incoming / receiver.PARTIAL_NAME).exists())
            self.assertIn("BACKEND_BUNDLE_RECEIVED", stdout.getvalue())

    def test_refuses_existing_bundle_and_preserves_it(self):
        with tempfile.TemporaryDirectory() as temp:
            incoming = self._incoming(Path(temp))
            bundle = incoming / receiver.BUNDLE_NAME
            bundle.write_bytes(b"keep")
            with patch.object(receiver.pwd, "getpwnam", return_value=self._account()):
                with self.assertRaises(FileExistsError):
                    receiver.receive(io.BytesIO(b"new"), incoming)
            self.assertEqual(bundle.read_bytes(), b"keep")
            self.assertFalse((incoming / receiver.PARTIAL_NAME).exists())

    def test_rejects_empty_and_oversized_input(self):
        with tempfile.TemporaryDirectory() as temp:
            incoming = self._incoming(Path(temp))
            with patch.object(receiver.pwd, "getpwnam", return_value=self._account()):
                with self.assertRaises(RuntimeError):
                    receiver.receive(io.BytesIO(b""), incoming)
                with patch.object(receiver, "MAX_BUNDLE", 4):
                    with self.assertRaises(RuntimeError):
                        receiver.receive(io.BytesIO(b"12345"), incoming)
            self.assertFalse((incoming / receiver.BUNDLE_NAME).exists())
            self.assertFalse((incoming / receiver.PARTIAL_NAME).exists())

    def test_rejects_symlinked_incoming_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            real = self._incoming(root)
            alias = root / "alias"
            alias.symlink_to(real, target_is_directory=True)
            with patch.object(receiver.pwd, "getpwnam", return_value=self._account()):
                with self.assertRaises(OSError):
                    receiver.receive(io.BytesIO(b"data"), alias)
            self.assertEqual(list(real.iterdir()), [])

    def test_status_reader_returns_only_validated_sanitized_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            status_dir = Path(temp) / "status"
            status_dir.mkdir(mode=0o750)
            status_dir.chmod(0o750)
            receipt = {
                "status": "success",
                "commit": "a" * 40,
                "run_id": 123,
                "code": "BACKEND_RELEASE_ACTIVE",
                "updated_at": "2026-12-30T00:00:00Z",
            }
            status_path = status_dir / receiver.STATUS_NAME
            status_path.write_text(json.dumps(receipt, separators=(",", ":")), encoding="utf-8")
            status_path.chmod(0o640)
            with patch.object(receiver.pwd, "getpwnam", return_value=self._account()):
                self.assertEqual(
                    receiver.read_status(status_dir, expected_uid=os.getuid()),
                    receipt,
                )

    def test_status_reader_rejects_extra_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            status_dir = Path(temp) / "status"
            status_dir.mkdir(mode=0o750)
            status_dir.chmod(0o750)
            receipt = {
                "status": "success", "commit": "a" * 40, "run_id": 123,
                "code": "OK", "updated_at": "2026-12-30T00:00:00Z",
                "secret": "must-not-be-returned",
            }
            path = status_dir / receiver.STATUS_NAME
            path.write_text(json.dumps(receipt), encoding="utf-8")
            path.chmod(0o640)
            with patch.object(receiver.pwd, "getpwnam", return_value=self._account()):
                with self.assertRaisesRegex(RuntimeError, "schema"):
                    receiver.read_status(status_dir, expected_uid=os.getuid())


if __name__ == "__main__":
    unittest.main()
