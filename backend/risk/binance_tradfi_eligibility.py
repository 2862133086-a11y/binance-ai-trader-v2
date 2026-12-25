"""Fail-closed TradFi product eligibility based only on Binance account verification and terms.

This module does not inspect IP geolocation, VPN state, device location or
network routing. It does not call private Binance endpoints.
"""
from __future__ import annotations


def evaluate_binance_tradfi_eligibility(
    *, account_verification: dict, applicable_terms: dict,
    product_code: str = "TRADIFI_PERPETUAL",
) -> dict:
    if not isinstance(account_verification, dict) or not isinstance(applicable_terms, dict):
        return {
            "status": "unknown", "eligible": False,
            "reason": "Binance account verification and applicable terms evidence are required",
            "automatic_trading_allowed": False, "paper_only": True,
        }
    required_account = {
        "source": "binance_account_verification",
        "verified": True,
        "product_eligible": True,
    }
    required_terms = {
        "source": "binance_applicable_terms",
        "current": True,
        "product_scope": product_code,
    }
    for field, expected in required_account.items():
        if account_verification.get(field) != expected:
            return {
                "status": "ineligible_or_unverified", "eligible": False,
                "reason": f"account verification evidence does not satisfy {field}",
                "automatic_trading_allowed": False, "paper_only": True,
            }
    for field, expected in required_terms.items():
        if applicable_terms.get(field) != expected:
            return {
                "status": "ineligible_or_unverified", "eligible": False,
                "reason": f"applicable terms evidence does not satisfy {field}",
                "automatic_trading_allowed": False, "paper_only": True,
            }
    region = account_verification.get("verified_region")
    if not isinstance(region, str) or not region.strip() or region != region.strip().upper():
        return {
            "status": "ineligible_or_unverified", "eligible": False,
            "reason": "verified Binance account region is missing or invalid",
            "automatic_trading_allowed": False, "paper_only": True,
        }
    if account_verification.get("network_location_used") is True:
        return {
            "status": "rejected", "eligible": False,
            "reason": "network location is not valid account eligibility evidence",
            "automatic_trading_allowed": False, "paper_only": True,
        }
    return {
        "status": "verified_eligible", "eligible": True,
        "verified_region": region,
        "product_code": product_code,
        "eligibility_basis": [
            "Binance account verification",
            "current applicable Binance product terms",
        ],
        "network_location_used": False,
        "vpn_or_geolocation_circumvention_used": False,
        "automatic_trading_allowed": False,
        "paper_only": True,
    }
