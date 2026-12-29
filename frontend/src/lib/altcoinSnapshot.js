export function isValidAltcoinSnapshot(payload) {
  const validRows = Array.isArray(payload?.results)
    && payload.results.length <= 20
    && payload.results.every((item) => (
      item !== null && typeof item === "object" && !Array.isArray(item)
      && typeof item.symbol === "string" && /^[A-Z0-9]{1,26}USDT$/.test(item.symbol)
      && item.market !== null && typeof item.market === "object" && !Array.isArray(item.market)
      && (payload.schema_version === 2
        ? item.underlying_type === "COIN"
        : payload.schema_version === 3
          && item.score !== null && typeof item.score === "object"
          && item.data_quality !== null && typeof item.data_quality === "object"
          && item.market_cap !== null && typeof item.market_cap === "object")
    ));
  if (
    ![2, 3].includes(payload?.schema_version)
    || !validRows
    || payload.trading_enabled !== false
    || payload.research_only !== true
  ) return false;
  if (payload.schema_version === 3) {
    return payload.status === "success"
      && Number.isFinite(payload.snapshot_age_ms)
      && payload.snapshot_age_ms >= 0
      && payload.snapshot_age_ms <= 600_000
      && payload.ranking_enabled === false
      && payload.production_ranking_enabled === false
      && payload.alerts_enabled === false;
  }
  return true;
}

export async function loadAltcoinSnapshot(fetchImpl, signal) {
  const options = { cache: "no-store", redirect: "error", signal };
  const v3Response = await fetchImpl("/research/v3/altcoin-research-v3.json", options);
  let payload;
  if (v3Response.status === 404) {
    // Keep V2.2 active until a dedicated V3 snapshot has been published.
    const v2Response = await fetchImpl("/research/altcoin-research.json", options);
    if (!v2Response.ok) throw new Error(`研究快照暂不可用（HTTP ${v2Response.status}）`);
    payload = await v2Response.json();
  } else {
    if (!v3Response.ok) throw new Error(`V3研究快照暂不可用（HTTP ${v3Response.status}）`);
    payload = await v3Response.json();
  }
  if (!isValidAltcoinSnapshot(payload)) {
    throw new Error("研究快照格式、时效或安全标记无效");
  }
  return payload;
}
