from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from scripts import paper_api_release_receiver as receiver


def test_receive_writes_one_fixed_bundle_and_invokes_only_installer(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    bundle = incoming / "bundle.tar"
    partial = incoming / "bundle.tar.part"
    monkeypatch.setattr(receiver, "INCOMING", incoming)
    monkeypatch.setattr(receiver, "BUNDLE", bundle)
    monkeypatch.setattr(receiver, "PARTIAL", partial)
    monkeypatch.setattr(receiver, "_check_incoming", lambda: None)
    calls = []
    monkeypatch.setattr(
        receiver, "_run_fixed_wrapper",
        lambda wrapper, timeout: calls.append((wrapper, timeout)) or 0,
    )
    assert receiver.receive(BytesIO(b"signed-bundle")) == 0
    assert calls == [(receiver.INSTALLER, 120)]
    assert not bundle.exists()
    assert not partial.exists()


def test_receive_rejects_empty_or_oversized_input(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    monkeypatch.setattr(receiver, "INCOMING", incoming)
    monkeypatch.setattr(receiver, "BUNDLE", incoming / "bundle.tar")
    monkeypatch.setattr(receiver, "PARTIAL", incoming / "bundle.tar.part")
    monkeypatch.setattr(receiver, "_check_incoming", lambda: None)
    import pytest
    with pytest.raises(RuntimeError, match="empty"):
        receiver.receive(BytesIO(b""))
    monkeypatch.setattr(receiver, "MAX_BUNDLE", 3)
    with pytest.raises(RuntimeError, match="transfer limit"):
        receiver.receive(BytesIO(b"four"))
    assert not (incoming / "bundle.tar").exists()
    assert not (incoming / "bundle.tar.part").exists()


def test_main_rejects_any_unlisted_ssh_command(monkeypatch, capsys):
    monkeypatch.setattr(receiver.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1234))
    monkeypatch.setattr(receiver.os, "geteuid", lambda: 1234)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "id")
    assert receiver.main() == 1
    assert "PAPER_API_DEPLOY_REJECTED" in capsys.readouterr().err


def test_main_prepare_command_calls_only_fixed_receiver(monkeypatch, capsys):
    monkeypatch.setattr(receiver.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1234))
    monkeypatch.setattr(receiver.os, "geteuid", lambda: 1234)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", receiver.PREPARE_COMMAND)
    monkeypatch.setattr(receiver, "receive", lambda stream: 0)
    monkeypatch.setattr(receiver, "_audit", lambda *args: None)
    assert receiver.main() == 0
    assert "PAPER_API_RELEASE_PREPARED" in capsys.readouterr().out


def test_main_activation_command_rejects_payload_and_calls_fixed_wrapper(monkeypatch, capsys):
    monkeypatch.setattr(receiver.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1234))
    monkeypatch.setattr(receiver.os, "geteuid", lambda: 1234)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", receiver.ACTIVATE_COMMAND)
    monkeypatch.setattr(receiver.sys, "stdin", SimpleNamespace(buffer=BytesIO(b"payload")))
    monkeypatch.setattr(receiver, "_audit", lambda *args: None)
    assert receiver.main() == 1
    assert "PAPER_API_DEPLOY_FAILED" in capsys.readouterr().err
