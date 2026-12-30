#!/usr/bin/env python3
"""Build a bounded, deterministic Ed25519-signed V3 research release."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
FILES = [
    "backend/__init__.py",
    "backend/strategy/__init__.py",
    "backend/market_data/binance_v3_research_runtime.py",
    "backend/market_data/binance_v3_research_pipeline.py",
    "backend/market_data/binance_v3_universe.py",
    "backend/market_data/coingecko_market_cap.py",
    "backend/market_data/binance_v3_collector.py",
    "backend/market_data/binance_depth_websocket.py",
    "backend/market_data/binance_futures.py",
    "backend/market_data/order_book_sync.py",
    "backend/market_data/order_book_history.py",
    "backend/market_data/v3_public_snapshot.py",
    "backend/market_data/v3_public_publisher.py",
    "backend/market_data/data_validator.py",
    "backend/market_data/http_client.py",
    "backend/market_data/kline_provider.py",
    "backend/market_data/kline_integrity_checker.py",
    "backend/market_data/market_data_cache.py",
    "backend/market_data/__init__.py",
    "backend/strategy/altcoin_anomaly_score_v3.py",
    "backend/strategy/altcoin_anomaly_v3_assembler.py",
    "backend/strategy/altcoin_anomaly_v3_btc.py",
    "backend/strategy/altcoin_anomaly_v3_data.py",
    "backend/strategy/altcoin_anomaly_v3_funding.py",
    "backend/strategy/altcoin_anomaly_v3_ma.py",
    "backend/strategy/altcoin_anomaly_v3_mtf.py",
    "backend/strategy/altcoin_anomaly_v3_oi.py",
    "backend/strategy/altcoin_anomaly_v3_orderbook.py",
    "backend/strategy/altcoin_anomaly_v3_price.py",
    "backend/strategy/altcoin_anomaly_v3_quality.py",
    "backend/strategy/altcoin_anomaly_v3_shadow.py",
    "backend/strategy/altcoin_anomaly_v3_volatility.py",
    "deploy/systemd/binance-v3-research.service"
]
MAX_FILE = 512 * 1024
MAX_TOTAL = 4 * 1024 * 1024
MAX_ARCHIVE = 2 * 1024 * 1024
SCHEMA = "binance-v3-research-release-v2"


def canonical_json(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--signing-key", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if len(args.commit) != 40 or any(c not in "0123456789abcdef" for c in args.commit):
        raise SystemExit("invalid commit SHA")
    if args.run_id <= 0:
        raise SystemExit("invalid workflow run id")

    members = []
    total = 0
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        for relative in FILES:
            path = ROOT / relative
            if path.is_symlink() or not path.is_file():
                raise SystemExit(f"unsafe or missing source: {relative}")
            data = path.read_bytes()
            if not data or len(data) > MAX_FILE:
                raise SystemExit(f"invalid source size: {relative}")
            total += len(data)
            if total > MAX_TOTAL:
                raise SystemExit("release exceeds uncompressed size limit")
            info = tarfile.TarInfo(relative)
            info.size = len(data)
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
            members.append({
                "path": relative,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
            })

    tar_bytes = archive_buffer.getvalue()
    if not tar_bytes or len(tar_bytes) > MAX_ARCHIVE:
        raise SystemExit("compressed archive exceeds limit")
    manifest = {
        "schema": SCHEMA,
        "commit": args.commit,
        "workflow_run_id": args.run_id,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "archive_sha256": hashlib.sha256(tar_bytes).hexdigest(),
        "file_count": len(members),
        "total_bytes": total,
        "files": members,
    }
    manifest_bytes = canonical_json(manifest)
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output) as temporary:
        temp = Path(temporary)
        (temp / "manifest.json").write_bytes(manifest_bytes)
        (temp / "research.tar.gz").write_bytes(tar_bytes)
        subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-inkey", str(args.signing_key),
             "-rawin", "-in", str(temp / "manifest.json"), "-out", str(temp / "manifest.sig")],
            check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        )
        for name in ("manifest.json", "manifest.sig", "research.tar.gz"):
            os.replace(temp / name, args.output / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
