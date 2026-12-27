import { useCallback, useEffect, useMemo, useState } from "react";
import { translateStatus } from "./i18n/zh-CN.js";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

let activeCsrfToken = "";

async function request(path, options = {}) {
  const apiUrl = new URL(`${API_BASE}${path}`, window.location.origin);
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
    : normalized === "critical"
      ? "critical"
      : ["warning", "degraded", "stale", "error", "paused", "background_error", "rejected"].includes(normalized)
        ? "warn"
        : "neutral";
  return <span className={`pill ${kind}`} title={raw}>{translateStatus(raw)}</span>;
}

function Panel({ title, action, children, className = "" }) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-heading">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </section>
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
  const [systemHealth, setSystemHealth] = useState(null);
  const [systemHealthError, setSystemHealthError] = useState("");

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
        const response = await fetch("/research/altcoin-research.json", {
          cache: "no-store",
          redirect: "error",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`研究快照暂不可用（HTTP ${response.status}）`);
        const payload = await response.json();
        if (
          payload?.schema_version !== 1
          || !Array.isArray(payload.results)
          || payload.results.length > 20
          || !payload.results.every((item) => (
            item !== null
            && typeof item === "object"
            && !Array.isArray(item)
            && typeof item.symbol === "string"
            && /^[A-Z0-9]{1,26}USDT$/.test(item.symbol)
            && item.market !== null
            && typeof item.market === "object"
            && !Array.isArray(item.market)
          ))
          || payload.trading_enabled !== false
          || payload.research_only !== true
        ) {
          throw new Error("研究快照格式或安全标记无效");
        }
        setAltcoinSnapshot(payload);
        setAltcoinSnapshotError("");
      } catch (cause) {
        if (cause.name !== "AbortError") {
          setAltcoinSnapshot(null);
          setAltcoinSnapshotError(cause.message || "研究快照读取失败");
        }
      }
    };
    refreshAltcoinSnapshot();
    const timer = window.setInterval(refreshAltcoinSnapshot, 10_000);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const refreshSystemHealth = async () => {
      try {
        const response = await fetch("/status/system-health.json", { cache: "no-store", redirect: "error", signal: controller.signal });
        if (!response.ok) throw new Error("健康快照暂不可用");
        const data = await response.json();
        const levels = ["healthy", "warning", "critical"];
        const timestamp = Date.parse(data?.checked_at ?? "");
        const age = Date.now() - timestamp;
        if (data?.schema_version !== 1 || !Number.isFinite(timestamp) || age < -60000 || age > 180000 || !levels.includes(data.overall) || ![data.services?.api, data.services?.research, data.services?.website, data.research_data, data.resources?.disk, data.resources?.memory, data.resources?.load].every((value) => levels.includes(value)) || Object.keys(data).sort().join(",") !== "checked_at,overall,research_data,resources,schema_version,services" || Object.keys(data.services).sort().join(",") !== "api,research,website" || Object.keys(data.resources).sort().join(",") !== "disk,load,memory") throw new Error("健康快照格式或新鲜度校验失败");
        setSystemHealth(data);
        setSystemHealthError("");
      } catch (cause) {
        if (cause.name !== "AbortError") {
          setSystemHealth(null);
          setSystemHealthError("健康状态暂不可用，请稍后刷新");
        }
      }
    };
    refreshSystemHealth();
    const timer = window.setInterval(refreshSystemHealth, 15000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, []);

  const altcoinScannedAtMs = Date.parse(altcoinSnapshot?.scanned_at ?? "");
  const altcoinNowMs = Date.now();
  const altcoinSnapshotFresh = Number.isFinite(altcoinScannedAtMs)
    && altcoinScannedAtMs <= altcoinNowMs
    && altcoinNowMs - altcoinScannedAtMs <= 600_000;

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
        <div className="topbar-actions">
          <button type="button" className="logout-button" onClick={onLogout}>退出登录</button>
          <div className="mode-tag"><span /> 模拟模式</div>
        </div>
      </header>

      <section className="panel system-health-panel">
        <div className="panel-heading"><h2>服务器健康监控</h2><span className="mono">只读 · 每15秒刷新</span></div>
        {systemHealth ? <>
          <div className="system-health-grid">
            <div><span>整体状态</span><strong><StatusPill value={systemHealth.overall} /></strong></div>
            <div><span>交易控制 API</span><strong><StatusPill value={systemHealth.services.api} /></strong></div>
            <div><span>研究服务</span><strong><StatusPill value={systemHealth.services.research} /></strong></div>
            <div><span>网站服务</span><strong><StatusPill value={systemHealth.services.website} /></strong></div>
            <div><span>研究行情数据</span><strong><StatusPill value={systemHealth.research_data} /></strong></div>
            <div><span>磁盘空间</span><strong><StatusPill value={systemHealth.resources.disk} /></strong></div>
            <div><span>可用内存</span><strong><StatusPill value={systemHealth.resources.memory} /></strong></div>
            <div><span>系统负载</span><strong><StatusPill value={systemHealth.resources.load} /></strong></div>
          </div>
          <p className="hint">最近检查：{new Date(systemHealth.checked_at).toLocaleString("zh-CN", { hour12: false })}</p>
        </> : <p className="empty">{systemHealthError || "正在读取服务器健康状态…"}</p>}
        <p className="hint">此面板仅展示只读状态，不公开账户、订单、持仓或密钥，也不具备交易执行权限。</p>
      </section>

      <>
          <div className="toolbar">
            <div className="connection"><span className="live-dot" /> 控制 API 自动连接 · 每15秒刷新</div>
          </div>
          {runtime?.status === "disconnected" && (
            <p className="hint">控制 API 已连接；请确认模拟运行时状态。</p>
          )}

          <div className="metric-grid">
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

          <Panel title="美股市场观察（只读行情）" className="review-panel">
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


          <Panel title="山寨币异动研究（公开行情只读）" className="review-panel">
            {altcoinSnapshot && altcoinSnapshotFresh ? (
              <>
                <div className="review-summary">
                  <div><span>扫描状态</span><strong><StatusPill value={altcoinSnapshot.status} /></strong></div>
                  <div><span>扫描数量</span><strong>{altcoinSnapshot.scanned ?? 0}</strong></div>
                  <div><span>筛选候选总数</span><strong>{altcoinSnapshot.candidate_count ?? 0}</strong></div>
                  <div><span>实际分析结果数</span><strong>{altcoinSnapshot.results.length}</strong></div>
                  <div><span>研究预警</span><strong>{altcoinSnapshot.alert_count ?? 0}</strong></div>
                </div>
                <p className="hint">最近扫描：{altcoinSnapshot.scanned_at || "—"} · 错误数量：{altcoinSnapshot.error_count ?? 0} · 数据状态：有效 · 自动刷新间隔10秒</p>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>交易对</th><th>阶段</th><th>异动评分</th><th>预警</th><th>涨跌幅</th><th>最新价格</th></tr></thead>
                    <tbody>
                      {altcoinSnapshot.results.map((item) => (
                        <tr key={item.symbol}>
                          <td>{item.symbol}</td>
                          <td>{item.stage || "—"}</td>
                          <td>{formatNumber(item.anomaly_score, 2)}</td>
                          <td><StatusPill value={item.alert ? "alert" : item.status === "success" ? "observe_only" : "error"} /></td>
                          <td>{item.market?.price_change_percent == null ? "—" : `${formatNumber(item.market.price_change_percent, 2)}%`}</td>
                          <td>{formatNumber(item.market?.last_price, 6)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {!altcoinSnapshot.results.length && <p className="empty">本轮没有可展示的有效币种结果。</p>}
              </>
            ) : (
              <p className="empty">{altcoinSnapshotError || (altcoinSnapshot ? "研究快照已过期或时间戳无效，数据不可用。" : "等待独立山寨币研究服务发布首份快照。") }</p>
            )}
            <p className="hint">仅公开行情研究观察，不构成交易建议，不提供可执行开仓/做空信号，不触发模拟订单或实盘订单。快照过期时应以数据不可用处理。</p>
          </Panel>

          <Panel title="最近策略扫描" className="review-panel">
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
          </Panel>

          <div className="content-grid">
            <Panel title="账户与持仓">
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

            <Panel title="行情健康">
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

          <Panel title="人工风险控制" className="admin-panel">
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
          </Panel>

          <Panel title="AI研究作业人工审批（仅回测）" className="review-panel">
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
          </Panel>

          <Panel title="证据化交易复盘" className="review-panel">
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
          </Panel>

          <Panel title="资金费率套利研究（只读）" className="review-panel">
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
          </Panel>

          <Panel title="最近模拟订单">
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
          </Panel>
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
      const data = await request("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      if (data.authenticated !== true || typeof data.csrf_token !== "string" || !data.csrf_token) {
        throw new Error("登录响应无效");
      }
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
      await request("/api/v1/auth/logout", { method: "POST" });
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

  if (authStatus === "checking") {
    return <main className="auth-shell"><section className="auth-panel"><h1>正在验证登录状态</h1><p>请稍候…</p></section></main>;
  }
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
