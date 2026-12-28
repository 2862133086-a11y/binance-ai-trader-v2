const SNAPSHOT_URL = "/research/altcoin-research.json";
const MAX_BYTES = 256 * 1024;
const MAX_AGE_MS = 5 * 60 * 1000;
const SYMBOL_PATTERN = /^[A-Z0-9]{1,26}USDT$/;
const SCORE_PARTS = [
  ["price_volatility", "价格异动与波动率", 20],
  ["volume_anomaly", "成交量异动", 20],
  ["moving_average_deviation", "均线偏离", 15],
  ["open_interest_change", "持仓量变化（OI）", 20],
  ["taker_pressure", "主动买卖力量", 10],
  ["crowding_funding", "多空拥挤及资金费率", 5],
  ["order_book_liquidity_change", "订单簿流动性变化", 10],
];

export function validateSnapshot(snapshot) {
  if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) throw new Error("快照不是有效对象");
  if (snapshot.schema_version !== 2 || snapshot.research_only !== true || snapshot.trading_enabled !== false) {
    throw new Error("快照版本或只读安全标记不符合要求");
  }
  if (!Array.isArray(snapshot.results) || snapshot.results.length > 20) throw new Error("研究结果数量或格式无效");
  if (typeof snapshot.scanned_at !== "string" || !Number.isFinite(Date.parse(snapshot.scanned_at))) throw new Error("扫描时间无效");
  if (Date.parse(snapshot.scanned_at) > Date.now() + 60_000) throw new Error("扫描时间在未来，已拒绝不可信快照");
  for (const item of snapshot.results) {
    if (!item || typeof item !== "object" || Array.isArray(item)
      || typeof item.symbol !== "string" || !SYMBOL_PATTERN.test(item.symbol)
      || item.underlying_type !== "COIN" || !item.market || typeof item.market !== "object" || Array.isArray(item.market)) {
      throw new Error("发现非 COIN 合约或无效研究记录，已拒绝整份快照");
    }
  }
  return snapshot;
}

function number(value, digits = 2) {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: digits }) : "—";
}
function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined && value !== null) node.textContent = String(value);
  return node;
}
function metric(label, value) {
  const node = element("div", "detail-metric");
  node.append(element("span", "", label), element("strong", "", value));
  return node;
}
function scoreValue(item) {
  return item?.anomaly_v2?.status === "success" && Number.isFinite(item.anomaly_v2.anomaly_score)
    ? item.anomaly_v2.anomaly_score : null;
}
function renderRanking(items, selectedSymbol) {
  const root = document.querySelector("#results");
  root.replaceChildren();
  items.forEach((item, index) => {
    const score = scoreValue(item);
    const direction = item.anomaly_v2?.direction;
    const quality = item.liquidity?.quality;
    const button = element("button", `ranking-item${item.symbol === selectedSymbol ? " selected" : ""}`);
    button.type = "button";
    button.setAttribute("aria-pressed", String(item.symbol === selectedSymbol));
    button.append(element("span", "rank-number", String(index + 1).padStart(2, "0")));
    const name = element("span", "rank-name");
    name.append(element("strong", "", item.symbol), element("small", "", direction === "up" ? "近1小时向上" : direction === "down" ? "近1小时向下" : direction === "neutral" ? "近1小时中性" : "方向不可用"));
    button.append(name);
    const scoreBox = element("span", "rank-score");
    scoreBox.append(element("strong", "", score === null ? (item.anomaly_v2?.status === "stale_data" ? "过期" : "采集中") : number(score)));
    scoreBox.append(element("small", "", quality === "good" ? "流动性良好" : quality === "fair" ? "流动性一般" : quality === "poor" ? "流动性很差" : "流动性待校准"));
    button.append(scoreBox);
    button.addEventListener("click", () => { selectedSymbol = item.symbol; renderCurrent(); });
    root.append(button);
  });
}
let currentSnapshot = null;
let selectedSymbol = "";
let currentQuery = "";
let sortKey = "anomaly_score_v2";
function sortedRows() {
  const rows = (currentSnapshot?.results || []).filter(item => item.symbol.includes(currentQuery));
  const value = item => sortKey === "volume_change_ratio" ? item.market?.volume_change_ratio
    : sortKey === "price_change_percent" ? item.market?.price_change_percent : scoreValue(item);
  return rows.sort((a,b) => {
    const av=value(a), bv=value(b), an=typeof av==="number"&&Number.isFinite(av), bn=typeof bv==="number"&&Number.isFinite(bv);
    if(an!==bn) return an ? -1 : 1;
    if(an && av!==bv) return bv-av;
    return a.symbol.localeCompare(b.symbol);
  });
}
function renderDetail(item) {
  const root = document.querySelector("#detail");
  root.replaceChildren();
  if (!item) { root.append(element("p","empty","没有匹配的币种。")); return; }
  const heading=element("div","detail-heading");
  heading.append(element("div","",item.symbol),element("span",`state-pill ${item.anomaly_v2?.status==="success"?"ok":"warn"}`,item.anomaly_v2?.status==="success"?"评分完整":item.anomaly_v2?.status||"状态未知"));
  root.append(heading);
  const cards=element("div","score-layout");
  const score=scoreValue(item);
  const scoreCard=element("div","score-card");
  scoreCard.append(element("span","","异动强度"),element("strong","",score===null?"—":number(score)),element("small","","/ 100 · 仅衡量异常程度"));
  if(score!==null){const track=element("div","score-track");const fill=element("i");fill.style.width=`${Math.max(0,Math.min(100,score))}%`;track.append(fill);scoreCard.append(track);}
  cards.append(scoreCard);
  const direction=item.anomaly_v2?.direction;
  const dir=element("div","signal-card");dir.append(element("span","","方向 · 近1小时"),element("strong",direction==="up"?"up":direction==="down"?"down":"",direction==="up"?"↑ 向上":direction==="down"?"↓ 向下":direction==="neutral"?"→ 中性":"不可用"),element("small","","根据最近12根已收盘5分钟K线"));cards.append(dir);
  const quality=item.liquidity?.quality;
  const liq=element("div","signal-card");liq.append(element("span","","流动性质量"),element("strong","",quality==="good"?"良好":quality==="fair"?"一般":quality==="poor"?"很差":"待校准"),element("small","","独立于异动强度评分"));cards.append(liq);
  root.append(cards);
  root.append(element("h3","subsection-title","七项评分拆解"));
  const parts=element("div","score-parts");
  for(const [key,label,weight] of SCORE_PARTS){
    const value=item.anomaly_v2?.score_components?.[key];
    const row=element("div","score-part");
    const top=element("div","score-part-top");top.append(element("span","",label),element("strong","",`${typeof value==="number"&&Number.isFinite(value)?number(value):"—"} / ${weight}`));
    const track=element("div","part-track");const fill=element("i");fill.style.width=typeof value==="number"&&Number.isFinite(value)?`${Math.max(0,Math.min(100,value/weight*100))}%`:"0%";track.append(fill);
    row.append(top,track);parts.append(row);
  }
  root.append(parts,element("h3","subsection-title","市场与盘口指标"));
  const grid=element("div","detail-grid");
  grid.append(
    metric("24小时涨跌",item.market?.price_change_percent==null?"—":`${number(item.market.price_change_percent)}%`),
    metric("成交量倍数",item.market?.volume_change_ratio==null?"—":`${number(item.market.volume_change_ratio)}x`),
    metric("最新价格",number(item.market?.last_price,6)),
    metric("盘口价差",item.liquidity?.spread_bps==null?"—":`${number(item.liquidity.spread_bps)} bps`),
    metric("盘口深度",item.liquidity?.depth_usdt==null?"—":`${number(item.liquidity.depth_usdt,0)} USDT`),
    metric("深度变化",item.liquidity?.depth_change_percent==null?"—":`${number(item.liquidity.depth_change_percent)}%`),
    metric("价差变化",item.liquidity?.spread_change_percent==null?"—":`${number(item.liquidity.spread_change_percent)}%`),
    metric("买卖盘失衡",item.liquidity?.book_imbalance==null?"—":number(item.liquidity.book_imbalance,3))
  );
  root.append(grid);
  if(item.anomaly_v2?.status!=="success") root.append(element("p","warning","评分尚未完整；缺失指标不会补零或重新分配权重。"));
}
function renderCurrent() {
  const rows=sortedRows();
  if(!rows.some(item=>item.symbol===selectedSymbol)) selectedSymbol=rows[0]?.symbol||"";
  const selected=rows.find(item=>item.symbol===selectedSymbol)||null;
  renderRanking(rows,selectedSymbol);
  renderDetail(selected);
  document.querySelector("#message").hidden=rows.length>0;
  document.querySelector("#message").textContent=currentSnapshot?.results?.length===0?"当前快照没有研究结果。":"没有找到匹配的币种。";
}
function render(snapshot) {
  currentSnapshot=snapshot;
  const scannedAt=new Date(snapshot.scanned_at);
  const age=Date.now()-scannedAt.getTime();
  document.querySelector("#scan-status").textContent=snapshot.status||"unknown";
  document.querySelector("#scanned-count").textContent=number(snapshot.scanned,0);
  document.querySelector("#alert-count").textContent=number(snapshot.alert_count,0);
  document.querySelector("#result-count").textContent=number(snapshot.results.length,0);
  document.querySelector("#complete-count").textContent=number(snapshot.results.filter(x=>x.anomaly_v2?.status==="success").length,0);
  document.querySelector("#updated").textContent=`最近扫描：${scannedAt.toLocaleString("zh-CN",{hour12:false})}`;
  const freshness=document.querySelector("#freshness"), connection=document.querySelector("#connection");
  if(age < -60_000){freshness.textContent="时间异常";connection.textContent="快照时间异常";connection.className="status-dot error";}
  else if(age>MAX_AGE_MS){freshness.textContent=`数据已过期 · ${Math.floor(age/60000)} 分钟前`;connection.textContent="已读取，但数据陈旧";connection.className="status-dot warn";}
  else{freshness.textContent="数据时间有效";connection.textContent="研究快照已连接";connection.className="status-dot ok";}
  renderCurrent();
}
export async function readBoundedResponse(response,limit=MAX_BYTES){
  const declared=response.headers?.get?.("content-length");
  if(declared&&/^\d+$/.test(declared)&&Number(declared)>limit)throw new Error("快照超过大小限制");
  if(!response.body?.getReader)throw new Error("浏览器不支持安全的流式快照读取");
  const reader=response.body.getReader(),chunks=[];let total=0;
  try{while(true){const {done,value}=await reader.read();if(done)break;total+=value.byteLength;if(total>limit){await reader.cancel();throw new Error("快照超过大小限制");}chunks.push(value);}}
  finally{reader.releaseLock();}
  const bytes=new Uint8Array(total);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
  return new TextDecoder("utf-8",{fatal:true}).decode(bytes);
}
async function refresh(){
  const button=document.querySelector("#refresh"),message=document.querySelector("#message");
  button.disabled=true;message.hidden=false;message.textContent="正在读取公开研究快照…";
  try{
    const response=await fetch(SNAPSHOT_URL,{method:"GET",cache:"no-store",credentials:"omit",redirect:"error",headers:{Accept:"application/json"}});
    if(!response.ok)throw new Error(`研究快照暂不可用（HTTP ${response.status}）`);
    const snapshot=validateSnapshot(JSON.parse(await readBoundedResponse(response)));
    render(snapshot);
  }catch(error){
    document.querySelector("#connection").textContent="研究数据不可用";document.querySelector("#connection").className="status-dot error";
    document.querySelector("#freshness").textContent="无法确认数据新鲜度";
    message.hidden=false;message.textContent=error instanceof Error?error.message:"读取研究快照失败";
  }finally{button.disabled=false;}
}
if(typeof document!=="undefined"){
  document.querySelector("#refresh").addEventListener("click",refresh);
  document.querySelector("#search").addEventListener("input",event=>{currentQuery=event.target.value.trim().toUpperCase();renderCurrent();});
  document.querySelector("#sort-by").addEventListener("change",event=>{sortKey=event.target.value;renderCurrent();});
  refresh();window.setInterval(refresh,30_000);
}
