from backend.trading.paper_account_backup import main
from backend.trading.paper_order_state import PaperOrderStateStore


def test_backup_cli_backup_verify_and_restore(tmp_path, capsys):
    database = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup.sqlite3"
    restored = tmp_path / "restored.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "cli-account", {"balance": 200, "position": None}, expected_version=0,
    )

    assert main(["backup", "--database", str(database), "--output", str(backup)]) == 0
    backup_output = capsys.readouterr().out
    assert '"valid": true' in backup_output

    assert main(["verify", "--backup", str(backup)]) == 0
    verify_output = capsys.readouterr().out
    assert '"account_count": 1' in verify_output

    assert main([
        "restore", "--backup", str(backup), "--destination", str(restored),
    ]) == 0
    restore_output = capsys.readouterr().out
    assert str(restored) in restore_output
    assert PaperOrderStateStore(restored).load_account_snapshot("cli-account")["state"]["balance"] == 200


def test_cli_pause_and_resume_append_control_audit_events(tmp_path, capsys):
    database = tmp_path / "audit.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "audit-account", {"balance": 200, "position": None},
        expected_version=0,
    )

    assert main([
        "pause", "--database", str(database),
        "--account-key", "audit-account", "--reason", "audit pause",
    ]) == 0
    capsys.readouterr()
    assert main([
        "resume", "--database", str(database),
        "--account-key", "audit-account",
    ]) == 0
    capsys.readouterr()

    events = store.list_account_control_events("audit-account")
    assert [event["version"] for event in events] == [2, 1]
    assert all(event["actor"] == "cli" for event in events)
    assert events[1]["reason"] == "audit pause"

    backup = tmp_path / "audit-backup.sqlite3"
    backup_result = store.backup_to(backup)
    assert backup_result["control_event_count"] == 2
    restored = PaperOrderStateStore.restore_to_new_path(
        backup, tmp_path / "audit-restored.sqlite3",
    )
    assert len(restored.list_account_control_events("audit-account")) == 2


def test_backup_cli_refuses_missing_source_and_existing_restore_destination(tmp_path, capsys):
    missing = tmp_path / "missing.sqlite3"
    output = tmp_path / "backup.sqlite3"
    assert main(["backup", "--database", str(missing), "--output", str(output)]) == 2
    assert "数据库不存在" in capsys.readouterr().err

    store = PaperOrderStateStore(tmp_path / "source.sqlite3")
    backup = tmp_path / "backup.sqlite3"
    store.backup_to(backup)
    destination = tmp_path / "existing.sqlite3"
    destination.write_bytes(b"do not overwrite")
    assert main([
        "restore", "--backup", str(backup), "--destination", str(destination),
    ]) == 2
    assert "目标文件已存在" in capsys.readouterr().err
    assert destination.read_bytes() == b"do not overwrite"


def test_cli_emergency_pause_works_during_live_lease_but_resume_is_fenced(tmp_path, capsys):
    database = tmp_path / "paper.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "cli-pause-account", {"balance": 200, "position": None},
        expected_version=0,
    )
    assert store.acquire_account_lease(
        "cli-pause-account", "live-worker", ttl_seconds=60,
    )

    assert main([
        "pause", "--database", str(database),
        "--account-key", "cli-pause-account", "--reason", "emergency stop",
    ]) == 0
    pause_output = capsys.readouterr().out
    assert '"paused": true' in pause_output

    assert main([
        "resume", "--database", str(database),
        "--account-key", "cli-pause-account",
    ]) == 2
    assert "租约" in capsys.readouterr().err

    assert store.release_account_lease("cli-pause-account", "live-worker")
    assert main([
        "resume", "--database", str(database),
        "--account-key", "cli-pause-account",
    ]) == 0
    assert '"paused": false' in capsys.readouterr().out
