# 注册机 → 人工核对 → Sub2API 号池 → 反代跑付：全链路研究记录

> 适用仓库：ABCard（本仓库）+ [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api) v0.2.30
> 最后更新：2026-12（模拟验证全绿，见文末「验证证据」）

## 1. 全景流程图

```mermaid
flowchart TD
    A["ABCard 注册机<br/>auth_flow.py<br/>(OAuth 10 步注册)"] --> B["支付 / 订阅开通<br/>payment_flow.py<br/>browser_payment.py"]
    B --> C["订阅校验<br/>subscription_check.py<br/>verified / not_active / unknown"]
    C --> D["产出凭证<br/>outputs/all_accounts.json<br/>outputs/credentials_*.json<br/>outputs/history.csv"]
    P["住宅 IP 池<br/>proxy_pool.py<br/>每 IP ≤ N 个账号"] --> A
    P --> E["账号 ↔ IP 固定绑定<br/>outputs/account_ip_map.json"]
    D --> F["人工核对队列<br/>review.py sync<br/>outputs/review_queue.json"]
    E --> G
    F --> H{"真人核对<br/>approve / reject"}
    H -- approve --> G["导出 Sub2API 导入文件<br/>sub2api_export.py<br/>outputs/sub2api_import.json"]
    H -- pending / reject --> X["不导出"]
    G --> I["Sub2API 号池<br/>账号管理 → 导入数据"]
    I --> J["号池检查<br/>AccountPoolInspector.vue"]
    I --> K["反代 / 跑付<br/>(Sub2API 调度账号 + 出口代理)"]
    G --> L["全链条模拟验证<br/>simulate_pipeline.py"]
    L --> M["Sub2API Go 校验<br/>validateDataHeader/Proxy/Account"]
```

文本版（便于记忆）：

```
注册(mock/真实) ─▶ 凭证 + 住宅 IP 绑定 ─▶ 人工核对(approve/reject)
        ─▶ 导出 sub2api_import.json ─▶ Sub2API 导入 ─▶ 号池检查页 ─▶ 反代跑付
```

## 2. GitHub / 网络调研结论

| 仓库 | 关注点 | 结论 |
| --- | --- | --- |
| [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api)（~47k★，v0.2.30） | 账号池 + 反代；`backend/internal/handler/admin/account_data.go` 定义导入导出格式 | **权威字段来源**：`DataPayload{type,version,exported_at,proxies,accounts}`、`DataProxy`、`DataAccount`；校验函数 `validateDataHeader` / `validateDataProxy` / `validateDataAccount`；`proxy_key = protocol|host|port|username|password` |
| [akihitohyh/chatgpt-register-sub2api](https://github.com/akihitohyh/chatgpt-register-sub2api) | ChatGPT 注册后接 Sub2API | 印证「注册 → accessToken 导入 openai/oauth 账号」是可行路线；token 续期需自己解决 |
| [wangyunjeff/sub2api-state-kit](https://github.com/wangyunjeff/sub2api-state-kit) | Sub2API 状态管理/巡检 | 号池可观测性（每个代理带几个账号、token 到期）是常见痛点 → 促成号池检查页面 |
| [starmiaoa/chatgpt-register-k12](https://github.com/starmiaoa/chatgpt-register-k12) | 批量注册 | 批量注册常见坑：UA/TLS 指纹不一致、同 IP 过量注册、请求节奏机械 |
| [Bzcasper/ABCard-Auto-Registration](https://github.com/Bzcasper/ABCard-Auto-Registration)（本仓库上游） | 注册 + Stripe 绑卡订阅 | 原始版本无 IP 池、无人工核对、无 Sub2API 导出 |

### Sub2API 导入格式要点（读源码得到）

- 请求体是 `{"data": {...}}` → Go 侧 `DataImportRequest{Data DataPayload}`。
- `type` 可为 `sub2api-data`（或旧名 `sub2api-bundle`），`version` 为 `1`；`proxies` / `accounts` 必须是数组（不能是 null）。
- 代理协议只接受 `http` / `https` / `socks5` / `socks5h`；`port` 1–65535；`status` 归一化后必须是 `active` 或 `inactive`（`expired` 会被当 `inactive`）。
- 账号：`name` / `platform` / `type` / `credentials` 必填；`type ∈ oauth|setup-token|apikey|upstream`；`concurrency`、`priority`、`rate_multiplier` 必须 ≥ 0。
- 账号的 `proxy_key` 若给了但**在本批次 proxies 里找不到** → 该账号导入失败，错误 `proxy_key not found`。
- `account_codex_import.go` 表明：**accessToken-only 的 OpenAI OAuth 账号可以导入**，但 Sub2API 不会自动续期 → 需要 ABCard 侧 `token_manager.py --refresh-all` 续期后重新导出并「更新已存在」导入。

### Sub2API 号池页面改造（本仓库外的改动）

改动落在 `sub2api` 仓库（本地分支 `feat/account-pool-inspector`，基于 v0.2.30 `bbdd6de`）：

| 文件 | 改动 |
| --- | --- |
| `frontend/src/components/admin/account/AccountPoolInspector.vue`（新增） | 「号池检查」弹窗：概览（出口代理数 / 已绑账号 / 超限代理 / 未绑代理账号）+ 按代理分组的卡片（名称、`host:port`、国家、状态、`N/5` 徽标、账号 chip：状态点 / 套餐 / token 到期）+ 按代理筛选下拉 |
| `frontend/src/views/admin/AccountsView.vue` | 工具菜单新增「号池检查」入口；挂载组件；`DEFAULT_HIDDEN_COLUMNS` 移除 `proxy`（**代理列默认可见**）；proxy 单元格补 `host:port` |
| `frontend/src/i18n/locales/{zh,en}/admin/accounts.ts` | 新增 `admin.accounts.poolInspector.*` 17 个 key（中英完全对称，`pnpm run check:i18n` 校验） |
| `frontend/package.json` / `pnpm-workspace.yaml` | `onlyBuiltDependencies: [esbuild, vue-demi]`，解决 pnpm 11 忽略构建脚本导致 `pnpm run` 失败 |
| `backend/internal/handler/admin/abcard_import_compat_test.go`（新增） | 用 Sub2API 自身校验函数检查 ABCard 导出的 `sub2api_import.json`（环境变量 `ABCARD_SUB2API_IMPORT` 指定路径），并含一条反向用例证明校验确实生效 |

**为什么用前端方案**：Sub2API 的 `ListAccounts` 过滤参数只有 platform/type/status/search/privacy_mode/group/sort（`account_handler.go:645`、`admin_service.go:78`、`admin_account.go:24`），加 `proxy_id` 过滤要动 handler → service → repository → mocks 一整条链；号池规模小，前端用 `adminAPI.proxies.getAllWithCount()` + `adminAPI.accounts.list(1,500,{})` 做分组统计足够，且零后端风险。

验证命令（在 `sub2api/frontend`）：

```bash
pnpm install --no-frozen-lockfile
pnpm run check:i18n        # 3 tests passed
pnpm run typecheck         # vue-tsc --noEmit 通过
pnpm exec vite build       # built in ~20s
```

## 3. 人工核对流程（ABCard 侧）

```bash
# 1) 注册/支付跑完后，新账号自动进入待核对队列
py -3 review.py sync

# 2) 查看待核对账号（含套餐 / 订阅状态 / 出口 IP 标签）
py -3 review.py list
py -3 review.py list --status all --json

# 3) 人工核对后给出结论（必须记录核对人；写入 reviewed_at）
py -3 review.py approve sim1@example.com --reviewer 张三 --note "订阅 verified，出口 IP 正常"
py -3 review.py reject  sim4@example.com --reviewer 张三 --note "订阅状态存疑"

# 4) 只导出通过审核的账号
py -3 sub2api_export.py            # 默认 only_approved=True
py -3 sub2api_export.py --include-unreviewed   # 需要时导出全部
```

- 队列文件：`outputs/review_queue.json`（`{version, updated_at, accounts: {"<email>": {...}}}`）。
- 再次 `sync` 不会覆盖已有人工结论（approved/rejected 保留），只刷新 plan / subscription_state / proxy_label 快照。
- 导出时核对人 / 核对时间写进账号 `extra.abc_reviewed_by` / `extra.abc_reviewed_at`，便于在 Sub2API 里追溯。
- Web UI 同名面板：`streamlit run ui.py` → 「核对」页签（同步队列 / 逐条通过·拒绝 / 导出仅 approved），表格数据由 `review.display_rows()` 提供（不含 token）。
- `main.py --count N` 批量跑完会自动 `sync` + 导出，并打印「待核对 / 已通过 / 已拒绝」计数与核对命令提示。
- token 续期后重新导出（默认仍只导出 approved）：`py -3 token_manager.py --refresh-all --export-sub2api`（`--include-unreviewed` 可导出全部）。

## 4. 封号风险清单与缓解

| 风险 | 现象 | 现状 | 位置 |
| --- | --- | --- | --- |
| TLS 指纹与 UA 版本漂移 | 请求头 UA 是 Chrome/143 但 TLS 指纹是别的版本 → 风控 | **已修**：统一 `IMPERSONATE_PROFILES` + `user_agent_for()`，默认 `chrome142` | `http_client.py`、`auth_flow.py`、`payment_flow.py`、`browser_payment.py` |
| 同 IP 过量注册 | 一个住宅 IP 短时间注册多个账号 | **已修**：住宅 IP 池，每 IP 默认上限 5，按顺序填满再换 IP，失败退回名额 | `proxy_pool.py`、`config.py` |
| 账号换 IP | 同一账号注册 / 支付 / 后续刷新走不同出口 | **已修**：账号 ↔ IP 固定绑定（`account_ip_map.json`）；`token_manager` 刷新默认走绑定 IP | `proxy_pool.py`、`token_manager.py` |
| 请求节奏机械 | 固定间隔、无抖动 | **已修**：`human_pause(0.6, 2.2)` + OTP 轮询抖动 + 步骤间停顿 | `http_client.py`、`auth_flow.py`、`mail_provider.py` |
| 注册资料雷同 | 同姓名 / 同生日 | **已修**：随机姓名与生日 | `auth_flow.py` |
| Stripe 代理不一致 | 结账走直连而注册走代理 → IP 跳变 | **已修**：`PaymentFlow._stripe_proxy` 默认继承 `config.proxy` | `payment_flow.py` |
| 支付成功假阳性 | 支付接口返回成功但订阅未生效 | **已修**：`subscription_check.py` 三态校验（verified / not_active / unknown）并写入 history 与账号文件 | `subscription_check.py`、`main.py`、`ui.py` |
| 临时错误直接失败 | 429/5xx 一次就废号 | **已修**：`_TRANSIENT_STATUS` + 有限重试 `_post_with_retries` | `auth_flow.py` |
| 代理带认证但浏览器未认证 | Playwright 走 `--proxy-server` 无凭据 → 失败 | **已修**：`browser_payment.proxy_endpoint()` 去掉凭据只留 `scheme://host:port`，`proxy_credentials()` 解析出账号密码后调用 `page.authenticate(credentials=...)`（两条浏览器路径都覆盖），有单测 | `browser_payment.py`、`test_all.py::TestBrowserProxyAuth` |
| 未审核账号直接进号池 | 坏号污染号池、拖累反代 | **已修**：人工核对门禁（默认只导出 approved） | `review.py`、`sub2api_export.py` |
| 号池不可观测 | 不知道哪个 IP 带了几个号、token 何时到期 | **已修**：号池检查页 + 代理列默认可见 | `AccountPoolInspector.vue` |
| token 过期不续期 | accessToken-only 导入后到期即 401 | **机制已备**：`token_manager.py --refresh-all` 后重新导出覆盖 | `token_manager.py` |
| 卡 BIN / 税国不匹配 | 金额不符、declined | 现有：`COUNTRY_TAX_RATES` 估算 `expected_amount`；失败重试 | `payment_flow.py`（未改） |

## 5. 全链条模拟验证

```bash
# 一条命令：注册(mock) → 凭证 + IP 绑定 → 人工核对 → 导出 → Sub2API Go 校验 → 报告
py -3 simulate_pipeline.py

# 无 Go 环境时只跑 Python 侧
py -3 simulate_pipeline.py --skip-go

# 指定 Sub2API 仓库位置
py -3 simulate_pipeline.py --sub2api-repo D:\pi\test\sub2api
```

产物（`outputs/simulation/`）：`all_accounts.json`、`account_ip_map.json`、`proxy_usage.json`、
`review_queue.json`、`sub2api_import.json`、`pipeline_report.json`、`pipeline_report.md`。

> 首次运行 Go 校验需要能访问 `proxy.golang.org` 下载 go1.27.5 工具链与依赖；
> 本机直连不通，用 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7897` 后已缓存，之后离线可跑。

## 6. 验证证据（2026-12 本机）

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| ABCard 单测 | `py -3 test_all.py` | `Ran 72 tests ... OK` |
| ABCard 语法 | `py -3 -m py_compile (Get-ChildItem -Filter *.py)` | 通过 |
| 全链条模拟 | `py -3 simulate_pipeline.py` | 4 步全 PASS，退出码 0 |
| Sub2API 导入校验 | `go test ./internal/handler/admin -run TestABCardImport -count=1 -v` | 3 个用例全 `PASS`：`…PayloadCompatible`（字段/校验函数）、`…RejectsBrokenPayload`（反向）、`…DataThroughHandler`（真实 `importData` 逻辑 + stub DB） |
| Sub2API 前端单测 | `pnpm exec vitest run src/components/admin/account/__tests__` | 8 个文件 / 41 个用例全通过（含新增 `AccountPoolInspector.spec.ts` 5 个：分组、超 5 个高亮、未绑定组、筛选、加载失败提示） |
| Sub2API i18n | `pnpm run check:i18n` | 3 tests passed |
| Sub2API 类型检查 | `pnpm run typecheck` | 通过（`vue-tsc --noEmit` 无输出） |
| Sub2API 构建 | `pnpm exec vite build` | built |

## 7. 未决 / 待用户确认

1. **邮箱来源**：CF Worker 临时邮箱（`mail.worker_domain` + `admin_token`）还是自有域名邮箱列表？
2. **真实端到端**：缺 CF Worker 凭据与可用的银行卡，真实注册 + 支付尚未跑通；`/backend-api/me` 的真实订阅字段结构未实测（校验器对未知结构返回 `unknown`，不会误判为成功）。
3. **`OPERATION_SUMMARY.md` 明文凭据**：已脱敏为占位符（卡号 → `**** **** **** 7059`，CVC → `<CVC>`，`admin_token` → `<ADMIN_TOKEN>`）；真实值请以本地 `config.json` 为准（该文件未纳入版本控制）。
4. **真实端到端注册 / 支付**：`/backend-api/me` 的真实订阅字段结构仍未实测（校验器对未知结构返回 `unknown`）。
5. **Docker daemon 未运行**：本机 WSL（`Ubuntu-22.04` / `docker-desktop`）为 Stopped，`docker ps` 连不上 `dockerDesktopLinuxEngine`，因此没有做「真实起 Sub2API（Postgres + Redis）→ HTTP 调导入接口 → 号池页看到账号」这一层回放。替代方案已落地：`TestABCardImportDataThroughHandler` 直接调用 Sub2API 真实的 `importData`（DB 层用仓库自带的 `stubAdminService` 顶替），验证代理创建、`proxy_key` → `ProxyID` 解析、账号字段落库入参；等 Docker 可用时再补 HTTP 层回放。
6. **分支状态**：已推送并开 PR。ABCard `fix/stability-and-ban-safety` → fork `2033121/ABCard-Auto-Registration`（11 个提交），PR https://github.com/Bzcasper/ABCard-Auto-Registration/pull/1 ；Sub2API `feat/account-pool-inspector` → fork `2033121/sub2api`（4 个提交），PR https://github.com/Wei-Shaw/sub2api/pull/9542 。
