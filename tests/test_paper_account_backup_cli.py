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


def test_status_cli_shows_account_pause_active_orders_and_audit(tmp_path, capsys):
    database = tmp_path / "status.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "status-account", {"balance": 200, "position": None},
        expected_version=0,
    )
    store.register_order_with_intent(
        "status-order", "BTCUSDT", "BUY", 0.1,
        account_key="status-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    store.apply_event(
        "status-order", event_id="status-submit", status="SUBMITTED",
        expected_version=0, account_key="status-account",
    )
    control = store.get_account_control("status-account")
    store.set_account_trading_paused(
        "status-account", True, reason="status test",
        expected_version=control["version"], actor="test",
    )

    assert main([
        "status", "--database", str(database),
        "--account-key", "status-account",
    ]) == 0
    import json
    output = json.loads(capsys.readouterr().out)
    assert output["control"]["paused"] is True
    assert output["active_orders"][0]["order_id"] == "status-order"
    assert output["active_orders"][0]["intent_type"] == "OPEN"
    assert output["control_audit"][0]["reason"] == "status test"


def test_emergency_close_cli_closes_only_paper_position_with_explicit_confirmation(
    tmp_path, capsys, monkeypatch,
):
    import json
    import backend.trading.paper_account_backup as cli_module
    from backend.trading.paper_trader import PaperTrader

    database = tmp_path / "emergency.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="emergency-account",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    monkeypatch.setattr(
        cli_module, "get_futures_price",
        lambda symbol: {"status": "success", "symbol": symbol, "price": "110"},
    )

    assert main([
        "emergency-close", "--database", str(database),
        "--account-key", "emergency-account",
        "--confirm", "PAPER-EMERGENCY-CLOSE",
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "closed"
    assert PaperOrderStateStore(database).load_account_snapshot("emergency-account")["state"]["position"] is None
    orders = PaperOrderStateStore(database).list_orders(account_key="emergency-account")
    assert orders[-1].status == "FILLED"


def test_emergency_close_cli_requires_exact_confirmation_without_mutation(tmp_path, capsys, monkeypatch):
    import backend.trading.paper_account_backup as cli_module
    from backend.trading.paper_trader import PaperTrader

    database = tmp_path / "emergency-confirm.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="emergency-confirm",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    monkeypatch.setattr(
        cli_module, "get_futures_price",
        lambda symbol: {"status": "success", "symbol": symbol, "price": "110"},
    )

    assert main([
        "emergency-close", "--database", str(database),
        "--account-key", "emergency-confirm", "--confirm", "CLOSE",
    ]) == 2
    assert "确认口令不正确" in capsys.readouterr().err
    assert PaperOrderStateStore(database).load_account_snapshot("emergency-confirm")["state"]["position"] is not None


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



def _create_backup_with_open_intent(tmp_path):
    import sqlite3

    database = tmp_path / "intent-source.sqlite3"
    store = PaperOrderStateStore(database)
    store.register_order_with_intent(
        "backup-intent", "BTCUSDT", "BUY", 1,
        account_key="backup-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    backup = tmp_path / "intent-backup.sqlite3"
    store.backup_to(backup)
    return backup


def test_backup_verification_rejects_semantically_invalid_intent_with_valid_hash(tmp_path):
    import hashlib
    import json
    import sqlite3
    import pytest

    backup = _create_backup_with_open_intent(tmp_path)
    with sqlite3.connect(backup) as connection:
        payload = json.loads(connection.execute(
            "SELECT payload_json FROM paper_order_intents WHERE order_id=?",
            ("backup-intent",),
        ).fetchone()[0])
        payload["stop_loss"] = "not-a-number"
        encoded = json.dumps(
            payload, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        connection.execute(
            "UPDATE paper_order_intents SET payload_json=?, payload_hash=? WHERE order_id=?",
            (encoded, digest, "backup-intent"),
        )

    with pytest.raises(ValueError, match="stop_loss|数值"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_verification_rejects_order_intent_binding_mismatch(tmp_path):
    import sqlite3
    import pytest

    backup = _create_backup_with_open_intent(tmp_path)
    with sqlite3.connect(backup) as connection:
        connection.execute(
            "UPDATE paper_orders SET quantity=? WHERE order_id=?",
            (2, "backup-intent"),
        )

    with pytest.raises(ValueError, match="订单与持久化intent不一致"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_verification_rejects_broken_order_event_chain(tmp_path):
    import sqlite3
    import pytest

    database = tmp_path / "event-source.sqlite3"
    store = PaperOrderStateStore(database)
    store.register_order_with_intent(
        "event-chain-order", "BTCUSDT", "BUY", 1,
        account_key="event-chain-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    store.apply_event(
        "event-chain-order", event_id="event-chain-submit",
        status="SUBMITTED", event_time=2,
    )
    store.apply_event(
        "event-chain-order", event_id="event-chain-partial",
        status="PARTIALLY_FILLED", filled_quantity=0.5,
        average_fill_price=100, event_time=3,
    )
    backup = tmp_path / "event-backup.sqlite3"
    store.backup_to(backup)

    with sqlite3.connect(backup) as connection:
        connection.execute(
            "UPDATE paper_order_events SET from_status=? WHERE event_id=?",
            ("NEW", "event-chain-partial"),
        )

    with pytest.raises(ValueError, match="订单事件状态链"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_verification_rejects_order_version_event_count_drift(tmp_path):
    import sqlite3
    import pytest

    database = tmp_path / "event-count-source.sqlite3"
    store = PaperOrderStateStore(database)
    store.register_order_with_intent(
        "event-count-order", "BTCUSDT", "BUY", 1,
        account_key="event-count-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    store.apply_event(
        "event-count-order", event_id="event-count-submit",
        status="SUBMITTED", event_time=2,
    )
    backup = tmp_path / "event-count-backup.sqlite3"
    store.backup_to(backup)

    with sqlite3.connect(backup) as connection:
        connection.execute(
            "DELETE FROM paper_order_events WHERE order_id=?",
            ("event-count-order",),
        )

    with pytest.raises(ValueError, match="订单版本与成交事件链数量不一致"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_verification_rejects_non_finite_snapshot_json(tmp_path):
    import sqlite3
    import pytest

    database = tmp_path / "non-finite.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "non-finite", {"balance": 200, "position": None}, expected_version=0,
    )
    backup = tmp_path / "non-finite-backup.sqlite3"
    store.backup_to(backup)

    with sqlite3.connect(backup) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            ('{"balance":NaN,"position":null}', "non-finite"),
        )

    with pytest.raises(ValueError, match="非标准数值|非有限数值"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_verification_rejects_overflowing_snapshot_json(tmp_path):
    import sqlite3
    import pytest

    database = tmp_path / "overflow.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "overflow", {"balance": 200, "position": None}, expected_version=0,
    )
    backup = tmp_path / "overflow-backup.sqlite3"
    store.backup_to(backup)

    with sqlite3.connect(backup) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            ('{"balance":1e999,"position":null}', "overflow"),
        )

    with pytest.raises(ValueError, match="非有限数值"):
        PaperOrderStateStore.verify_backup(backup)


def test_restore_rejects_corrupt_backup_without_creating_destination(tmp_path):
    import sqlite3
    import pytest

    store = PaperOrderStateStore(tmp_path / "source.sqlite3")
    store.save_account_snapshot(
        "restore-corrupt", {"balance": 200, "position": None}, expected_version=0,
    )
    backup = tmp_path / "corrupt-backup.sqlite3"
    store.backup_to(backup)
    with sqlite3.connect(backup) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            ('{"balance":NaN}', "restore-corrupt"),
        )

    destination = tmp_path / "must-not-exist.sqlite3"
    with pytest.raises(ValueError, match="非标准数值|非有限数值"):
        PaperOrderStateStore.restore_to_new_path(backup, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".must-not-exist.sqlite3.*.tmp"))


def test_backup_rejects_symlink_source_and_destination(tmp_path):
    import pytest

    real_database = tmp_path / "real.sqlite3"
    store = PaperOrderStateStore(real_database)
    store.save_account_snapshot("symlink", {"balance": 200}, expected_version=0)

    source_link = tmp_path / "source-link.sqlite3"
    source_link.symlink_to(real_database)
    with pytest.raises(ValueError, match="符号链接"):
        PaperOrderStateStore._copy_database_atomically(
            source_link, tmp_path / "backup.sqlite3",
        )

    backup = tmp_path / "backup.sqlite3"
    store.backup_to(backup)
    destination_link = tmp_path / "destination-link.sqlite3"
    destination_link.symlink_to(tmp_path / "not-created.sqlite3")
    with pytest.raises(ValueError, match="符号链接"):
        PaperOrderStateStore.restore_to_new_path(backup, destination_link)
    assert not (tmp_path / "not-created.sqlite3").exists()


def test_backup_rejects_symlinked_parent_directory(tmp_path):
    import pytest

    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    store = PaperOrderStateStore(real_dir / "source.sqlite3")
    store.save_account_snapshot("parent-link", {"balance": 200}, expected_version=0)

    linked_dir = tmp_path / "linked-dir"
    linked_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接目录"):
        store.backup_to(linked_dir / "backup.sqlite3")


def test_backup_publication_never_overwrites_racing_destination(tmp_path, monkeypatch):
    import os
    import pytest

    store = PaperOrderStateStore(tmp_path / "source.sqlite3")
    store.save_account_snapshot("race", {"balance": 200}, expected_version=0)
    destination = tmp_path / "raced.sqlite3"
    original_link = os.link

    def create_target_then_link(source, target):
        destination.write_bytes(b"created by concurrent process")
        return original_link(source, target)

    monkeypatch.setattr(os, "link", create_target_then_link)
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        store.backup_to(destination)
    assert destination.read_bytes() == b"created by concurrent process"
