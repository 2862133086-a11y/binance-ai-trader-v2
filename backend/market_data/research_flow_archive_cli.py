"""Import normalized research-flow JSONL records into the append-only archive."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

from backend.market_data.archive_activity_guard import DEFAULT_ACTIVITY_LOCK_DATABASE
from backend.market_data.research_flow_archive import ResearchFlowArchiveStore


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(
        description="归档已规范化的链上资金流/钱包归因/强平研究记录（不联网、不交易）"
    )
    parser.add_argument("--input-jsonl", required=True)
    parser.add_argument("--database", default=os.environ.get(
        "RESEARCH_FLOW_ARCHIVE_DB_PATH", "data/research_flow_archive.sqlite3"
    ))
    parser.add_argument("--activity-lock-database", default=DEFAULT_ACTIVITY_LOCK_DATABASE)
    args = parser.parse_args(argv)
    path = Path(args.input_jsonl).expanduser()
    if not path.is_file():
        print(json.dumps({"status": "error", "reason": "input file not found"}))
        return 2
    store = ResearchFlowArchiveStore(
        args.database, activity_lock_database=args.activity_lock_database,
    )
    inserted = duplicates = rejected = 0
    rejection_reasons = {}
    rejected_reasons = []
    with path.open("r", encoding="utf-8") as source_file:
        for line_number, line in enumerate(source_file, start=1):
            if not line.strip():
                continue
            if len(line) > 1_000_000:
                rejected += 1
                rejected_reasons.append({"line": line_number, "reason": "line_too_large"})
                continue
            try:
                record = json.loads(line)
                result = store.append(record)
                if result["status"] == "inserted":
                    inserted += 1
                else:
                    duplicates += 1
            except (ValueError, TypeError, KeyError) as error:
                rejected += 1
                rejected_reasons.append({
                    "line": line_number, "reason": str(error)[:200],
                })
            except RuntimeError:
                rejected += 1
                rejected_reasons.append({
                    "line": line_number, "reason": "archive_activity_lock_unavailable",
                })
                break
            except sqlite3.Error:
                rejected += 1
                rejected_reasons.append({
                    "line": line_number, "reason": "archive_storage_error",
                })
                break
    integrity = store.verify_integrity()
    report = {
        "status": "success" if rejected == 0 and integrity["valid"] else "partial",
        "inserted": inserted, "duplicates": duplicates, "rejected": rejected,
        "rejected_reasons": rejected_reasons, "integrity": integrity, "network_access": False,
        "order_submission_enabled": False, "trading_authorized": False,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
