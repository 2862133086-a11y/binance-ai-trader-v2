#!/usr/bin/env python3
"""Safely add only missing, reviewed altcoin-monitor modules to production.

Default is a read-only preflight. Existing files are never overwritten and no
files are deleted. The release commit is pinned to the reviewed PR #177 merge.
"""
from __future__ import annotations

import argparse
import grp
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

REPO = Path("/home/ubuntu/binance-ai-trader-v2")
APP = Path("/opt/binance-ai-trader-v2")
RELEASE = "0265327898ec55732e4ce530e11572381e1e5873"
GROUP = "binance-trader"
FILES = (
    "backend/strategy/altcoin_monitor.py",
    "backend/strategy/altcoin_scanner.py",
    "backend/strategy/altcoin_anomaly.py",
    "backend/market_data/binance_futures.py",
    "backend/market_data/kline_provider.py",
    "backend/market_data/data_validator.py",
    "backend/market_data/kline_integrity_checker.py",
    "backend/market_data/market_data_cache.py",
    "backend/market_data/http_client.py",
    "backend/security/redaction.py",
)


def git(*args: str) -> bytes:
    env = os.environ.copy()
    env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(REPO)})
    result = subprocess.run(
        ["git", "-C", str(REPO), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    return result.stdout


def safe_parent(path: Path) -> None:
    current = APP
    for part in path.relative_to(APP).parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise RuntimeError(f"拒绝经过符号链接目录：{current}")
        if not current.exists():
            current.mkdir(mode=0o750)
            os.chown(current, 0, grp.getgrnam(GROUP).gr_gid)
            os.chmod(current, 0o750)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="执行添加缺失文件；默认仅检查")
    args = parser.parse_args()

    if os.geteuid() != 0:
        raise RuntimeError("请使用 sudo 运行")
    if REPO.resolve(strict=True) != REPO or APP.resolve(strict=True) != APP:
        raise RuntimeError("仓库或部署目录路径异常")
    if not (REPO / ".git").exists():
        raise RuntimeError("源码目录不是Git工作区")
    try:
        git("merge-base", "--is-ancestor", RELEASE, "origin/main")
    except subprocess.CalledProcessError:
        raise RuntimeError("审核版本不是origin/main的祖先；拒绝同步") from None
    if grp.getgrnam(GROUP) is None:
        raise RuntimeError(f"缺少部署组：{GROUP}")

    plan = []
    conflicts = []
    for relative in FILES:
        source = git("show", f"{RELEASE}:{relative}")
        destination = APP / relative
        if destination.exists():
            if destination.is_symlink() or not destination.is_file():
                conflicts.append(f"{relative}: 目标不是普通文件")
            elif destination.read_bytes() == source:
                plan.append((relative, "已一致，跳过", source))
            else:
                conflicts.append(f"{relative}: 目标已存在但内容不同（不会覆盖）")
        else:
            plan.append((relative, "待新增", source))

    for relative, action, _ in plan:
        print(f"{action}: {relative}")
    if conflicts:
        print("发现冲突；未写入任何文件：", file=sys.stderr)
        for item in conflicts:
            print(f"- {item}", file=sys.stderr)
        return 2

    missing = [(p, data) for p, action, data in plan if action == "待新增"]
    if not args.apply:
        print(f"只读检查完成：{len(missing)}个文件待新增；未修改系统。")
        print("确认检查结果后，才使用相同命令并追加 --apply。")
        return 0
    if not missing:
        print("所有文件已存在且与审核版本一致；无需写入。")
        return 0

    gid = grp.getgrnam(GROUP).gr_gid
    for relative, data in missing:
        destination = APP / relative
        safe_parent(destination)
        fd, temporary = tempfile.mkstemp(prefix=".altcoin-sync-", dir=destination.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                os.fchown(stream.fileno(), 0, gid)
                os.fchmod(stream.fileno(), 0o640)
            # Hard-link creation is atomic and fails rather than replacing a file.
            os.link(temporary, destination, follow_symlinks=False)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        print(f"已新增（root:{GROUP} 0640）：{relative}")

    print(f"同步完成：新增{len(missing)}个文件；未覆盖或删除任何现有文件。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as error:
        print(f"拒绝执行：{error}", file=sys.stderr)
        raise SystemExit(1)
