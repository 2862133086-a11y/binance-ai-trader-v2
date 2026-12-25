# React模拟交易控制台

## 功能

- 只读API密钥连接；管理员密钥单独输入，用于暂停/恢复新开仓及人工紧急模拟平仓。
- 展示运行状态、模拟账户余额、持仓、止损/止盈、行情健康、陈旧行情告警和最近50笔模拟订单。
- 每15秒刷新；断开连接会清空页面内存中的凭证。
- 紧急平仓按钮必须二次确认，只使用新鲜有效公开REST报价；报价失效或过期时拒绝操作，并记录操作员标识和原因。
- 不调用真实交易接口，不提供真实下单按钮；紧急平仓仅影响本地模拟账户。

## 本地开发

```bash
cd frontend
npm install
npm run dev
```

Vite开发服务器只监听`127.0.0.1:5173`，并将`/api`与`/healthz`代理到本机`127.0.0.1:8000`。需先按项目README启动FastAPI模拟控制面。

## 生产构建

```bash
npm install
npm run build
```

构建产物位于`frontend/dist`。建议由Nginx等静态文件服务器托管，并将`/api`和`/healthz`反向代理到仅监听本机的FastAPI服务。不要把后端密钥写入Vite环境变量或前端构建产物。

凭证只保存在React组件内存中，不写入localStorage、sessionStorage、Cookie或URL。浏览器仍可能受本机恶意扩展、XSS或终端恶意软件影响；生产部署必须使用TLS、严格CSP和可信来源。

资金费率研究面板会读取最近30天机会快照；需单独启动`binance-funding-research.service`并积累足够历史结算数据。面板只展示研究候选，不提供资金费套利下单操作。


## iPhone / iPad安装（PWA）

生产环境需通过HTTPS域名托管前端，并将 `/api`、`/healthz`安全反向代理到FastAPI。构建后会提供Web App Manifest和仅缓存静态应用外壳的Service Worker；API、健康检查、带Authorization请求和任何非GET请求均不进入缓存。离线时只显示应用外壳，不会伪造行情、账户或订单数据。

在iPhone/iPad上使用Safari打开HTTPS控制台地址，点分享按钮，选择“添加到主屏幕”，然后从主屏幕启动。首次连接时仍需手动输入只读API密钥；凭证仅留在页面内存中，断开或刷新后清除。管理员密钥仅在执行管理员操作时输入。不要在公共设备上保存凭证。

这是可安装的网页应用（PWA），不是App Store原生应用，也不包含后台自动交易或真实下单功能。iOS安装/图标展示仍需在真实iPhone/iPad和正式HTTPS域名上人工验收。


CI现已增加前端生产构建和PWA资源存在性检查。真实iOS设备、正式HTTPS域名、CSP和反向代理仍需人工验收。
