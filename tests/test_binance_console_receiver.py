import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import scripts.binance_console_receiver as receiver


class ConsoleReceiverTests(unittest.TestCase):
    def _paths(self, root):
        incoming = root / "incoming"
        incoming.mkdir(mode=0o700)
        incoming.chmod(0o700)
        return incoming, incoming / "bundle.tar", incoming / "bundle.tar.part"

    def test_receives_bundle_and_invokes_fixed_installer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            incoming, bundle, partial = self._paths(root)
            stdout = SimpleNamespace(buffer=io.BytesIO())
            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"BINANCE_CONSOLE_INSTALL_SUCCESS\n")
            with (
                patch.object(receiver, "INCOMING", incoming),
                patch.object(receiver, "BUNDLE", bundle),
                patch.object(receiver, "PARTIAL", partial),
                patch.object(receiver.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())),
                patch.object(receiver.subprocess, "run", return_value=completed) as run,
                patch.object(receiver.sys, "stdout", stdout),
            ):
                self.assertEqual(receiver.receive(io.BytesIO(b"test-bundle")), 0)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", receiver.INSTALLER])
            self.assertIn(b"BINANCE_CONSOLE_INSTALL_SUCCESS", stdout.buffer.getvalue())
            self.assertFalse(bundle.exists())
            self.assertFalse(partial.exists())

    def test_rejects_existing_bundle_without_deleting_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            incoming, bundle, partial = self._paths(root)
            bundle.write_bytes(b"existing")
            with (
                patch.object(receiver, "INCOMING", incoming),
                patch.object(receiver, "BUNDLE", bundle),
                patch.object(receiver, "PARTIAL", partial),
                patch.object(receiver.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())),
            ):
                with self.assertRaises(FileExistsError):
                    receiver.receive(io.BytesIO(b"new-bundle"))
            self.assertEqual(bundle.read_bytes(), b"existing")
            self.assertFalse(partial.exists())

    def test_rejects_empty_bundle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            incoming, bundle, partial = self._paths(root)
            with (
                patch.object(receiver, "INCOMING", incoming),
                patch.object(receiver, "BUNDLE", bundle),
                patch.object(receiver, "PARTIAL", partial),
                patch.object(receiver.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())),
            ):
                with self.assertRaises(RuntimeError):
                    receiver.receive(io.BytesIO(b""))
            self.assertFalse(bundle.exists())
            self.assertFalse(partial.exists())

    def test_fixed_caddy_route_command_invokes_only_dedicated_wrapper(self):
        output = SimpleNamespace(buffer=io.BytesIO())
        with (
            patch.object(receiver.os, "geteuid", return_value=1234),
            patch.object(receiver.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1234)),
            patch.object(receiver, "_audit"),
            patch.dict(receiver.os.environ, {"SSH_ORIGINAL_COMMAND": "update-console-caddy-route"}),
            patch.object(receiver.subprocess, "run", return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=b"BINANCE_CONSOLE_CADDY_ROUTE_SUCCESS\\n")) as run,
            patch.object(receiver.sys, "stdout", output),
        ):
            self.assertEqual(receiver.main(), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", receiver.CADDY_ROUTE_UPDATER])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"})

    def test_rejects_unlisted_receiver_command(self):
        with (
            patch.object(receiver.os, "geteuid", return_value=1234),
            patch.object(receiver.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1234)),
            patch.object(receiver, "_audit"),
            patch.dict(receiver.os.environ, {"SSH_ORIGINAL_COMMAND": "sh -c id"}),
            patch.object(receiver.subprocess, "run") as run,
        ):
            self.assertEqual(receiver.main(), 1)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
