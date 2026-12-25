import pytest

from backend.risk.binance_tradfi_eligibility import evaluate_binance_tradfi_eligibility


def _evidence():
    return (
        {
            "source": "binance_account_verification",
            "verified": True,
            "product_eligible": True,
            "verified_region": "KR",
        },
        {
            "source": "binance_applicable_terms",
            "current": True,
            "product_scope": "TRADIFI_PERPETUAL",
        },
    )


def test_eligibility_requires_binance_account_verification_and_current_terms():
    account, terms = _evidence()
    result = evaluate_binance_tradfi_eligibility(
        account_verification=account, applicable_terms=terms,
    )
    assert result["eligible"] is True
    assert result["eligibility_basis"] == [
        "Binance account verification",
        "current applicable Binance product terms",
    ]
    assert result["network_location_used"] is False
    assert result["vpn_or_geolocation_circumvention_used"] is False
    assert result["automatic_trading_allowed"] is False


@pytest.mark.parametrize("account_change,terms_change", [
    ({"verified": False}, {}),
    ({"product_eligible": False}, {}),
    ({"verified_region": ""}, {}),
    ({}, {"current": False}),
    ({}, {"product_scope": "OTHER_PRODUCT"}),
])
def test_unverified_or_ineligible_account_and_terms_fail_closed(account_change, terms_change):
    account, terms = _evidence()
    account.update(account_change)
    terms.update(terms_change)
    result = evaluate_binance_tradfi_eligibility(
        account_verification=account, applicable_terms=terms,
    )
    assert result["eligible"] is False
    assert result["automatic_trading_allowed"] is False


def test_network_geolocation_cannot_be_used_as_eligibility_evidence():
    account, terms = _evidence()
    account["network_location_used"] = True
    result = evaluate_binance_tradfi_eligibility(
        account_verification=account, applicable_terms=terms,
    )
    assert result["eligible"] is False
    assert result["status"] == "rejected"


def test_missing_evidence_is_unknown_not_eligible():
    result = evaluate_binance_tradfi_eligibility(
        account_verification={}, applicable_terms={},
    )
    assert result["eligible"] is False
    assert result["status"] == "ineligible_or_unverified"
