"""当前版本的运行模式强制约束。

项目尚未实现经过审计的真实下单链路，因此任何非 paper 模式都必须拒绝启动。
"""
import logging
import os


def enforce_paper_only_mode(environ=None):
    """仅允许 paper 模式；拒绝 testnet/live 等未实现模式。"""
    values = os.environ if environ is None else environ
    mode = values.get("TRADING_MODE", "paper")
    if not isinstance(mode, str) or mode.strip().lower() != "paper":
        raise RuntimeError(
            "当前版本仅支持 TRADING_MODE=paper；"
            "testnet/live 模式尚未实现，已拒绝启动"
        )

    live_enabled = values.get("LIVE_TRADING_ENABLED", "false")
    if not isinstance(live_enabled, str) or live_enabled.strip().lower() not in {
        "0", "false", "no", "off", ""
    }:
        raise RuntimeError(
            "当前版本禁止 LIVE_TRADING_ENABLED；已拒绝启动"
        )
    logging.getLogger("backend.security.runtime_mode").info(
        "运行模式：PAPER（仅模拟交易；实盘交易已禁用）"
    )
    return "paper"
