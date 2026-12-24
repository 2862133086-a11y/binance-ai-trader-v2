"""策略注册表CLI测试。"""

import json

from backend.strategy.registry_cli import main


def test_cli_creates_lists_promotes_and_rolls_back(tmp_path, capsys):
    database = tmp_path / "registry.sqlite3"
    config = tmp_path / "config.json"
    config.write_text('{"trend_short_period": 10}', encoding="utf-8")
    common = ["--database", str(database)]

    assert main(common + [
        "candidate", "--strategy-id", "trend",
        "--config-json", str(config), "--created-by", "research",
    ]) == 0
    created = json.loads(capsys.readouterr().out)["result"]
    assert created["version"] == 1

    assert main(common + [
        "promote", "--strategy-id", "trend", "--version", "1",
        "--approved-by", "operator", "--reason", "manual approval",
    ]) == 0
    capsys.readouterr()

    assert main(common + [
        "candidate", "--strategy-id", "trend",
        "--config-json", str(config), "--created-by", "research",
    ]) == 0
    capsys.readouterr()

    assert main(common + [
        "promote", "--strategy-id", "trend", "--version", "2",
        "--approved-by", "operator", "--expected-active-version", "1",
        "--reason", "new test version",
    ]) == 0
    capsys.readouterr()

    assert main(common + [
        "rollback", "--strategy-id", "trend", "--version", "1",
        "--approved-by", "operator", "--expected-active-version", "2",
        "--reason", "rollback test",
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
