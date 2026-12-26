#!/usr/bin/env python3
"""Safely sync the reviewed dashboard exporter into the isolated research copy.

Default mode is a read-only destination preflight. --apply backs up the existing
monitor and atomically replaces only that file plus the new public snapshot
module. No other application files, service units, or state are modified.
"""
from __future__ import annotations

import argparse
import grp
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO = Path("/home/ubuntu/binance-ai-trader-v2")
APP = Path("/opt/binance-altcoin-research")
STRATEGY = APP / "backend/strategy"
RELEASE = "1d083cd4a2a7e83c3d157d5c9c40597c191c6de5"
GROUP = "binance-altcoin-research"
PR_REF = "refs/pull/180/head"
FILES = (
    "backend/strategy/altcoin_monitor.py",
    "backend/strategy/altcoin_public_snapshot.py",
)
UNCHANGED_DEPENDENCIES = (
    "backend/strategy/altcoin_scanner.py",
    "backend/strategy/altcoin_anomaly.py",
    "backend/security/redaction.py",
)
BACKUP_ROOT = Path("/var/backups/binance-altcoin-research-dashboard")


def git(*args: str) -> bytes:
    env = os.environ.copy()
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": str(REPO),
        "GIT_CONFIG_KEY_1": "core.hooksPath",
        "GIT_CONFIG_VALUE_1": os.devnull,
    })
    result = subprocess.run(
        ["git", "-C", str(REPO), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    return result.stdout


def fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes, gid: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".altcoin-dashboard-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchown(stream.fileno(), 0, gid)
            os.fchmod(stream.fileno(), 0o640)
        os.replace(temporary_path, path)
        fsync_directory(path.parent)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="备份并原子更新两个指定模块")
    args = parser.parse_args()

    if os.geteuid() != 0:
        raise RuntimeError("请使用 sudo 运行")
    if not REPO.is_dir() or REPO.is_symlink() or REPO.resolve(strict=True) != REPO:
        raise RuntimeError("源码仓库路径不存在或不安全")
    if not (REPO / ".git").exists():
        raise RuntimeError("源码目录不是 Git 工作区")
    if not APP.is_dir() or APP.is_symlink() or APP.resolve(strict=True) != APP:
        raise RuntimeError("独立研究目录不存在或不安全")
    if not STRATEGY.is_dir() or STRATEGY.is_symlink() or STRATEGY.resolve(strict=True) != STRATEGY:
        raise RuntimeError("研究策略目录不存在或不安全")

    gid = grp.getgrnam(GROUP).gr_gid

    # Fetch only the PR ref; never checkout, reset, or modify the work tree.
    git("fetch", "--no-tags", "https://github.com/2862133086-a11y/binance-ai-trader-v2.git", PR_REF)
    git("merge-base", "--is-ancestor", RELEASE, "FETCH_HEAD")

    source_files = {name: git("show", f"{RELEASE}:{name}") for name in FILES}
    for name in UNCHANGED_DEPENDENCIES:
        expected = git("show", f"{RELEASE}:{name}")
        destination = APP / name
        if destination.is_symlink() or not destination.is_file():
            raise RuntimeError(f"依赖模块缺失或不是普通文件：{name}")
        if destination.read_bytes() != expected:
            raise RuntimeError(f"独立副本依赖与审核版本不一致，拒绝同步：{name}")

    monitor_path = APP / FILES[0]
    snapshot_path = APP / FILES[1]
    if monitor_path.is_symlink() or not monitor_path.is_file():
        raise RuntimeError("现有 altcoin_monitor.py 缺失或不是普通文件")
    if snapshot_path.exists():
        if snapshot_path.is_symlink() or not snapshot_path.is_file():
            raise RuntimeError("公开快照模块目标不是普通文件")
        if snapshot_path.read_bytes() != source_files[FILES[1]]:
            raise RuntimeError("公开快照模块已存在且内容不同；拒绝覆盖")

    old_monitor = monitor_path.read_bytes()
    monitor_changed = old_monitor != source_files[FILES[0]]
    snapshot_missing = not snapshot_path.exists()

    print(f"审核源码版本：{RELEASE}")
    print(f"PR 引用：{PR_REF}（审核版本必须是其祖先）")
    print(f"{FILES[0]}：{'备份后更新' if monitor_changed else '内容一致，跳过'}")
    print(f"{FILES[1]}：{'新增' if snapshot_missing else '内容一致，跳过'}")
    print("依赖核对：scanner / anomaly / redaction 一致")
    if not args.apply:
        print("只读预检完成；未修改研究副本、systemd、网站或扫描历史。")
        print("确认后才使用相同命令并追加 --apply。")
        return 0
    if not monitor_changed and not snapshot_missing:
        print("两个目标文件均已是审核版本；无需写入。")
        return 0

    backup_dir = None
    if monitor_changed:
        if BACKUP_ROOT.exists() and (BACKUP_ROOT.is_symlink() or not BACKUP_ROOT.is_dir() or BACKUP_ROOT.stat().st_uid != 0):
            raise RuntimeError("备份根目录不是安全的 root 目录")
        BACKUP_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(BACKUP_ROOT, 0o700)
        backup_dir = Path(tempfile.mkdtemp(prefix="release-", dir=BACKUP_ROOT))
        os.chmod(backup_dir, 0o700)
        backup_file = backup_dir / "altcoin_monitor.py.before"
        with backup_file.open("xb") as stream:
            stream.write(old_monitor)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(backup_file, 0, 0)
        os.chmod(backup_file, 0o600)
        fsync_directory(backup_dir)
        print(f"旧监控模块备份：{backup_file}")

    try:
        if monitor_changed:
            atomic_write(monitor_path, source_files[FILES[0]], gid)
            print("已原子更新 altcoin_monitor.py（root:研究组 0640）")
        if snapshot_missing:
            atomic_write(snapshot_path, source_files[FILES[1]], gid)
            print("已新增 altcoin_public_snapshot.py（root:研究组 0640）")
    except Exception:
        if snapshot_missing:
            try:
                snapshot_path.unlink(missing_ok=True)
                fsync_directory(snapshot_path.parent)
            except OSError as rollback_error:
                print(f"回滚公开快照模块失败：{rollback_error}", file=sys.stderr)
        if monitor_changed and backup_dir is not None:
            atomic_write(monitor_path, old_monitor, gid)
            print("更新失败：已回滚 altcoin_monitor.py", file=sys.stderr)
        raise

    print("同步完成：仅触及指定的两个策略模块；未删除或改动其他文件。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as error:
        print(f"拒绝执行：{error}", file=sys.stderr)
        raise SystemExit(1)
