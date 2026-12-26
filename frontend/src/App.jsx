import { useCallback, useEffect, useMemo, useState } from "react";
import { translateStatus } from "./i18n/zh-CN.js";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

async function request(path, token, options = {}) {
  const apiUrl = new URL(`${API_BASE}${path}`, window.location.origin);
  if (apiUrl.origin !== window.location.origin) {
    throw new Error("API 地址必须与控制台同源");
  }
  const response = await fetch(`${apiUrl.pathname}${apiUrl.search}`, {
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      Authorization: `Bearer ${token}`,
      ...(options.headers || {}),
    },
    cache: "no-store",
    redirect: "error",
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || `HTTP ${response.status}`);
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

export default function App() {
  const [readKey, setReadKey] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [operatorId, setOperatorId] = useState("");
  const [connected, setConnected] = useState(false);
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

  const loadDashboard = useCallback(async (token, signal) => {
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
      optional(request("/api/v1/runtime/status", token, headers)),
      optional(request("/api/v1/paper/account", token, headers)),
      optional(request("/api/v1/market-data/health", token, headers)),
      optional(request("/api/v1/paper/orders", token, headers)),
      optional(request("/api/v1/paper/review", token, headers)),
      optional(request("/api/v1/funding-arbitrage/opportunities?lookback_days=30&limit=50", token, headers)),
      optional(request("/api/v1/equities/quotes", token, headers)),
      optional(request("/api/v1/market-data/cross-market-context?crypto_symbol=BTCUSDT&equity_symbol=SPY&interval=5m&limit=60", token, headers)),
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

  const connect = async (event) => {
    event.preventDefault();
    if (!readKey.trim()) return;
    setBusy(true);
    setError("");
    try {
      await loadDashboard(readKey.trim());
    } catch (cause) {
      setConnected(false);
      setError(cause.message || "连接失败");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!connected || !readKey) return undefined;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      loadDashboard(readKey, controller.signal).catch((cause) => {
        if (cause.name !== "AbortError") setError(cause.message || "刷新失败");
      });
    }, 15_000);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [connected, readKey, loadDashboard]);

  const accountPosition = account?.position;
  const scanResults = Array.isArray(runtime?.results) ? runtime.results : [];
  const marketSymbols = useMemo(
    () => Object.entries(health?.symbols || {}),
    [health],
  );

  const adminAction = async (action) => {
    if (action === "emergency-close" && !window.confirm(
      "确认使用最新有效公开行情，对当前持仓执行模拟紧急平仓？此操作不可撤销。",
    )) {
      return;
    }
    if (!adminKey.trim() || !operatorId.trim()) {
      setError("需要管理员密钥和操作员标识");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const body = action === "pause"
        ? { reason: "dashboard manual pause" }
        : action === "emergency-close"
          ? { reason: "dashboard emergency close" }
          : null;
      const result = await request(
        `/api/v1/paper/${action}`,
        adminKey.trim(),
        {
          method: "POST",
          headers: { "X-Operator-ID": operatorId.trim() },
          ...(body ? { body: JSON.stringify(body) } : {}),
        },
      );
      await loadDashboard(readKey);
      if (action === "pause") {
        setNotice("已暂停新开仓");
      } else if (action === "resume") {
        setNotice("已恢复新开仓");
      } else if (result.status === "closed") {
        setNotice("模拟紧急平仓已完成");
      } else {
        setError(result.reason || "模拟紧急平仓未能安全完成，请人工核对");
      }
      return result;
    } catch (cause) {
      setError(cause.message || "管理员操作失败");
    } finally {
      setBusy(false);
    }
  };

  const loadResearchJobs = async () => {
    if (!adminKey.trim()) {
      setResearchError("需要具名研究审批管理员密钥；共享管理员密钥不具备研究审批权限。");
      return;
    }
    setResearchLoading(true);
    setResearchError("");
    try {
      const result = await request(
        "/api/v1/research/jobs?status=proposed&limit=20",
        adminKey.trim(),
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
      await request("/api/v1/research/jobs/" + jobId + "/approve", adminKey.trim(), {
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
      await request("/api/v1/research/jobs/" + jobId + "/reject", adminKey.trim(), {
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
    setAdminKey("");
    setReadKey("");
    setOperatorId("");
    setNotice("");
    setError("");
  };

  return (
    <main className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">AI量化交易平台 · 仅模拟</p>
          <h1>模拟交易控制台</h1>
          <p className="subhead">只读监控与人工暂停控制，不提供真实交易入口。</p>
        </div>
        <div className="mode-tag"><span /> 模拟模式</div>
      </header>

      {!connected ? (
        <Panel title="连接模拟交易服务" className="connect-panel">
          <form onSubmit={connect} className="connect-form">
            <label>
              只读 API 密钥
              <input
                type="password"
                value={readKey}
                onChange={(event) => setReadKey(event.target.value)}
                autoComplete="off"
                placeholder="PAPER_API_KEY"
              />
            </label>
            <button disabled={busy || !readKey.trim()}>{busy ? "连接中…" : "连接"}</button>
          </form>
          <p className="hint">首次使用需由服务器管理员创建并安全交付只读 API 密钥；此页面不会自行生成密钥。密钥仅保存在当前页面内存中，刷新或断开后清除，不写入 localStorage。</p>
        </Panel>
      ) : (
        <>
          <div className="toolbar">
            <div className="connection"><span className="live-dot" /> 控制 API 已连接 · 每15秒刷新</div>
            <button className="button-secondary" onClick={disconnect}>断开并清除密钥</button>
          </div>
          {runtime?.status === "disconnected" && (
            <p className="hint">认证已通过，控制 API 在线；模拟交易运行时按安全要求保持关闭，因此账户、行情与订单业务数据暂不可用。</p>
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
              <label>
                管理员 / 具名审批密钥
                <input
                  type="password"
                  value={adminKey}
                  onChange={(event) => setAdminKey(event.target.value)}
                  autoComplete="off"
                  placeholder="PAPER_ADMIN_OPERATOR_KEYS中的独立密钥"
                />
              </label>
              <label>
                操作员标识
                <input
                  value={operatorId}
                  onChange={(event) => setOperatorId(event.target.value)}
                  autoComplete="off"
                  maxLength={128}
                  placeholder="例如 risk-operator"
                />
              </label>
              <div className="admin-buttons">
                <button className="button-danger" disabled={busy} onClick={() => adminAction("pause")}>暂停新开仓</button>
                <button className="button-secondary" disabled={busy} onClick={() => adminAction("resume")}>恢复新开仓</button>
                <button
                  className="button-danger"
                  disabled={busy || !accountPosition}
                  onClick={() => adminAction("emergency-close")}
                >
                  紧急平仓（仅模拟）
                </button>
              </div>
            </div>
            <p className="hint">暂停不会自动撤销已有订单或平仓。紧急平仓仅使用新鲜有效公开REST报价执行模拟平仓；行情无效、过期或不可用时拒绝操作。研究审批接口只接受具名管理员独立密钥，并以服务端密钥映射确定审批人，不采信手填操作员标识。</p>
          </Panel>

          <Panel title="AI研究作业人工审批（仅回测）" className="review-panel">
            <div className="research-toolbar">
              <p className="hint">需要具名研究审批管理员密钥。批准只会将任务放入回测队列，不会修改风控参数、晋级策略、部署或下单。</p>
              <button className="button-secondary" disabled={researchLoading || !adminKey.trim()} onClick={loadResearchJobs}>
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
                        <button disabled={busy || Boolean(researchBusyJob) || !adminKey.trim()} onClick={() => approveResearchJob(job.job_id)}>
                          {researchBusyJob === job.job_id ? "处理中…" : "批准进入回测"}
                        </button>
                        <button className="button-danger" disabled={busy || Boolean(researchBusyJob) || !adminKey.trim()} onClick={() => rejectResearchJob(job.job_id)}>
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
      )}

      {error && <div className="toast error" role="alert">{error}</div>}
      {notice && <div className="toast success" role="status">{notice}</div>}
      <footer>仅模拟交易 · 默认不执行真实资金操作 · API凭证不持久化</footer>
    </main>
  );
}
