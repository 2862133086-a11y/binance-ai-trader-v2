"""策略注册表CLI：创建候选、列版本、登记实验和人工晋级/回滚。"""

import argparse
import json
from pathlib import Path

from backend.strategy.registry import StrategyRegistry


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON包含重复键：{key}")
        result[key] = value
    return result


def _load_object(path, label):
    try:
        with Path(path).expanduser().open("r", encoding="utf-8") as stream:
            value = json.load(
                stream,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=lambda item: (_ for _ in ()).throw(
                    ValueError(f"非法JSON常量：{item}")
                ),
            )
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"{label}文件读取失败：{error}") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label}文件必须包含JSON对象")
    return value


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="人工审批策略版本注册表")
    parser.add_argument(
        "--database", default="data/strategy_registry.sqlite3",
        help="SQLite策略注册表路径",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    candidate = sub.add_parser("candidate", help="登记不可变候选参数")
    candidate.add_argument("--strategy-id", required=True)
    candidate.add_argument("--config-json", required=True)
    candidate.add_argument("--created-by", required=True)
    candidate.add_argument("--notes", default="")

    listing = sub.add_parser("list", help="列出策略版本和当前激活版本")
    listing.add_argument("--strategy-id", required=True)

    promote = sub.add_parser("promote", help="人工批准并激活候选版本")
    promote.add_argument("--strategy-id", required=True)
    promote.add_argument("--version", type=int, required=True)
    promote.add_argument("--approved-by", required=True)
    promote.add_argument("--expected-active-version", type=int)
    promote.add_argument("--reason", required=True)
    promote.add_argument("--approval-signature", required=True)

    rollback = sub.add_parser("rollback", help="人工批准回滚到历史版本")
    rollback.add_argument("--strategy-id", required=True)
    rollback.add_argument("--version", type=int, required=True)
    rollback.add_argument("--approved-by", required=True)
    rollback.add_argument("--expected-active-version", type=int, required=True)
    rollback.add_argument("--reason", required=True)
    rollback.add_argument("--approval-signature", required=True)

    approval = sub.add_parser("sign-approval", help="由已配置审批人密钥签署单次晋级/回滚请求")
    approval.add_argument("--action", choices=["promote", "rollback"], required=True)
    approval.add_argument("--strategy-id", required=True)
    approval.add_argument("--version", type=int, required=True)
    approval.add_argument("--approved-by", required=True)
    approval.add_argument("--expected-active-version", type=int)
    approval.add_argument("--reason", required=True)

    experiment = sub.add_parser("experiment", help="绑定策略版本登记实验结果")
    experiment.add_argument("--strategy-id", required=True)
    experiment.add_argument("--version", type=int, required=True)
    experiment.add_argument("--dataset-sha256", required=True)
    experiment.add_argument("--metrics-json", required=True)
    experiment.add_argument("--created-by", required=True)
    experiment.add_argument("--notes", default="")

    experiments = sub.add_parser("experiments", help="列出策略实验")
    experiments.add_argument("--strategy-id", required=True)
    experiments.add_argument("--version", type=int)

    args = parser.parse_args(argv)
    needs_approval_secret = args.command in {"sign-approval", "promote", "rollback"}
    registry = StrategyRegistry(
        args.database,
        approver_keys=None if needs_approval_secret else {},
    )
    try:
        if args.command == "candidate":
            result = registry.register_candidate(
                args.strategy_id,
                _load_object(args.config_json, "config"),
                created_by=args.created_by,
                notes=args.notes,
            )
        elif args.command == "list":
            result = {
                "active": registry.get_active(args.strategy_id),
                "versions": registry.list_versions(args.strategy_id),
                "audit_events": registry.list_audit_events(args.strategy_id),
            }
        elif args.command == "promote":
            result = registry.promote(
                args.strategy_id, args.version,
                approved_by=args.approved_by,
                expected_active_version=args.expected_active_version,
                reason=args.reason,
                approval_signature=args.approval_signature,
            )
        elif args.command == "rollback":
            result = registry.rollback(
                args.strategy_id, args.version,
                approved_by=args.approved_by,
                expected_active_version=args.expected_active_version,
                reason=args.reason,
                approval_signature=args.approval_signature,
            )
        elif args.command == "sign-approval":
            result = {
                "action": args.action,
                "approval_signature": registry.create_approval_signature(
                    args.action, args.strategy_id, args.version,
                    approved_by=args.approved_by,
                    expected_active_version=args.expected_active_version,
                    reason=args.reason,
                ),
            }
        elif args.command == "experiment":
            result = registry.record_experiment(
                args.strategy_id, args.version, args.dataset_sha256,
                _load_object(args.metrics_json, "metrics"),
                created_by=args.created_by,
                notes=args.notes,
            )
        else:
            result = registry.list_experiments(
                args.strategy_id, version=args.version,
            )
    except (ValueError, RuntimeError) as error:
        print(json.dumps({"status": "error", "reason": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": "success", "result": result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
