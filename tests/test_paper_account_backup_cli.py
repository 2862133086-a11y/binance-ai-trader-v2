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
