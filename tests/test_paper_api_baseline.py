import os
from pathlib import Path

import pytest

from deploy.paper_api_baseline import BaselineError, create_baseline


def _source(root: Path):
    (root / "backend/api").mkdir(parents=True)
    (root / "backend/__init__.py").write_text("ROOT = True\n", encoding="utf-8")
    (root / "backend/api/server.py").write_text("MODE = 'paper_only'\n", encoding="utf-8")


def test_baseline_snapshot_creates_current_pointer_without_service_actions(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    _source(source)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o755)
    releases.chmod(0o755)
    monkeypatch.setattr("deploy.paper_api_baseline.os.geteuid", lambda: 0)
    monkeypatch.setattr("deploy.paper_api_baseline._current_service_contract", lambda: True)

    result = create_baseline(source, releases, expected_uid=os.getuid())

    assert result.is_dir()
    assert (result / "backend/api/server.py").read_text(encoding="utf-8") == "MODE = 'paper_only'\n"
    assert (releases / "current").is_symlink()
    assert (releases / "current").resolve() == result
    assert not (releases / "pending").exists()


def test_baseline_refuses_symlinked_backend_source(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    (target / "server.py").write_text("unsafe = True\n", encoding="utf-8")
    (source / "backend").symlink_to(target, target_is_directory=True)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o755)
    releases.chmod(0o755)
    monkeypatch.setattr("deploy.paper_api_baseline.os.geteuid", lambda: 0)
    monkeypatch.setattr("deploy.paper_api_baseline._current_service_contract", lambda: True)
    with pytest.raises(BaselineError, match="unavailable"):
        create_baseline(source, releases)


def test_baseline_refuses_to_replace_existing_current_pointer(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    _source(source)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o755)
    releases.chmod(0o755)
    (releases / "current").symlink_to("existing-release")
    monkeypatch.setattr("deploy.paper_api_baseline.os.geteuid", lambda: 0)
    monkeypatch.setattr("deploy.paper_api_baseline._current_service_contract", lambda: True)
    with pytest.raises(BaselineError, match="already exists"):
        create_baseline(source, releases, expected_uid=os.getuid())


def test_baseline_refuses_snapshot_when_running_service_is_not_the_expected_source(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    _source(source)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o755)
    releases.chmod(0o755)
    monkeypatch.setattr("deploy.paper_api_baseline.os.geteuid", lambda: 0)
    monkeypatch.setattr("deploy.paper_api_baseline._current_service_contract", lambda: False)
    with pytest.raises(BaselineError, match="service"):
        create_baseline(source, releases, expected_uid=os.getuid())
    assert not list(releases.iterdir())
