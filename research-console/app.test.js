import test from "node:test";
import assert from "node:assert/strict";
import { validateSnapshot } from "./app.js";

const valid = () => ({
  schema_version: 2,
  research_only: true,
  trading_enabled: false,
  scanned_at: "2026-12-28T10:00:00Z",
  results: [{
    symbol: "BTCUSDT",
    underlying_type: "COIN",
    market: { last_price: 90000 },
  }],
});

test("accepts a bounded COIN-only research snapshot", () => {
  assert.equal(validateSnapshot(valid()).results[0].symbol, "BTCUSDT");
});

test("rejects snapshots without research-only safety flags", () => {
  const snapshot = valid();
  snapshot.trading_enabled = true;
  assert.throws(() => validateSnapshot(snapshot), /安全标记/);
});

test("rejects non-COIN instruments instead of silently rendering them", () => {
  const snapshot = valid();
  snapshot.results[0].underlying_type = "STOCK";
  assert.throws(() => validateSnapshot(snapshot), /非 COIN/);
});

test("rejects malformed symbols and non-object market context", () => {
  const badSymbol = valid();
  badSymbol.results[0].symbol = "../BTCUSDT";
  assert.throws(() => validateSnapshot(badSymbol), /非 COIN/);
  const badMarket = valid();
  badMarket.results[0].market = [];
  assert.throws(() => validateSnapshot(badMarket), /非 COIN/);
});

test("rejects oversized result lists and malformed timestamps", () => {
  const oversized = valid();
  oversized.results = Array.from({ length: 21 }, (_, i) => ({
    symbol: `COIN${i}USDT`, underlying_type: "COIN", market: {},
  }));
  assert.throws(() => validateSnapshot(oversized), /数量/);
  const badTime = valid();
  badTime.scanned_at = "not-a-timestamp";
  assert.throws(() => validateSnapshot(badTime), /扫描时间/);
});


test("rejects timestamps too far in the future", () => {
  const snapshot = valid();
  snapshot.scanned_at = new Date(Date.now() + 5 * 60_000).toISOString();
  assert.throws(() => validateSnapshot(snapshot), /未来/);
});

test("reads response streams with a strict byte limit", async () => {
  const { readBoundedResponse } = await import("./app.js");
  const encoder = new TextEncoder();
  const ok = new Response(encoder.encode('{"ok":true}'));
  assert.equal(await readBoundedResponse(ok), '{"ok":true}');
  const tooLarge = new Response(encoder.encode("x".repeat(32)));
  await assert.rejects(() => readBoundedResponse(tooLarge, 16), /大小限制/);
});

test("rejects oversized declared content-length before reading the body", async () => {
  const { readBoundedResponse } = await import("./app.js");
  const oversized = new Response("small", {
    headers: { "content-length": "32" },
  });
  await assert.rejects(() => readBoundedResponse(oversized, 16), /大小限制/);
});

test("accepts a numeric content-length within the configured limit", async () => {
  const { readBoundedResponse } = await import("./app.js");
  const response = new Response('{"ok":true}', {
    headers: { "content-length": "11" },
  });
  assert.equal(await readBoundedResponse(response, 16), '{"ok":true}');
});
