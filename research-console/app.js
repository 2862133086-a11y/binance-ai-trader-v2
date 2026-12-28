const SNAPSHOT_URL = "/research/altcoin-research.json";
const MAX_BYTES = 256 * 1024;
const MAX_AGE_MS = 5 * 60 * 1000;
const SYMBOL_PATTERN = /^[A-Z0-9]{1,26}USDT$/;

export function validateSnapshot(snapshot) {
  if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) {
    throw new Error("快照不是有效对象");
  }
  if (snapshot.schema_version !== 2 || snapshot.research_only !== true || snapshot.trading_enabled !== false) {
    throw new Error("快照版本或只读安全标记不符合要求");
  }
  if (!Array.isArray(snapshot.results) || snapshot.results.length > 20) {
    throw new Error("研究结果数量或格式无效");
  }
  if (typeof snapshot.scanned_at !== "string" || !Number.isFinite(Date.parse(snapshot.scanned_at))) {
    throw new Error("扫描时间无效");
  }
  if (Date.parse(snapshot.scanned_at) > Date.now() + 60_000) {
    throw new Error("扫描时间在未来，已拒绝不可信快照");
  }
  for (const item of snapshot.results) {
    if (!item || typeof item !== "object" || Array.isArray(item)
      || typeof item.symbol !== "string" || !SYMBOL_PATTERN.test(item.symbol)
      || item.underlying_type !== "COIN"
      || !item.market || typeof item.market !== "object" || Array.isArray(item.market)) {
      throw new Error("发现非 COIN 合约或无效研究记录，已拒绝整份快照");
    }
  }
  return snapshot;
}

function number(value, digits = 2) {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString("zh-CN", { maximumFractionDigits: digits })
    : "—";
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = String(value);
  return node;
}

function metric(label, value) {
  const wrapper = element("div", "metric");
  wrapper.append(element("span", "", label), element("strong", "", value));
  return wrapper;
}

function renderCard(item) {
  const card = element("article", "coin-card");
  const head = element("div", "coin-head");
  head.append(element("span", "symbol", item.symbol));
  const score = item.anomaly_v2?.status === "success"
    ? item.anomaly_v2.anomaly_score : item.anomaly_score;
  head.append(element("span", "score", `异动评分 ${number(score, 1)}`));
  card.append(head);
  card.append(element("div", "coin-meta", `方向：${item.anomaly_v2?.direction || "unknown"} · 阶段：${item.stage || "unknown"}`));
  const metrics = element("div", "metrics");
  metrics.append(
    metric("最新价格", number(item.market.last_price, 6)),
    metric("24h 涨跌幅", `${number(item.market.price_change_percent)}%`),
    metric("成交额", number(item.market.quote_volume, 0)),
  );
  card.append(metrics);
  const signals = element("div", "signals");
  if (item.alert === true) signals.append(element("span", "signal alert", "异动提醒"));
  if (item.early_move_detected === true) signals.append(element("span", "signal", "早期异动"));
  if (item.pump_detected === true) signals.append(element("span", "signal", "快速拉升"));
  if (item.exhaustion_signal === true) signals.append(element("span", "signal", "衰竭信号"));
  if (item.reversal_confirmed === true) signals.append(element("span", "signal", "反转确认"));
  if (!signals.childElementCount) signals.append(element("span", "signal muted", "暂无已确认信号"));
  card.append(signals);
  return card;
}

function render(snapshot) {
  const results = document.querySelector("#results");
  const message = document.querySelector("#message");
  const query = document.querySelector("#search").value.trim().toUpperCase();
  const rows = snapshot.results.filter((item) => item.symbol.includes(query));
  results.replaceChildren(...rows.map(renderCard));
  message.hidden = rows.length > 0;
  message.textContent = snapshot.results.length === 0
    ? "当前快照没有符合条件的研究结果。"
    : "没有找到匹配的币种。";
  document.querySelector("#scan-status").textContent = snapshot.status || "unknown";
  document.querySelector("#scanned-count").textContent = number(snapshot.scanned, 0);
  document.querySelector("#alert-count").textContent = number(snapshot.alert_count, 0);
  document.querySelector("#result-count").textContent = number(snapshot.results.length, 0);
  const scannedAt = new Date(snapshot.scanned_at);
  document.querySelector("#updated").textContent = `扫描时间：${scannedAt.toLocaleString("zh-CN", { hour12: false })}`;
  const age = Date.now() - scannedAt.getTime();
  const freshness = document.querySelector("#freshness");
  const connection = document.querySelector("#connection");
  if (age < -60_000) {
    freshness.textContent = "时间异常：扫描时间在未来";
    connection.textContent = "快照时间异常";
    connection.className = "status-dot error";
  } else if (age > MAX_AGE_MS) {
    freshness.textContent = `数据已过期 · ${Math.floor(age / 60000)} 分钟前`;
    connection.textContent = "已读取，但数据陈旧";
    connection.className = "status-dot warn";
  } else {
    freshness.textContent = "数据较新";
    connection.textContent = "研究快照已连接";
    connection.className = "status-dot ok";
  }
}

export async function readBoundedResponse(response, limit = MAX_BYTES) {
  const declaredLength = response.headers?.get?.("content-length");
  if (declaredLength && /^\\d+$/.test(declaredLength) && Number(declaredLength) > limit) {
    throw new Error("快照超过大小限制");
  }
  if (!response.body?.getReader) {
    throw new Error("浏览器不支持安全的流式快照读取");
  }
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > limit) {
        await reader.cancel();
        throw new Error("快照超过大小限制");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

async function refresh() {
  const button = document.querySelector("#refresh");
  const message = document.querySelector("#message");
  button.disabled = true;
  message.hidden = false;
  message.textContent = "正在读取公开研究快照…";
  try {
    const response = await fetch(SNAPSHOT_URL, {
      method: "GET", cache: "no-store", credentials: "omit", redirect: "error",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error(`研究快照暂不可用（HTTP ${response.status}）`);
    const text = await readBoundedResponse(response);
    const snapshot = validateSnapshot(JSON.parse(text));
    render(snapshot);
  } catch (error) {
    document.querySelector("#results").replaceChildren();
    document.querySelector("#connection").textContent = "研究数据不可用";
    document.querySelector("#connection").className = "status-dot error";
    document.querySelector("#freshness").textContent = "无法确认数据新鲜度";
    message.hidden = false;
    message.textContent = error instanceof Error ? error.message : "读取研究快照失败";
  } finally {
    button.disabled = false;
  }
}

if (typeof document !== "undefined") {
  document.querySelector("#refresh").addEventListener("click", refresh);
  document.querySelector("#search").addEventListener("input", () => {
    const cards = [...document.querySelectorAll(".coin-card")];
    const query = document.querySelector("#search").value.trim().toUpperCase();
    for (const card of cards) card.hidden = !card.querySelector(".symbol").textContent.includes(query);
  });
  refresh();
  window.setInterval(refresh, 30_000);
}
