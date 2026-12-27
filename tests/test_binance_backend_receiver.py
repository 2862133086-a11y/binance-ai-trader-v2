from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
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

    def test_receives_bundle_and_invokes_only_fixed_installer(self):
        with tempfile.TemporaryDirectory() as temp:
            incoming = self._incoming(Path(temp))
            stdout = SimpleNamespace(buffer=io.BytesIO())
            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"BACKEND_INSTALL_SUCCESS\n")
            with (
                patch.object(receiver.pwd, "getpwnam", return_value=self._account()),
                patch.object(receiver.subprocess, "run", return_value=completed) as run,
                patch.object(receiver.sys, "stdout", stdout),
            ):
                self.assertEqual(receiver.receive(io.BytesIO(b"signed-bundle"), incoming), 0)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", receiver.INSTALLER])
            self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"})
            self.assertIn(b"BACKEND_INSTALL_SUCCESS", stdout.buffer.getvalue())
            self.assertFalse((incoming / receiver.BUNDLE_NAME).exists())
            self.assertFalse((incoming / receiver.PARTIAL_NAME).exists())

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

    def test_installer_failure_is_reported_and_bundle_is_cleaned(self):
        with tempfile.TemporaryDirectory() as temp:
            incoming = self._incoming(Path(temp))
            failed = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"")
            with (
                patch.object(receiver.pwd, "getpwnam", return_value=self._account()),
                patch.object(receiver.subprocess, "run", return_value=failed),
            ):
                with self.assertRaisesRegex(RuntimeError, "installer rejected"):
                    receiver.receive(io.BytesIO(b"signed-bundle"), incoming)
            self.assertEqual(list(incoming.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
