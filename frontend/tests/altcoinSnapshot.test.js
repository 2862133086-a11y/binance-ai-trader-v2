import test from "node:test";
import assert from "node:assert/strict";
import { isValidAltcoinSnapshot, loadAltcoinSnapshot } from "../src/lib/altcoinSnapshot.js";

const v2 = {
  schema_version: 2, research_only: true, trading_enabled: false,
  results: [{ symbol: "BTCUSDT", underlying_type: "COIN", market: {} }],
};
const v3 = {
  schema_version: 3, model_version: "3.0", status: "success",
  snapshot_age_ms: 1000, research_only: true, trading_enabled: false,
  ranking_enabled: false, production_ranking_enabled: false, alerts_enabled: false,
  candidate_count: 1, ranking_eligible_count: 0, watchlist_count: 1,
  results: [{
    symbol: "ABCUSDT", market: {}, market_cap: { mapping_status: "verified" },
    data_quality: { passed: true }, score: { core_score: 45, ranking_eligible: false },
    admission: "watchlist",
  }],
};
const response = (status, payload) => ({
  status, ok: status >= 200 && status < 300,
  json: async () => payload,
});

test("uses V2.2 only when the dedicated V3 file is absent", async () => {
  const calls = [];
  const loaded = await loadAltcoinSnapshot(async (url) => {
    calls.push(url);
    return url.endsWith("v3.json") ? response(404) : response(200, v2);
  }, undefined);
  assert.equal(loaded.schema_version, 2);
  assert.deepEqual(calls, [
    "/research/v3/altcoin-research-v3.json",
    "/research/altcoin-research.json",
  ]);
});

test("prefers a valid dedicated V3 snapshot and preserves zero eligible candidates", async () => {
  const calls = [];
  const loaded = await loadAltcoinSnapshot(async (url) => {
    calls.push(url);
    return response(200, v3);
  }, undefined);
  assert.equal(loaded.schema_version, 3);
  assert.equal(loaded.ranking_eligible_count, 0);
  assert.equal(loaded.results[0].admission, "watchlist");
  assert.deepEqual(calls, ["/research/v3/altcoin-research-v3.json"]);
});

test("rejects stale V3 snapshots instead of silently falling back to V2.2", async () => {
  const stale = { ...v3, snapshot_age_ms: 600_001 };
  const calls = [];
  await assert.rejects(
    loadAltcoinSnapshot(async (url) => {
      calls.push(url);
      return response(200, stale);
    }, undefined),
    /格式、时效或安全标记无效/,
  );
  assert.deepEqual(calls, ["/research/v3/altcoin-research-v3.json"]);
});

test("does not fall back to V2.2 when V3 endpoint has a server error", async () => {
  const calls = [];
  await assert.rejects(
    loadAltcoinSnapshot(async (url) => {
      calls.push(url);
      return response(503);
    }, undefined),
    /V3研究快照暂不可用/,
  );
  assert.deepEqual(calls, ["/research/v3/altcoin-research-v3.json"]);
});

test("rejects V3 snapshots with unsafe flags", () => {
  assert.equal(isValidAltcoinSnapshot({ ...v3, production_ranking_enabled: true }), false);
  assert.equal(isValidAltcoinSnapshot({ ...v3, trading_enabled: true }), false);
  assert.equal(isValidAltcoinSnapshot({ ...v3, ranking_enabled: true }), false);
  assert.equal(isValidAltcoinSnapshot({ ...v3, results: [{ ...v3.results[0], symbol: "bad" }] }), false);
});

test("rejects malformed V2.2 payloads", () => {
  assert.equal(isValidAltcoinSnapshot({ ...v2, trading_enabled: true }), false);
  assert.equal(isValidAltcoinSnapshot({ ...v2, results: [{ ...v2.results[0], underlying_type: "TOKEN" }] }), false);
});
