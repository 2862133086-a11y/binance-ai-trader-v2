"""策略注册表CLI测试。"""

import json

from backend.strategy.registry_cli import main


def test_cli_creates_lists_promotes_and_rolls_back(tmp_path, capsys, monkeypatch):
    database = tmp_path / "registry.sqlite3"
    config = tmp_path / "config.json"
    config.write_text('{"trend_short_period": 10}', encoding="utf-8")
    common = ["--database", str(database)]
    monkeypatch.setenv(
        "PAPER_STRATEGY_APPROVER_KEYS",
        json.dumps({"operator": "operator-approval-secret-" + "x" * 32}),
    )

    def sign(action, version, expected, reason):
        args = common + [
            "sign-approval", "--action", action,
            "--strategy-id", "trend", "--version", str(version),
            "--approved-by", "operator", "--reason", reason,
        ]
        if expected is not None:
            args += ["--expected-active-version", str(expected)]
        assert main(args) == 0
        return json.loads(capsys.readouterr().out)["result"]["approval_signature"]

    assert main(common + [
        "candidate", "--strategy-id", "trend",
        "--config-json", str(config), "--created-by", "research",
    ]) == 0
    created = json.loads(capsys.readouterr().out)["result"]
    assert created["version"] == 1

    signature = sign("promote", 1, None, "manual approval")
    assert main(common + [
        "promote", "--strategy-id", "trend", "--version", "1",
        "--approved-by", "operator", "--reason", "manual approval",
        "--approval-signature", signature,
    ]) == 0
    capsys.readouterr()

    assert main(common + [
        "candidate", "--strategy-id", "trend",
        "--config-json", str(config), "--created-by", "research",
    ]) == 0
    capsys.readouterr()

    signature = sign("promote", 2, 1, "new test version")
    assert main(common + [
        "promote", "--strategy-id", "trend", "--version", "2",
        "--approved-by", "operator", "--expected-active-version", "1",
        "--reason", "new test version", "--approval-signature", signature,
    ]) == 0
    capsys.readouterr()

    signature = sign("rollback", 1, 2, "rollback test")
    assert main(common + [
        "rollback", "--strategy-id", "trend", "--version", "1",
        "--approved-by", "operator", "--expected-active-version", "2",
        "--reason", "rollback test", "--approval-signature", signature,
    ]) == 0
    capsys.readouterr()


def test_cli_rejects_duplicate_json_keys(tmp_path, capsys):
    database = tmp_path / "registry.sqlite3"
    config = tmp_path / "config.json"
    config.write_text('{"x":1,"x":2}', encoding="utf-8")
    result = main([
        "--database", str(database),
        "candidate", "--strategy-id", "trend",
        "--config-json", str(config), "--created-by", "research",
    ])
    assert result == 1
    assert "重复键" in capsys.readouterr().out
