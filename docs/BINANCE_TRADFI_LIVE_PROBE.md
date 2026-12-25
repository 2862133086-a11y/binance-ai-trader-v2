# Binance USD-M TradFi live catalog probe

This is a read-only public-data capture. It does not use API keys, account
endpoints, signed requests, order endpoints, or trading credentials.

## Run from an environment permitted to access Binance

```bash
python -m backend.market_data.binance_tradfi_live_probe \
  --output data/binance-tradfi-live-candidates.json
```

The report records the official `/fapi/v1/exchangeInfo` response time, the
observed time, and candidate contracts restricted to perpetual contract types
with USDT quote, margin, and settlement fields.

## Interpret the result

- `status=captured`: a public response was received and schema-validated.
- `status=blocked_by_source_region_policy` with HTTP 451: the source refused
  the request from that environment. This is not an empty catalog and does not
  prove that no eligible contract exists.
- `classification_values_verified=false`: candidate fields have not yet been
  independently verified against Binance's current product taxonomy.
- `automatic_trading_allowed=false` and `paper_only=true` are invariant.

A captured candidate is not an approved instrument. Before adding any symbol
to a verified subscription manifest, independently confirm its contract type,
underlying type/subtype, trading status, USDT quote/margin/settlement fields,
and current exchange leverage brackets. Do not change the evidence flag by
editing a request payload. Keep the original report and SHA-256 digest as
audit evidence.

If the source returns HTTP 451, do not use a proxy, alternate jurisdiction, or
spoofed source identity to evade the restriction. Retry only from an
environment that is independently authorized to access the official endpoint.
