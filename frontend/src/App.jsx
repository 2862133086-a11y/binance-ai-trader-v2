import { useCallback, useEffect, useMemo, useState } from "react";
import { translateStatus } from "./i18n/zh-CN.js";

let activeCsrfToken = "";

async function request(path, options = {}) {
  const apiUrl = new URL(path, window.location.origin);
  if (apiUrl.origin !== window.location.origin) {
    throw new Error("API 地址必须与控制台同源");
  }
  const method = String(options.method || "GET").toUpperCase();
  const headers = {
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && path !== "/api/v1/auth/login" && activeCsrfToken) {
    headers["X-CSRF-Token"] = activeCsrfToken;
  }
  const response = await fetch(`${apiUrl.pathname}${apiUrl.search}`, {
    ...options,
    method,
    credentials: "same-origin",
    headers,
    cache: "no-store",
    redirect: "error",
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.detail || `HTTP ${response.status}`);
    error.status = response.status;
    if (response.status === 401 && !path.startsWith("/api/v1/auth/")) {
      activeCsrfToken = "";
      window.dispatchEvent(new Event("paper-auth-expired"));
    }
    throw error;
  }
  return payload;
}

function formatTimestamp(value) {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { hour12: false });
}

function formatNumber(value, digits = 2) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function PerformanceCurve({ evidence }) {
  const points = useMemo(() => {
    if (!Array.isArray(evidence)) return [];
    return evidence
      .map((item, index) => ({
        index: Number.isInteger(item?.source_index) && item.source_index >= 0
          ? item.source_index
          : index,
        pnl: item?.net_pnl,
        ref: typeof item?.trade_ref === "string" ? item.trade_ref : `trade:${index + 1}`,
      }))
      .filter((item) => typeof item.pnl === "number" && Number.isFinite(item.pnl))
      .sort((left, right) => left.index - right.index)
      .reduce((result, item) => {
        const previous = result.length ? result[result.length - 1].value : 0;
        result.push({ ...item, value: previous + item.pnl });
        return result;
      }, []);
  }, [evidence]);

  if (!points.length) {
    return <p className="empty">暂无有效的已平仓交易净盈亏证据，暂不绘制曲线。</p>;
  }

  const width = 720;
  const height = 190;
  const padding = { top: 14, right: 16, bottom: 28, left: 16 };
  const values = [0, ...points.map((point) => point.value)];
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const range = maximum - minimum || 1;
  const x = (index) => padding.left + (points.length === 1
    ? (width - padding.left - padding.right) / 2
    : index * (width - padding.left - padding.right) / (points.length - 1));
  const y = (value) => padding.top
    + (maximum - value) * (height - padding.top - padding.bottom) / range;
  const path = points.map((point, index) => `${index ? "L" : "M"} ${x(index)} ${y(point.value)}`).join(" ");
  const zeroY = y(0);
  const last = points[points.length - 1];

  return (
    <div className="performance-chart">
      <div className="chart-caption">
        <span>累计净盈亏（USDT）</span>
        <strong className={last.value >= 0 ? "pnl-positive" : "pnl-negative"}>
          {formatNumber(last.value)} USDT
        </strong>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} role="img"
        aria-label={`按已平仓交易顺序累计净盈亏曲线，共${points.length}笔，最终累计净盈亏${formatNumber(last.value)} USDT`}
        preserveAspectRatio="none">
        <line x1={padding.left} x2={width - padding.right} y1={zeroY} y2={zeroY}
          className="chart-zero" />
        <path d={path} className="chart-line" />
        {points.map((point, index) => (
          <circle key={point.ref + ":" + point.index} cx={x(index)} cy={y(point.value)} r="3.5"
            className={point.value >= 0 ? "chart-point-positive" : "chart-point-negative"}>
            <title>{point.ref}: 累计净盈亏 {formatNumber(point.value)} USDT</title>
          </circle>
        ))}
      </svg>
      <div className="chart-footnote">
        <span>第1笔</span>
        <span>{points.length}笔已平仓交易 · 基于复盘证据</span>
      </div>
    </div>
  );
}

function StatusPill({ value }) {
  const raw = String(value || "unknown");
  const normalized = raw.toLowerCase();
  const kind = ["healthy", "running", "success", "active", "filled"].includes(normalized)
    ? "good"
    : ["degraded", "stale", "error", "paused", "background_error", "rejected"].includes(normalized)
      ? "warn"
      : "neutral";
  return <span className={`pill ${kind}`} title={raw}>{translateStatus(raw)}</span>;
}

function Panel({ title, action, children, className = "", id }) {
  return (
    <section id={id} className={`panel ${className}`}>
      <div className="panel-heading">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}


function V3AltcoinPanel({ snapshot }) {
  const [selectedSymbol, setSelectedSymbol] = useState("");
  const results = Array.isArray(snapshot?.results) ? snapshot.results : [];
  const selected = results.find((item) => item.symbol === selectedSymbol) || results[0] || null;
  const stale = !Number.isFinite(snapshot?.snapshot_age_ms) || snapshot.snapshot_age_ms > 600_000;
  const admissionLabel = (value) => value === "priority" ? "优先观察" : value === "ranked" ? "达到排名门槛" : value === "watchlist" ? "观察名单" : value === "excluded" ? "排除" : "数据不完整";
  return (
    <div className="v3-altcoin-panel">
      <div className="altcoin-hero">
        <div>
          <div className="altcoin-kicker">BINANCE PERPETUALS · V3.0 · RESEARCH ONLY</div>
          <h3>V3 异动强度研究</h3>
          <p>核心分 100 分 · 辅助分 20 分 · 总分 120 分；方向与风险独立展示</p>
        </div>
        <div className="altcoin-live-state"><span className="live-dot" />只读研究 · 未开放排名/告警/交易</div>
      </div>
      <div className="altcoin-overview">
        <div className="altcoin-overview-card"><span>候选币种</span><strong>{snapshot.candidate_count ?? 0}</strong><small>市值筛选后</small></div>
        <div className="altcoin-overview-card"><span>数据完整可排名资格</span><strong>{snapshot.ranking_eligible_count ?? 0}</strong><small>仅资格统计，当前未启用排名</small></div>
        <div className="altcoin-overview-card"><span>观察名单</span><strong>{snapshot.watchlist_count ?? 0}</strong><small>核心分 38–49.99</small></div>
        <div className="altcoin-overview-card"><span>排除</span><strong>{snapshot.excluded_count ?? 0}</strong><small>核心分低于 38</small></div>
      </div>
      <div className="altcoin-snapshot-meta">
        <span>最近扫描：{snapshot.scanned_at || "—"}</span>
        <span>模型版本：{snapshot.model_version || "—"}</span>
        <span>快照年龄：{formatNumber(snapshot.snapshot_age_ms / 1000, 0)} 秒</span>
        <span className={stale ? "altcoin-stale" : "altcoin-fresh"}>{stale ? "快照过期或时间无效" : "数据时间有效"}</span>
      </div>
      {snapshot.status !== "success" && <p className="altcoin-data-warning">V3快照未通过全局安全检查；当前不展示候选排名。</p>}
      <div className="altcoin-workspace">
        <section className="altcoin-ranking">
          <div className="altcoin-section-heading"><div><span>V3 CANDIDATES</span><h4>候选列表</h4></div><span>按核心分展示；不代表已启用生产排名</span></div>
          <div className="altcoin-ranking-list">
            {results.map((item) => {
              const score = item.score || {};
              const eligible = !stale && snapshot.status === "success" && score.ranking_eligible === true && item.data_quality?.passed === true && item.market_cap?.mapping_status === "verified";
              const isSelected = selected?.symbol === item.symbol;
              return (
                <button type="button" key={item.symbol} className={`altcoin-ranking-item ${isSelected ? "selected" : ""}`}
                  onClick={() => setSelectedSymbol(item.symbol)} aria-pressed={isSelected}>
                  <span className="altcoin-rank-number">{eligible ? "合格" : "—"}</span>
                  <span className="altcoin-rank-main"><strong>{item.symbol}</strong><small>{admissionLabel(item.admission)} · {item.direction?.target_direction || "方向未知"}</small></span>
                  <span className="altcoin-rank-score"><strong>{typeof score.core_score === "number" ? formatNumber(score.core_score, 2) : "—"}</strong><small>核心分 / 100 · {item.data_quality?.passed ? "质量通过" : "质量未通过"}</small></span>
                </button>
              );
            })}
          </div>
          {!results.length && <p className="empty">没有可公开展示的V3候选数据。</p>}
        </section>
        <section className="altcoin-detail">
          {selected ? (
            <>
              <div className="altcoin-detail-heading"><div><span>V3 SELECTED CONTRACT</span><h4>{selected.symbol}</h4></div><StatusPill value={selected.status} /></div>
              <div className="altcoin-score-layout">
                <div className="altcoin-score-card"><span>核心分 / 100</span><strong>{formatNumber(selected.score?.core_score, 2)}</strong><small>准入：{admissionLabel(selected.admission)}</small></div>
                <div className="altcoin-signal-card"><span>辅助分 / 20</span><strong>{formatNumber(selected.score?.auxiliary_score, 2)}</strong><small>辅助指标不改变核心准入门槛</small></div>
                <div className="altcoin-signal-card"><span>总分 / 120</span><strong>{formatNumber(selected.score?.total_score, 2)}</strong><small>{selected.score?.grade || "等级不可用"}</small></div>
                <div className="altcoin-signal-card"><span>数据质量</span><strong>{selected.data_quality?.passed ? "通过" : "拦截"}</strong><small>{selected.data_quality?.status || "unknown"} · 市值映射 {selected.market_cap?.mapping_status || "unknown"}</small></div>
              </div>
              <div className="altcoin-subsection-heading"><h5>V3 核心评分拆解</h5><span>贡献分 / 权重</span></div>
              <div className="altcoin-components">
                {Object.entries(selected.score?.component_scores?.core || {}).map(([key, value]) => (
                  <div className="altcoin-component" key={key}><div><span>{key}</span><strong>{formatNumber(value, 2)}</strong></div></div>
                ))}
              </div>
              <div className="altcoin-subsection-heading"><h5>V3 辅助评分拆解</h5><span>贡献分 / 权重</span></div>
              <div className="altcoin-components">
                {Object.entries(selected.score?.component_scores?.auxiliary || {}).map(([key, value]) => (
                  <div className="altcoin-component" key={key}><div><span>{key}</span><strong>{formatNumber(value, 2)}</strong></div></div>
                ))}
              </div>
              <div className="altcoin-subsection-heading"><h5>市场与方向指标</h5><span>只读观测值</span></div>
              <div className="altcoin-market-grid">
                <div><span>最新价格</span><strong>{formatNumber(selected.market?.last_price, 6)}</strong></div>
                <div><span>24小时涨跌</span><strong>{formatNumber(selected.market?.price_change_24h_percent)}%</strong></div>
                <div><span>24小时成交额</span><strong>{formatNumber(selected.market?.quote_volume_24h_usdt, 0)} USDT</strong></div>
                <div><span>OI 1小时变化</span><strong>{formatNumber(selected.metrics?.oi_change_1h_percent)}%</strong></div>
                <div><span>主动买入比例</span><strong>{formatNumber(selected.metrics?.taker_buy_ratio * 100)}%</strong></div>
                <div><span>盘口失衡</span><strong>{formatNumber(selected.metrics?.order_book_imbalance, 3)}</strong></div>
                <div><span>相对 BTC 强度</span><strong>{formatNumber(selected.metrics?.relative_strength_vs_btc_percent)}%</strong></div>
                <div><span>资金费率</span><strong>{formatNumber(selected.metrics?.funding_rate, 5)}</strong></div>
                <div><span>方向判断</span><strong>{selected.direction?.target_direction || "未知"}</strong></div>
              </div>
              {!selected.data_quality?.passed && <p className="altcoin-data-warning">数据质量未通过，已禁止进入排名资格。缺失或异常数据不会补零。</p>}
              {(selected.score?.missing_core_metrics || []).length > 0 && <p className="altcoin-data-warning">缺失核心指标：{selected.score.missing_core_metrics.join("、")}</p>}
            </>
          ) : <p className="empty">选择候选查看V3研究详情。</p>}
        </section>
      </div>
      <p className="altcoin-disclaimer">V3.0 当前仅作独立公开行情研究；排名、告警、Paper观察及实盘交易均未由此页面启用。异动强度不是方向预测或交易建议。</p>
    </div>
  );
}

function Dashboard({ onLogout }) {

  const [connected, setConnected] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [runtime, setRuntime] = useState(null);
  const [account, setAccount] = useState(null);
  const [health, setHealth] = useState(null);
  const [equityQuotes, setEquityQuotes] = useState([]);
  const [equityError, setEquityError] = useState("");
  const [crossMarketContext, setCrossMarketContext] = useState(null);
  const [crossMarketError, setCrossMarketError] = useState("");
  const [orders, setOrders] = useState([]);
  const [review, setReview] = useState(null);
  const [reviewError, setReviewError] = useState("");
  const [fundingOpportunities, setFundingOpportunities] = useState([]);
  const [fundingError, setFundingError] = useState("");
  const [researchJobs, setResearchJobs] = useState([]);
  const [researchForms, setResearchForms] = useState({});
  const [researchError, setResearchError] = useState("");
  const [researchLoading, setResearchLoading] = useState(false);
  const [researchBusyJob, setResearchBusyJob] = useState("");
  const [altcoinSnapshot, setAltcoinSnapshot] = useState(null);
  const [altcoinSnapshotError, setAltcoinSnapshotError] = useState("");
  const [altcoinSort, setAltcoinSort] = useState({ key: "anomaly_score_v2", direction: "desc" });
  const [selectedAltcoinSymbol, setSelectedAltcoinSymbol] = useState("");
  const [activeFeature, setActiveFeature] = useState("home");

  const loadDashboard = useCallback(async (signal) => {
    const headers = signal ? { signal } : {};
    const optional = (promise) => promise
      .then((data) => ({ data }))
      .catch((error) => ({ error }));
    const [
      runtimeResult,
      accountResult,
      healthResult,
      orderResult,
      reviewResult,
      fundingResult,
      equityResult,
      crossMarketResult,
    ] = await Promise.all([
      optional(request("/api/v1/runtime/status", headers)),
      optional(request("/api/v1/paper/account", headers)),
      optional(request("/api/v1/market-data/health", headers)),
      optional(request("/api/v1/paper/orders", headers)),
      optional(request("/api/v1/paper/review", headers)),
      optional(request("/api/v1/funding-arbitrage/opportunities?lookback_days=30&limit=50", headers)),
      optional(request("/api/v1/equities/quotes", headers)),
      optional(request("/api/v1/market-data/cross-market-context?crypto_symbol=BTCUSDT&equity_symbol=SPY&interval=5m&limit=60", headers)),
    ]);
    // Runtime status is the authentication/control-plane check. Business data
    // may correctly return 503 while the paper runtime is intentionally offline.
    if (runtimeResult.error) throw runtimeResult.error;
    setRuntime(runtimeResult.data);
    setAccount(accountResult.data || null);
    setHealth(healthResult.data || null);
    setOrders(Array.isArray(orderResult.data?.orders) ? orderResult.data.orders.slice(-50).reverse() : []);
    setReview(reviewResult.data || null);
    setReviewError(reviewResult.error?.message || "");
    setFundingOpportunities(fundingResult.data?.opportunities || []);
    setFundingError(fundingResult.error?.message || "");
    setEquityQuotes(equityResult.data?.quotes || []);
    setEquityError(equityResult.error?.message || "");
    setCrossMarketContext(crossMarketResult.data || null);
    setCrossMarketError(crossMarketResult.error?.message || "");
    setConnected(true);
    setError("");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => loadDashboard(controller.signal).catch((cause) => {
      if (cause.name !== "AbortError") setError(cause.message || "刷新失败");
    });
    refresh();
    const timer = window.setInterval(refresh, 15_000);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [loadDashboard]);

  useEffect(() => {
    const controller = new AbortController();
    const refreshAltcoinSnapshot = async () => {
      try {
        const requestOptions = {
          cache: "no-store",
          redirect: "error",
          signal: controller.signal,
        };
        const v3Response = await fetch("/research/altcoin-research-v3.json", requestOptions);
        let payload;
        if (v3Response.status === 404) {
          // Keep the established V2.2 feed active until a dedicated V3 snapshot is published.
          const v2Response = await fetch("/research/altcoin-research.json", requestOptions);
          if (!v2Response.ok) throw new Error(`研究快照暂不可用（HTTP ${v2Response.status}）`);
          payload = await v2Response.json();
        } else {
          if (!v3Response.ok) throw new Error(`V3研究快照暂不可用（HTTP ${v3Response.status}）`);
          payload = await v3Response.json();
        }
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
          || (payload.schema_version === 3 && (
            payload.status !== "success"
            || !Number.isFinite(payload.snapshot_age_ms)
            || payload.snapshot_age_ms < 0
            || payload.snapshot_age_ms > 600_000
            || payload.ranking_enabled !== false
            || payload.production_ranking_enabled !== false
            || payload.alerts_enabled !== false
          ))
        ) {
          throw new Error("研究快照格式、时效或安全标记无效");
        }
        setAltcoinSnapshot(payload);
        setAltcoinSnapshotError("");
      } catch (cause) {
        if (cause.name !== "AbortError") {
          setAltcoinSnapshotError(cause.message || "研究快照读取失败");
        }
      }
    };
    refreshAltcoinSnapshot();
    const timer = window.setInterval(refreshAltcoinSnapshot, 30_000);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, []);

  const sortedAltcoinResults = useMemo(() => {
    if (!Array.isArray(altcoinSnapshot?.results)) return [];
    const valueFor = (item) => {
      if (altcoinSnapshot?.schema_version === 3) return item?.score?.core_score;
      if (altcoinSort.key === "volume_change_ratio") return item?.market?.volume_change_ratio;
      if (altcoinSort.key === "price_change_percent") return item?.market?.price_change_percent;
      return item?.anomaly_v2?.anomaly_score;
    };
    return [...altcoinSnapshot.results].sort((left, right) => {
      const leftEligible = altcoinSnapshot?.schema_version === 3
        ? altcoinSnapshot?.status === "success" && altcoinSnapshot?.snapshot_age_ms <= 600_000 && left?.score?.ranking_eligible === true && left?.data_quality?.passed === true
        : left?.anomaly_v2?.ranking_eligible === true;
      const rightEligible = altcoinSnapshot?.schema_version === 3
        ? altcoinSnapshot?.status === "success" && altcoinSnapshot?.snapshot_age_ms <= 600_000 && right?.score?.ranking_eligible === true && right?.data_quality?.passed === true
        : right?.anomaly_v2?.ranking_eligible === true;
      if (leftEligible !== rightEligible) return leftEligible ? -1 : 1;
      const leftValue = valueFor(left);
      const rightValue = valueFor(right);
      const leftValid = typeof leftValue === "number" && Number.isFinite(leftValue);
      const rightValid = typeof rightValue === "number" && Number.isFinite(rightValue);
      if (!leftValid && rightValid) return 1;
      if (leftValid && !rightValid) return -1;
      if (leftValid && rightValid && leftValue !== rightValue) {
        return altcoinSort.direction === "asc" ? leftValue - rightValue : rightValue - leftValue;
      }
      return String(left?.symbol || "").localeCompare(String(right?.symbol || ""));
    });
  }, [altcoinSnapshot, altcoinSort]);

  const selectedAltcoin = sortedAltcoinResults.find((item) => item.symbol === selectedAltcoinSymbol) || sortedAltcoinResults[0] || null;
  const completeAltcoinCount = sortedAltcoinResults.filter((item) => (
    altcoinSnapshot?.schema_version === 3
      ? altcoinSnapshot?.status === "success" && altcoinSnapshot?.snapshot_age_ms <= 600_000 && item?.score?.ranking_eligible === true && item?.data_quality?.passed === true
      : item?.anomaly_v2?.ranking_eligible === true
  )).length;
  const accountNetPnl = account
    && typeof account.balance === "number"
    && typeof account.initial_balance === "number"
    ? account.balance - account.initial_balance
    : null;
  const homeHotspots = sortedAltcoinResults
    .filter((item) => altcoinSnapshot?.schema_version === 3
      ? altcoinSnapshot?.status === "success" && altcoinSnapshot?.snapshot_age_ms <= 600_000 && item?.score?.ranking_eligible === true && item?.data_quality?.passed === true
      : item?.anomaly_v2?.ranking_eligible === true)
    .slice(0, 3);

  const toggleAltcoinSort = (key) => {
    setAltcoinSort((current) => ({
      key,
      direction: current.key === key && current.direction === "desc" ? "asc" : "desc",
    }));
  };


  const accountPosition = account?.position;
  const scanResults = Array.isArray(runtime?.results) ? runtime.results : [];
  const marketSymbols = useMemo(
    () => Object.entries(health?.symbols || {}),
    [health],
  );

  const adminAction = async (action) => {
    const labels = { pause: "暂停新开仓", resume: "恢复新开仓", "emergency-close": "模拟紧急平仓" };
    const confirmed = window.confirm(`确认执行：${labels[action]}？此操作仅作用于模拟账户。`);
    if (!confirmed) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (action === "pause") {
        await request("/api/v1/paper/pause", { method: "POST", body: JSON.stringify({ reason: "owner console action" }) });
      } else if (action === "resume") {
        await request("/api/v1/paper/resume", { method: "POST" });
      } else if (action === "emergency-close") {
        await request("/api/v1/paper/emergency-close", { method: "POST", body: JSON.stringify({ reason: "owner console action" }) });
      }
      setNotice(`${labels[action]}已提交。`);
      await loadDashboard();
    } catch (cause) {
      setError(cause.message || "模拟控制操作失败");
    } finally {
      setBusy(false);
    }
  };

  const loadResearchJobs = async () => {
    setResearchLoading(true);
    setResearchError("");
    try {
      const result = await request(
        "/api/v1/research/jobs?status=proposed&limit=20",
        );
      setResearchJobs(Array.isArray(result.jobs) ? result.jobs : []);
    } catch (cause) {
      setResearchError(cause.message || "研究审批队列读取失败");
      setResearchJobs([]);
    } finally {
      setResearchLoading(false);
    }
  };

  const updateResearchForm = (jobId, field, value) => {
    setResearchForms((current) => ({
      ...current,
      [jobId]: { ...(current[jobId] || {}), [field]: value },
    }));
  };

  const approveResearchJob = async (jobId) => {
    if (!window.confirm("确认批准该研究作业进入样本外回测？此操作不会晋级策略、部署或下单。")) {
      return;
    }
    const form = researchForms[jobId] || {};
    const candidateVersion = Number(form.candidate_version);
    if (
      !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(form.strategy_id || "")
      || !Number.isSafeInteger(candidateVersion)
      || candidateVersion <= 0
      || !/^[0-9a-f]{64}$/.test(form.dataset_sha256 || "")
      || !["spot", "perpetual"].includes(form.price_market || "")
      || !(form.approval_note || "").trim()
    ) {
      setResearchError("请填写有效的策略ID、正整数版本、64位数据集哈希、行情市场和审批理由。");
      return;
    }
    setResearchBusyJob(jobId);
    setResearchError("");
    setNotice("");
    try {
      await request("/api/v1/research/jobs/" + jobId + "/approve", {
        method: "POST",
        body: JSON.stringify({
          strategy_id: form.strategy_id,
          candidate_version: candidateVersion,
          dataset_sha256: form.dataset_sha256,
          price_market: form.price_market,
          approval_note: form.approval_note.trim(),
        }),
      });
      setNotice("已批准研究作业进入回测队列；不会自动晋级策略或部署。");
      await loadResearchJobs();
    } catch (cause) {
      setResearchError(cause.message || "研究作业审批失败");
    } finally {
      setResearchBusyJob("");
    }
  };

  const rejectResearchJob = async (jobId) => {
    const reason = window.prompt("请输入拒绝该研究作业的原因");
    if (!reason || !reason.trim()) return;
    setResearchBusyJob(jobId);
    setResearchError("");
    setNotice("");
    try {
      await request("/api/v1/research/jobs/" + jobId + "/reject", {
        method: "POST",
        body: JSON.stringify({ reason: reason.trim() }),
      });
      setNotice("研究作业已拒绝并记录审批人和原因。");
      await loadResearchJobs();
    } catch (cause) {
      setResearchError(cause.message || "拒绝研究作业失败");
    } finally {
      setResearchBusyJob("");
    }
  };

  const disconnect = () => {
    setConnected(false);
    setRuntime(null);
    setAccount(null);
    setHealth(null);
    setEquityQuotes([]);
    setEquityError("");
    setCrossMarketContext(null);
    setCrossMarketError("");
    setOrders([]);
    setReview(null);
    setReviewError("");
    setFundingOpportunities([]);
    setFundingError("");
    setResearchJobs([]);
    setResearchForms({});
    setResearchError("");
    setResearchLoading(false);
    setResearchBusyJob("");
    
    setNotice("");
    setError("");
  };

  return (
    <main className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">AI量化交易平台 · 仅模拟</p>
          <h1>模拟交易控制台</h1>
          <p className="subhead">单人自用 Paper 模拟交易控制台；不接入实盘。</p>
        </div>
        <div className="topbar-actions"><div className="mode-tag"><span /> 模拟模式</div><button type="button" className="logout-button" onClick={onLogout}>退出登录</button></div>
      </header>

      {activeFeature === "home" ? (
        <section className="feature-home" aria-label="控制台首页">
          <div className="home-financial-overview">
            <div className="home-funds-card">
              <div>
                <span className="home-section-kicker">PAPER ACCOUNT · USDT</span>
                <p>账户资金</p>
                <strong>{account ? formatNumber(account.balance) : "—"} <small>USDT</small></strong>
                <em>{account ? `初始资金 ${formatNumber(account.initial_balance ?? 200)} USDT` : "等待模拟账户连接"}</em>
              </div>
              <span className="home-paper-badge"><i />模拟账户</span>
            </div>
            <div className="home-summary-grid">
              <article className="home-summary-card">
                <span>净盈亏</span>
                <strong className={accountNetPnl === null ? "" : accountNetPnl >= 0 ? "pnl-positive" : "pnl-negative"}>
                  {accountNetPnl === null ? "—" : `${accountNetPnl >= 0 ? "+" : ""}${formatNumber(accountNetPnl)}`}
                  <small> USDT</small>
                </strong>
                <em>余额相对初始资金变化 · 不含未实现盈亏</em>
              </article>
              <article className="home-summary-card">
                <span>当前持仓</span>
                <strong className="home-position-value">{account ? (accountPosition ? accountPosition.symbol : "空仓") : "—"}</strong>
                <em>{accountPosition ? `${accountPosition.side === "long" ? "做多" : "做空"} · 数量 ${formatNumber(accountPosition.quantity, 6)}` : account ? "当前没有模拟持仓" : "等待账户连接"}</em>
              </article>
              <article className="home-summary-card home-wind-card">
                <span>风口状态</span>
                <strong>{altcoinSnapshot ? (homeHotspots.length ? "发现异动" : "暂未发现强异动") : "数据加载中"}</strong>
                <em>{altcoinSnapshot ? `可排名 ${completeAltcoinCount} 个 · 告警 ${altcoinSnapshot.alert_count ?? 0} 个` : (altcoinSnapshotError || "等待山寨币异动扫描")}</em>
                {homeHotspots.length > 0 && (
                  <div className="home-hotspot-list">
                    {homeHotspots.map((item, index) => (
                      <div key={item.symbol}>
                        <span>{index + 1}. {item.symbol}</span>
                        <strong>{formatNumber(altcoinSnapshot?.schema_version === 3 ? item.score?.core_score : item.anomaly_v2?.anomaly_score, 1)} 分</strong>
                      </div>
                    ))}
                  </div>
                )}
                <button type="button" className="home-wind-link" onClick={() => setActiveFeature("altcoin")}>
                  查看异动排行 <span aria-hidden="true">›</span>
                </button>
              </article>
            </div>
          </div>
          <div className="feature-home-heading">
            <div><p className="eyebrow">WORKSPACE</p><h2>功能入口</h2><p>点击功能卡片，直接进入对应页面</p></div>
            <span className="feature-home-status"><i />模拟模式 · 只读研究与 Paper</span>
          </div>
          <div className="feature-card-grid">
            {[
              ["overview", "▦", "运行总览", "账户、持仓与运行状态"],
              ["market", "◫", "市场行情", "行情观察与跨市场联动"],
              ["altcoin", "⌁", "山寨币异动研究", "V2.2 异动评分与排行"],
              ["ai", "✳", "AI 决策研究", "研究作业与人工审批"],
              ["paper", "▣", "模拟交易", "模拟账户、持仓与订单"],
              ["risk", "⬡", "风险控制", "模拟运行风险控制"],
              ["strategy", "☷", "策略管理", "策略扫描与运行判断"],
              ["funding", "▤", "资金管理", "资金费率与套利研究"],
              ["review", "▧", "交易复盘", "已平仓交易证据分析"],
              ["system", "⌁", "系统监控", "行情健康与数据状态"],
            ].map(([key, icon, title, description]) => (
              <button type="button" className="feature-card" key={key} onClick={() => setActiveFeature(key)}>
                <span className="feature-card-icon" aria-hidden="true">{icon}</span>
                <span className="feature-card-copy"><strong>{title}</strong><small>{description}</small></span>
                <span className="feature-card-arrow" aria-hidden="true">›</span>
              </button>
            ))}
          </div>
        </section>
      ) : (
        <div className="feature-backbar">
          <button type="button" className="feature-back-button" onClick={() => setActiveFeature("home")}>
            <span aria-hidden="true">←</span> 返回功能首页
          </button>
          <span>{({
            overview:"运行总览", market:"市场行情", altcoin:"山寨币异动研究",
            ai:"AI 决策研究", paper:"模拟交易", risk:"风险控制",
            strategy:"策略管理", funding:"资金管理", review:"交易复盘", system:"系统监控"
          })[activeFeature] || "功能页面"}</span>
        </div>
      )}

      <>
      <div className={`feature-page ${activeFeature === "overview" ? "active" : ""}`}>
          <div className="toolbar">
            <div className="connection"><span className="live-dot" /> 控制 API 自动连接 · 每15秒刷新</div>
          </div>
          {runtime?.status === "disconnected" && (
            <p className="hint">控制 API 已连接；请确认模拟运行时状态。</p>
          )}

          <div className="metric-grid" id="overview">
            <div className="metric-card">
              <span>模拟账户余额</span>
              <strong>{account ? formatNumber(account.balance) : "—"} <small>USDT</small></strong>
              <em>{account ? "初始资金 200 USDT" : "模拟运行时未连接"}</em>
            </div>
            <div className="metric-card">
              <span>当前持仓</span>
              <strong>{account ? (accountPosition ? accountPosition.symbol : "空仓") : "未连接"}</strong>
              <em>{account ? (accountPosition ? `${accountPosition.side} · ${formatNumber(accountPosition.quantity, 6)}` : "单仓位模式") : "等待模拟运行时"}</em>
            </div>
            <div className="metric-card">
              <span>运行状态</span>
              <strong className="status-value"><StatusPill value={runtime?.status} /></strong>
              <em>策略版本 {runtime?.active_strategy?.version ?? "默认参数"}</em>
            </div>
            <div className="metric-card">
              <span>行情质量</span>
              <strong className="status-value"><StatusPill value={health?.status} /></strong>
              <em>{health?.accepted_count ?? 0} 条有效更新 · {health?.rejected_count ?? 0} 条拒绝</em>
            </div>
          </div>
      </div>


      <div className={`feature-page ${activeFeature === "market" ? "active" : ""}`}>
          <Panel id="market" title="市场行情观察（只读）" className="review-panel">
            {equityQuotes.length ? (
              <>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>代码</th><th>中间价</th><th>买价</th><th>卖价</th><th>数据源</th><th>行情时间</th></tr></thead>
                    <tbody>
                      {equityQuotes.map((item) => (
                        <tr key={item.symbol}>
                          <td>{item.symbol}</td>
                          <td>{formatNumber(item.price, 3)}</td>
                          <td>{formatNumber(item.bid, 3)}</td>
                          <td>{formatNumber(item.ask, 3)}</td>
                          <td><StatusPill value={item.status === "success" ? item.source : item.status} /></td>
                          <td>{formatTimestamp(item.timestamp)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="hint">当前仅作美股只读行情与跨市场研究观察；统一模拟资金账户及美股模拟执行尚未完成验收，因此暂不参与组合资金分配或模拟下单。</p>
              </>
            ) : (
              <p className="empty">{equityError || "尚未配置美股行情源。服务端配置Alpaca Market Data API密钥后显示报价；不会调用券商下单接口。"}</p>
            )}
          </Panel>

          <Panel title="加密市场与美股联动观察（研究用途）" className="review-panel">
            {crossMarketContext ? (
              <>
                <div className="review-summary">
                  <div><span>同步样本</span><strong>{crossMarketContext.matched_observations ?? 0}</strong></div>
                  <div><span>收益相关性</span><strong>{formatNumber(crossMarketContext.return_correlation, 3)}</strong></div>
                  <div><span>加密实现波动</span><strong>{formatNumber(crossMarketContext.crypto_realized_volatility, 4)}</strong></div>
                  <div><span>美股实现波动</span><strong>{formatNumber(crossMarketContext.equity_realized_volatility, 4)}</strong></div>
                </div>
                <p className="hint">状态：{translateStatus(crossMarketContext.status)} · 市场状态：{translateStatus(crossMarketContext.regime || "insufficient_data")} · 周期：{crossMarketContext.interval} · 美股数据源：{crossMarketContext.equity_feed || "—"}</p>
                <p className="hint">只使用双方完全对齐的已收盘K线；不补值、不推断资金流向，也不直接触发交易。</p>
              </>
            ) : (
              <p className="empty">{crossMarketError || "等待足够的同步美股/加密市场K线样本。"}</p>
            )}
          </Panel>
      </div>



      <div className={`feature-page ${activeFeature === "altcoin" ? "active" : ""}`}>
          <Panel id="altcoin-research" title={altcoinSnapshot?.schema_version === 3 ? "山寨币异动研究 V3.0" : "山寨币异动研究 V2.2"} className="review-panel altcoin-v2-panel">
            {altcoinSnapshot?.schema_version === 3 ? <V3AltcoinPanel snapshot={altcoinSnapshot} /> : <>
            <div className="altcoin-hero">
              <div>
                <div className="altcoin-kicker">BINANCE PERPETUALS · COIN ONLY · RESEARCH</div>
                <h3>市场异动雷达</h3>
                <p>100分制八项 V2.2 模型 · 异动强度、均线方向与数据质量独立评估</p>
              </div>
              <div className="altcoin-live-state"><span className="live-dot" />公开行情只读</div>
            </div>
            {altcoinSnapshot ? (
              <>
                <div className="altcoin-overview">
                  <div className="altcoin-overview-card"><span>本轮扫描</span><strong>{altcoinSnapshot.scanned ?? 0}</strong><small>个合约</small></div>
                  <div className="altcoin-overview-card"><span>候选池</span><strong>{altcoinSnapshot.candidate_count ?? 0}</strong><small>个 COIN 合约</small></div>
                  <div className="altcoin-overview-card"><span>可排名候选</span><strong>{completeAltcoinCount}<i> / {sortedAltcoinResults.length}</i></strong><small>数据质量通过排名门槛</small></div>
                  <div className="altcoin-overview-card"><span>研究预警</span><strong>{altcoinSnapshot.alert_count ?? 0}</strong><small>研究预警</small></div>
                </div>
                <div className="altcoin-snapshot-meta">
                  <span>最近扫描：{altcoinSnapshot.scanned_at || "—"}</span>
                  <span>第 {altcoinSnapshot.iteration ?? "—"} 轮</span>
                  <span>错误：{altcoinSnapshot.error_count ?? 0}</span>
                  <span className={Number.isFinite(Date.parse(altcoinSnapshot.scanned_at)) && Date.now() - Date.parse(altcoinSnapshot.scanned_at) > 600_000 ? "altcoin-stale" : "altcoin-fresh"}>
                    {Number.isFinite(Date.parse(altcoinSnapshot.scanned_at)) && Date.now() - Date.parse(altcoinSnapshot.scanned_at) > 600_000 ? "快照已过期" : "数据时间有效"}
                  </span>
                </div>
                <div className="altcoin-workspace">
                  <section className="altcoin-ranking">
                    <div className="altcoin-section-heading">
                      <div><span>RANKING</span><h4>异动强度排行</h4></div>
                      <span>按分数从高到低</span>
                    </div>
                    <div className="altcoin-ranking-list">
                      {sortedAltcoinResults.map((item, index) => {
                        const score = item.anomaly_v2?.anomaly_score;
                        const scoreStatus = item.anomaly_v2?.status;
                        const selected = selectedAltcoin?.symbol === item.symbol;
                        const direction = item.anomaly_v2?.direction;
                        const quality = item.liquidity?.quality;
                        const dataQuality = item.anomaly_v2?.data_quality_grade || "D";
                        const rankEligible = item.anomaly_v2?.ranking_eligible === true;
                        return (
                          <button type="button" key={item.symbol}
                            className={`altcoin-ranking-item ${selected ? "selected" : ""}`}
                            onClick={() => setSelectedAltcoinSymbol(item.symbol)}
                            aria-pressed={selected}>
                            <span className="altcoin-rank-number">{rankEligible ? String(index + 1).padStart(2, "0") : "—"}</span>
                            <span className="altcoin-rank-main">
                              <strong>{item.symbol}</strong>
                              <small>{direction === "up" ? "近1小时向上" : direction === "down" ? "近1小时向下" : direction === "neutral" ? "近1小时中性" : "方向不可用"}</small>
                            </span>
                            <span className="altcoin-rank-score">
                              <strong>{scoreStatus === "success" ? formatNumber(score, 2) : scoreStatus === "stale_data" ? "过期" : "采集中"}</strong>
                              <small>数据质量 {dataQuality} · {quality === "good" ? "流动性良好" : quality === "fair" ? "流动性一般" : quality === "poor" ? "流动性很差" : "流动性待校准"}</small>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                    {!sortedAltcoinResults.length && <p className="empty">本轮没有可展示的有效 COIN 币种。</p>}
                  </section>
                  <section className="altcoin-detail">
                    {selectedAltcoin ? (
                      <>
                        <div className="altcoin-detail-heading">
                          <div><span>SELECTED CONTRACT</span><h4>{selectedAltcoin.symbol}</h4></div>
                          <StatusPill value={selectedAltcoin.anomaly_v2?.status || "unknown"} />
                        </div>
                        <div className="altcoin-score-layout">
                          <div className="altcoin-score-card">
                            <span>异动强度</span>
                            <strong>{selectedAltcoin.anomaly_v2?.status === "success" ? formatNumber(selectedAltcoin.anomaly_v2.anomaly_score, 2) : "—"}</strong>
                            <small>最终分 · 原始 {formatNumber(selectedAltcoin.anomaly_v2?.raw_score, 2)} − 质量扣分 {formatNumber(selectedAltcoin.anomaly_v2?.data_quality_deduction, 0)} · 等级 {selectedAltcoin.anomaly_v2?.overall_grade || "—"}</small>
                            {selectedAltcoin.anomaly_v2?.status === "success" && (
                              <div className="altcoin-score-track"><i style={{ width: `${Math.max(0, Math.min(100, selectedAltcoin.anomaly_v2.anomaly_score))}%` }} /></div>
                            )}
                          </div>
                          <div className="altcoin-signal-card">
                            <span>方向 · 近1小时</span>
                            <strong className={selectedAltcoin.anomaly_v2?.direction === "up" ? "signal-up" : selectedAltcoin.anomaly_v2?.direction === "down" ? "signal-down" : ""}>
                              {selectedAltcoin.anomaly_v2?.direction === "up" ? "↑ 向上" : selectedAltcoin.anomaly_v2?.direction === "down" ? "↓ 向下" : selectedAltcoin.anomaly_v2?.direction === "neutral" ? "→ 中性" : "不可用"}
                            </strong>
                            <small>按5分钟已收盘K线计算MA20，并比较与1小时前的均线值</small>
                          </div>
                          <div className="altcoin-signal-card">
                            <span>数据质量 · {selectedAltcoin.anomaly_v2?.data_quality_grade || "D"}</span>
                            <strong>{selectedAltcoin.anomaly_v2?.ranking_eligible === true ? "允许排名" : "取消排名"}</strong>
                            <small>质量扣分 {formatNumber(selectedAltcoin.anomaly_v2?.data_quality_deduction, 0)} · 独立于原始100分</small>
                          </div>
                          <div className="altcoin-signal-card">
                            <span>流动性质量</span>
                            <strong>{selectedAltcoin.liquidity?.quality === "good" ? "良好" : selectedAltcoin.liquidity?.quality === "fair" ? "一般" : selectedAltcoin.liquidity?.quality === "poor" ? "很差" : "待校准"}</strong>
                            <small>独立于异动强度评分</small>
                          </div>
                        </div>
                        <div className="altcoin-subsection-heading"><h5>V2.2 八项评分拆解</h5><span>各项贡献分 / 权重上限</span></div>
                        <div className="altcoin-components">
                          {[
                            ["volume_anomaly", "多窗口成交量异动", 14],
                            ["price_relative_strength", "价格异动与相对强度", 10],
                            ["open_interest_change", "合约持仓量变化（OI）", 12],
                            ["taker_flow", "主动买卖资金流", 13],
                            ["order_book_depth_spread", "订单簿深度与价差", 10],
                            ["volatility_breakout", "波动率与区间突破", 12],
                            ["ma_deviation", "MA20 / MA50 偏离", 10],
                            ["three_day_quote_volume_expansion", "三日同时间窗 USDT 成交额", 19],
                          ].map(([key, label, weight]) => {
                            const value = selectedAltcoin.anomaly_v2?.score_components?.[key];
                            const valid = typeof value === "number" && Number.isFinite(value);
                            return (
                              <div className="altcoin-component" key={key}>
                                <div><span>{label}</span><strong>{valid ? formatNumber(value, 2) : "—"} <small>/ {weight}</small></strong></div>
                                <div className="altcoin-component-track"><i style={{ width: valid ? `${Math.max(0, Math.min(100, value / weight * 100))}%` : "0%" }} /></div>
                              </div>
                            );
                          })}
                        </div>
                        <div className="altcoin-subsection-heading"><h5>市场与盘口指标</h5><span>公开行情观测值</span></div>
                        <div className="altcoin-market-grid">
                          <div><span>24小时涨跌</span><strong>{selectedAltcoin.market?.price_change_percent == null ? "—" : `${formatNumber(selectedAltcoin.market.price_change_percent)}%`}</strong></div>
                          <div><span>成交量倍数</span><strong>{selectedAltcoin.market?.volume_change_ratio == null ? "—" : `${formatNumber(selectedAltcoin.market.volume_change_ratio)}x`}</strong></div>
                          <div><span>最新价格</span><strong>{formatNumber(selectedAltcoin.market?.last_price, 6)}</strong></div>
                          <div><span>盘口价差</span><strong>{selectedAltcoin.liquidity?.spread_bps == null ? "—" : `${formatNumber(selectedAltcoin.liquidity.spread_bps, 2)} bps`}</strong></div>
                          <div><span>盘口深度</span><strong>{selectedAltcoin.liquidity?.depth_usdt == null ? "—" : `${formatNumber(selectedAltcoin.liquidity.depth_usdt, 0)} USDT`}</strong></div>
                          <div><span>深度变化</span><strong>{selectedAltcoin.liquidity?.depth_change_percent == null ? "—" : `${formatNumber(selectedAltcoin.liquidity.depth_change_percent)}%`}</strong></div>
                          <div><span>价差变化</span><strong>{selectedAltcoin.liquidity?.spread_change_percent == null ? "—" : `${formatNumber(selectedAltcoin.liquidity.spread_change_percent)}%`}</strong></div>
                          <div><span>买卖盘失衡</span><strong>{selectedAltcoin.liquidity?.book_imbalance == null ? "—" : formatNumber(selectedAltcoin.liquidity.book_imbalance, 3)}</strong></div>
                          <div><span>MA20 偏离</span><strong>{selectedAltcoin.anomaly_v2?.factor_metrics?.ma20_deviation_percent == null ? "—" : `${formatNumber(selectedAltcoin.anomaly_v2.factor_metrics.ma20_deviation_percent, 2)}%`}</strong></div>
                          <div><span>MA50 偏离</span><strong>{selectedAltcoin.anomaly_v2?.factor_metrics?.ma50_deviation_percent == null ? "—" : `${formatNumber(selectedAltcoin.anomaly_v2.factor_metrics.ma50_deviation_percent, 2)}%`}</strong></div>
                          <div><span>三日同窗成交额倍数</span><strong>{selectedAltcoin.anomaly_v2?.factor_metrics?.three_day_quote_volume_ratio == null ? "—" : `${formatNumber(selectedAltcoin.anomaly_v2.factor_metrics.three_day_quote_volume_ratio, 2)}x`}</strong></div>
                          <div><span>区间突破幅度</span><strong>{selectedAltcoin.anomaly_v2?.factor_metrics?.range_breakout_percent == null ? "—" : `${formatNumber(selectedAltcoin.anomaly_v2.factor_metrics.range_breakout_percent, 2)}%`}</strong></div>
                        </div>
                        {selectedAltcoin.anomaly_v2?.status !== "success" && (
                          <p className="altcoin-data-warning">评分尚未完整：缺失指标 {selectedAltcoin.anomaly_v2?.missing_metrics?.length ?? 0} 项，缺失时间戳 {selectedAltcoin.anomaly_v2?.missing_timestamps?.length ?? 0} 项。不会补零或重新分配权重。</p>
                        )}
                      </>
                    ) : <p className="empty">选择一个币种查看详细研究数据。</p>}
                  </section>
                </div>
              </>
            ) : (
              <p className="empty">{altcoinSnapshotError || "等待独立山寨币研究服务发布首份快照。"}</p>
            )}
            {altcoinSnapshotError && altcoinSnapshot && <p className="empty" role="alert">{altcoinSnapshotError}；当前保留上一份快照。</p>}
            <p className="altcoin-disclaimer">研究用途 · 仅公开行情只读 · 不提供可执行开仓/做空信号 · 不触发模拟订单或实盘订单。异动分不代表上涨概率；流动性等级未完成校准前保持“待校准”。</p>
            </>}
          </Panel>      </div>



      <div className={`feature-page ${activeFeature === "strategy" ? "active" : ""}`}>
          <Panel id="strategy-scan" title="最近策略扫描" className="review-panel">
            {scanResults.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>交易对</th><th>策略判断</th><th>分析状态</th><th>执行权限</th></tr></thead>
                  <tbody>
                    {scanResults.map((item, index) => (
                      <tr key={`${item.symbol || "symbol"}-${index}`}>
                        <td>{item.symbol || "—"}</td>
                        <td><StatusPill value={item.decision || "HOLD"} /></td>
                        <td><StatusPill value={item.status || "unknown"} /></td>
                        <td>
                          {item.execution_blocked
                            ? <><StatusPill value="observe_only" /><span className="hint">{item.execution_block_reason || "新开仓已暂停"}</span></>
                            : runtime?.execute_enabled
                              ? <StatusPill value="paper_execution_enabled" />
                              : <StatusPill value="analysis_only" />}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">等待模拟运行器完成首轮扫描；扫描结果只展示分析判断，不构成收益保证。</p>}
            <p className="hint">扫描轮次 {runtime?.cycles ?? 0} · 累计扫描 {runtime?.scanned_symbol_count ?? 0} 个交易对</p>
          </Panel>      </div>




      <div className={`feature-page ${activeFeature === "paper" ? "active" : ""}`}>
            <Panel id="paper-account" title="账户与持仓">
              {accountPosition ? (
                <dl className="details">
                  <div><dt>交易对</dt><dd>{accountPosition.symbol}</dd></div>
                  <div><dt>方向</dt><dd>{accountPosition.side}</dd></div>
                  <div><dt>入场价</dt><dd>{formatNumber(accountPosition.entry_price, 6)}</dd></div>
                  <div><dt>数量</dt><dd>{formatNumber(accountPosition.quantity, 6)}</dd></div>
                  <div><dt>止损</dt><dd>{formatNumber(accountPosition.stop_loss, 6)}</dd></div>
                  <div><dt>止盈</dt><dd>{formatNumber(accountPosition.take_profit, 6)}</dd></div>
                </dl>
              ) : <p className="empty">当前没有模拟持仓。</p>}
              <div className="account-flags">
                <span>破产状态：<StatusPill value={account?.bankrupt ? "error" : "healthy"} /></span>
                <span>新开仓控制：<StatusPill value={account?.trading_paused ? "paused" : "active"} /></span>
              </div>
            </Panel>

            </div>
      <div className={`feature-page ${activeFeature === "system" ? "active" : ""}`}>
            <Panel id="system-monitor" title="行情健康">
              {marketSymbols.length ? (
                <div className="symbol-list">
                  {marketSymbols.map(([symbol, data]) => (
                    <div className="symbol-row" key={symbol}>
                      <strong>{symbol}</strong>
                      <span>{data.last_price == null ? "—" : formatNumber(data.last_price, 6)}</span>
                      <span className="symbol-meta">
                        <span>{formatNumber(data.age_ms, 0)} ms</span>
                        <small>{data.source || "unknown"} · {data.timestamp_kind === "exchange" ? "交易所时间" : data.timestamp_kind === "local_received" ? "本地接收时间" : "时间来源未知"} · {formatTimestamp(data.last_timestamp_ms)} · 接收 {formatTimestamp(data.received_at_ms)}</small>
                      </span>
                      <StatusPill value={data.status} />
                    </div>
                  ))}
                </div>
              ) : <p className="empty">等待行情数据。</p>}
              {(health?.alerts || []).length > 0 && (
                <div className="alert-list">
                  {health.alerts.map((alert, index) => (
                    <p key={index}>{alert.symbol} 行情陈旧：{formatNumber(alert.age_ms, 0)} ms</p>
                  ))}
                </div>
              )}
            </Panel>
      </div>

      <div className={`feature-page ${activeFeature === "risk" ? "active" : ""}`}>
          <Panel id="risk-control" title="人工风险控制" className="admin-panel">
            <div className="admin-controls">
              <p className="hint">人工操作已停用：尚未配置经批准的替代身份认证。</p>
              <div className="admin-buttons">
                <button className="button-danger" disabled={busy} onClick={() => adminAction("pause")}>暂停新开仓</button>
                <button className="button-secondary" disabled={busy} onClick={() => adminAction("resume")}>恢复新开仓</button>
                <button
                  className="button-danger"
                  disabled={busy}
                  onClick={() => adminAction("emergency-close")}
                >
                  紧急平仓（仅模拟）
                </button>
              </div>
            </div>
            <p className="hint">暂停不会自动撤销已有订单或平仓。紧急平仓仅使用新鲜有效公开REST报价执行模拟平仓；行情无效、过期或不可用时拒绝操作。为防止未认证操作，暂停、恢复、紧急平仓和研究审批均暂时关闭。</p>
          </Panel>      </div>



      <div className={`feature-page ${activeFeature === "ai" ? "active" : ""}`}>
          <Panel id="ai-research" title="AI研究作业人工审批（仅回测）" className="review-panel">
            <div className="research-toolbar">
              <p className="hint">研究审批接口暂时关闭。批准只会将任务放入回测队列，不会修改风控参数、晋级策略、部署或下单。</p>
              <button className="button-secondary" disabled={researchLoading} onClick={loadResearchJobs}>
                {researchLoading ? "读取中…" : "刷新待审批任务"}
              </button>
            </div>
            {researchError && <p className="empty" role="alert">{researchError}</p>}
            {researchJobs.length ? (
              <div className="research-job-list">
                {researchJobs.map((job) => {
                  const form = researchForms[job.job_id] || {};
                  const candidate = job.candidate || {};
                  return (
                    <article className="research-job" key={job.job_id}>
                      <div className="research-job-heading">
                        <strong>{candidate.hypothesis || "未命名研究假设"}</strong>
                        <span className="mono">{job.job_id}</span>
                      </div>
                      <p className="hint">创建者：{job.created_by || "—"} · {formatTimestamp(job.created_at)}</p>
                      <p>{candidate.scope ? JSON.stringify(candidate.scope) : "未提供研究范围"}</p>
                      <p className="hint">证据引用：{Array.isArray(candidate.evidence_refs) ? candidate.evidence_refs.join("、") : "—"}</p>
                      {Array.isArray(candidate.required_validation) && (
                        <ul className="validation-list">
                          {candidate.required_validation.map((item, index) => <li key={index}>{item}</li>)}
                        </ul>
                      )}
                      <div className="research-approval-fields">
                        <label>
                          策略ID
                          <input value={form.strategy_id ?? ""} onChange={(event) => updateResearchForm(job.job_id, "strategy_id", event.target.value)} placeholder="例如 trend_following" />
                        </label>
                        <label>
                          候选版本
                          <input type="number" min="1" step="1" value={form.candidate_version ?? ""} onChange={(event) => updateResearchForm(job.job_id, "candidate_version", event.target.value)} placeholder="正整数版本号" />
                        </label>
                        <label className="field-wide">
                          数据集 SHA-256
                          <input value={form.dataset_sha256 ?? ""} onChange={(event) => updateResearchForm(job.job_id, "dataset_sha256", event.target.value)} placeholder="64位小写哈希" autoComplete="off" />
                        </label>
                        <label>
                          行情市场
                          <select value={form.price_market ?? "spot"} onChange={(event) => updateResearchForm(job.job_id, "price_market", event.target.value)}>
                            <option value="spot">现货</option>
                            <option value="perpetual">永续合约</option>
                          </select>
                        </label>
                        <label className="field-wide">
                          人工审批理由
                          <textarea value={form.approval_note ?? ""} onChange={(event) => updateResearchForm(job.job_id, "approval_note", event.target.value)} maxLength={1000} rows={2} placeholder="说明证据审查和进入回测的原因" />
                        </label>
                      </div>
                      <div className="admin-buttons">
                        <button disabled={busy || Boolean(researchBusyJob)} onClick={() => approveResearchJob(job.job_id)}>
                          {researchBusyJob === job.job_id ? "处理中…" : "批准进入回测"}
                        </button>
                        <button className="button-danger" disabled={busy || Boolean(researchBusyJob)} onClick={() => rejectResearchJob(job.job_id)}>
                          拒绝
                        </button>
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : (
              <p className="empty">{researchLoading ? "正在读取待审批任务…" : "尚未加载研究任务，或当前没有待审批任务。"}</p>
            )}
          </Panel>      </div>



      <div className={`feature-page ${activeFeature === "review" ? "active" : ""}`}>
          <Panel id="trade-review" title="证据化交易复盘" className="review-panel">
            <div className="review-summary">
              <div><span>已平仓交易</span><strong>{review?.total_trades ?? 0}</strong></div>
              <div><span>净盈亏</span><strong>{formatNumber(review?.summary?.net_pnl)} USDT</strong></div>
              <div><span>平均R倍数</span><strong>{formatNumber(review?.summary?.average_r_multiple, 3)}</strong></div>
              <div><span>累计手续费</span><strong>{formatNumber(review?.summary?.fees)} USDT</strong></div>
            </div>
            <PerformanceCurve evidence={review?.evidence} />
            {reviewError ? (
              <p className="empty">复盘暂不可用：{reviewError}。账户和行情监控仍可独立使用。</p>
            ) : (review?.findings || []).length ? (
              <div className="finding-list">
                {review.findings.map((finding) => (
                  <article key={finding.finding_id}>
                    <strong>{finding.statement}</strong>
                    <span>样本 {finding.sample_size} · 证据 {finding.evidence_refs.join(", ")}</span>
                  </article>
                ))}
              </div>
            ) : <p className="empty">当前样本尚未形成满足最小样本数的亏损聚类。</p>}
            <p className="hint">报告只总结已平仓交易证据并提出待验证假设，不推断因果，也不会自动修改策略。</p>
          </Panel>      </div>



      <div className={`feature-page ${activeFeature === "funding" ? "active" : ""}`}>
          <Panel id="funding-research" title="资金费率套利研究（只读）" className="review-panel">
            {fundingError ? (
              <p className="empty">研究数据暂不可用：{fundingError}</p>
            ) : fundingOpportunities.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>交易对</th><th>预测资金费率</th><th>基差</th><th>评估决策</th><th>执行</th></tr></thead>
                  <tbody>
                    {fundingOpportunities.map((item, index) => {
                      const forecast = item.payload?.forecast?.forecast?.predicted_funding_rate;
                      const basis = item.payload?.market_snapshot?.spot_perpetual_basis_rate;
                      const decision = item.payload?.evaluation?.decision || "HOLD";
                      return (
                        <tr key={`${item.symbol}-${item.evaluated_at_ms}-${index}`}>
                          <td>{item.symbol}</td>
                          <td>{formatNumber(typeof forecast === "number" ? forecast * 100 : null, 4)}%</td>
                          <td>{formatNumber(typeof basis === "number" ? basis * 10000 : null, 2)} bps</td>
                          <td><StatusPill value={decision === "SIMULATED_CANDIDATE" ? "candidate" : "paused"} /></td>
                          <td><StatusPill value="research_only" /></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">暂无资金费率研究快照。需要独立启用研究扫描器并积累真实结算样本。</p>}
            <p className="hint">研究候选不等于可执行交易；该扫描器不创建模拟仓位，不执行双腿订单，也不接入实盘。</p>
          </Panel>      </div>



      <div className={`feature-page ${activeFeature === "paper" ? "active" : ""}`}>
          <Panel id="paper-orders" title="最近模拟订单">
            {orders.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>订单ID</th><th>交易对</th><th>方向</th><th>状态</th><th>成交数量</th></tr></thead>
                  <tbody>
                    {orders.map((order, index) => (
                      <tr key={order.order_id || index}>
                        <td className="mono">{order.order_id || "—"}</td>
                        <td>{order.symbol || "—"}</td>
                        <td>{order.side ? translateStatus(order.side) : "—"}</td>
                        <td><StatusPill value={order.status} /></td>
                        <td>{formatNumber(order.filled_quantity, 6)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">暂无订单记录。</p>}
          </Panel>      </div>


      </>

      {error && <div className="toast error" role="alert">{error}</div>}
      {notice && <div className="toast success" role="status">{notice}</div>}
      <footer>仅模拟交易 · 默认不执行真实资金操作 · 无需 API Key · 单人自用 Paper 模拟</footer>
    </main>
  );
}


export default function App() {
  const [authStatus, setAuthStatus] = useState("checking");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  useEffect(() => {
    let active = true;
    request("/api/v1/auth/session").then((data) => {
      if (!active) return;
      if (data.authenticated === true && typeof data.csrf_token === "string" && data.csrf_token.length > 0) {
        activeCsrfToken = data.csrf_token;
        setAuthStatus("authenticated");
      } else {
        activeCsrfToken = "";
        setAuthStatus("unauthenticated");
      }
    }).catch((error) => {
      if (!active) return;
      activeCsrfToken = "";
      setAuthError(error.message || "无法验证登录状态，请检查服务连接。");
      setAuthStatus("unauthenticated");
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const expire = () => {
      activeCsrfToken = "";
      setPassword("");
      setAuthError("登录状态已失效，请重新登录。");
      setAuthStatus("unauthenticated");
    };
    window.addEventListener("paper-auth-expired", expire);
    return () => window.removeEventListener("paper-auth-expired", expire);
  }, []);

  const handleLogin = async (event) => {
    event.preventDefault();
    if (!password || loginBusy) return;
    setLoginBusy(true);
    setAuthError("");
    try {
      const data = await request("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ password }) });
      if (data.authenticated !== true || typeof data.csrf_token !== "string" || !data.csrf_token) throw new Error("登录响应无效");
      activeCsrfToken = data.csrf_token;
      setPassword("");
      setAuthStatus("authenticated");
    } catch (error) {
      activeCsrfToken = "";
      setAuthError(error.message || "登录失败，请检查密码或服务状态。");
    } finally {
      setLoginBusy(false);
    }
  };

  const handleLogout = async () => {
    setAuthError("");
    try {
      await request("/api/v1/auth/logout", { method: "POST", body: JSON.stringify({}) });
      activeCsrfToken = "";
      setPassword("");
      setAuthStatus("unauthenticated");
    } catch (error) {
      if (error.status === 401) {
        activeCsrfToken = "";
        setAuthStatus("unauthenticated");
      }
      setAuthError(error.message || "退出登录失败。");
    }
  };

  if (authStatus === "checking") return <main className="auth-shell"><section className="auth-panel"><h1>正在验证登录状态</h1><p>请稍候…</p></section></main>;
  if (authStatus === "authenticated") return <Dashboard onLogout={handleLogout} />;
  return (
    <main className="auth-shell">
      <form className="auth-panel" onSubmit={handleLogin}>
        <p className="auth-eyebrow">AI TRADING CONSOLE</p>
        <h1>模拟交易控制台</h1>
        <p className="auth-subhead">请登录后访问受保护的模拟交易面板。</p>
        <label htmlFor="paper-password">登录密码</label>
        <input id="paper-password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required />
        {authError && <p className="auth-error" role="alert">{authError}</p>}
        <button type="submit" disabled={loginBusy || !password}>{loginBusy ? "正在验证…" : "登录"}</button>
        <p className="auth-footnote">仅模拟交易 · 不执行真实资金操作</p>
      </form>
    </main>
  );
}
