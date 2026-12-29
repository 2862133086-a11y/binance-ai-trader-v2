#!/usr/bin/env python3
"""Compatibility entry point for the packaged V3 public publisher."""
import json

from backend.market_data.v3_public_publisher import PublishBlocked, publish_v3_snapshot


if __name__ == "__main__":
    try:
        print(json.dumps(publish_v3_snapshot(), sort_keys=True))
    except PublishBlocked as exc:
        raise SystemExit(f"V3_PUBLIC_PUBLISH_BLOCKED: {exc}")
