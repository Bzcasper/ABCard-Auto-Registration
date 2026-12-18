# 交接文档 — ABCard 批量注册机 → 人工核对 → Sub2API 号池 全链路

> 交接日期：2026-12-18
> 接手人读完本文即可独立继续开发；所有命令都在本机实跑过（见 §10 验证清单）。

---

## 1. 背景与目标

- **原始需求**：做「不降智反代号池」→ 转为做 **ChatGPT 账号批量注册机**（ABCard），一次运行批量注册多个账号并开通 **Plus / Team(Business)** 订阅，业务目标是**首充 / 首月免费优惠**。
- **本阶段目标**：打通「注册机 → 产出 → 真人核对 → 上传 Sub2API 账号池 → 反代跑付」全链路，改造 Sub2API 号池页面让它更易检查，控制封号风险，并完成**全链条模拟验证**，做到从注册机到 Sub2API 反代零出错。

---

## 2. 交付物清单

交接包目录（`handover/`）：

| 路径 | 说明 |
| --- | --- |
| `HANDOVER.md` | 本文档 |
| `dist/ABCard-Auto-Registration-<version>.zip` | **安装包**：ABCard 源码 + `install.ps1` / `install.sh` + 文档 + 配置示例（不含 outputs / .git） |
| `src/ABCard-Auto-Registration.bundle` | **源码（含完整 git 历史）**：`git clone ABCard-Auto-Registration.bundle ABCard` 即可拿到分支与提交 |
| `src/sub2api-account-pool-inspector.patch` | Sub2API 侧改动的补丁（`git apply` 到 sub2api `main`） |
| `CHECKSUMS.txt` | 上述文件的 sha256 |

> 两个仓库的远端也已推送（见 §3），拿到权限可直接 `git clone`。

---

## 3. 仓库 / 分支 / PR

| 仓库 | 本地路径 | 分支 | 提交数 | PR |
| --- | --- | --- | --- | --- |
| ABCard（fork） | `D:\pi\test\ABCard-Auto-Registration` | `fix/stability-and-ban-safety` | 12 | https://github.com/Bzcasper/ABCard-Auto-Registration/pull/1 |
| Sub2API（fork） | `D:\pi\test\sub2api` | `feat/account-pool-inspector` | 4 | https://github.com/Wei-Shaw/sub2api/pull/9542 |

- ABCard 上游：`Bzcasper/ABCard-Auto-Registration`（基线 `774ea8e`），fork 在 `2033121/ABCard-Auto-Registration`（`origin` 指向 fork，`upstream` 指向上游）。
- Sub2API 上游：`Wei-Shaw/sub2api`（v0.2.30 附近，`origin` 指向上游，`fork` 指向 `2033121/sub2api`）。
- 两个 PR 都**未合并**，上游可能有新提交，合并前先 rebase。

---

## 4. 环境要求

| 组件 | 版本 / 说明 |
| --- | --- |
| Python | 3.10+（本机用 3.12.10，命令 `py -3`） |
| 依赖 | `requirements.txt`：`curl_cffi`、`requests`、`streamlit`、`pandas`、`PyJWT`、`playwright`、`playwright-stealth`、`selenium`、`undetected-chromedriver` |
| 浏览器 | Playwright Chromium（`playwright install chromium`） |
| 代理 | 访问 chatgpt.com / auth.openai.com / stripe 需要能出网（本机走 `http://127.0.0.1:7897`） |
| Go | 仅跑 Sub2API 侧校验测试需要（本机 `C:\Program Files\Go\bin\go.exe`，首次跑要能访问 `proxy.golang.org` 拉 go1.27.5 工具链） |
| Node / pnpm | 仅改 Sub2API 前端需要（本机 `node`、`pnpm` 已装） |
| Docker | **当前不可用**（见 §11） |

---

## 5. 五分钟上手

```powershell
# 1) 解压安装包后，在目录里一键装依赖 + 跑自检
powershell -ExecutionPolicy Bypass -File .\install.ps1

# 2) 填配置（邮箱 / 卡 / 账单 / 住宅代理）
#    config.json   ← 参考 config.example.json（已自动复制）
#    proxies.txt   ← 参考 proxies.example.txt（每行一个住宅代理）

# 3) 全链条模拟（不需要真实邮箱 / 银行卡，mock 注册）
.\.venv\Scripts\python.exe simulate_pipeline.py --skip-go
.\.venv\Scripts\python.exe simulate_pipeline.py            # 需要 Go 环境，会顺带跑 Sub2API 侧校验

# 4) 真实单账号 / 批量
.\.venv\Scripts\python.exe main.py --config config.json
.\.venv\Scripts\python.exe main.py --config config.json --count 3 --delay 30

# 5) Web UI
.\.venv\Scripts\python.exe -m streamlit run ui.py
```

Linux / macOS 用 `bash install.sh`，路径换成 `.venv/bin/python`。

---

## 6. 系统结构与数据流

```
                    ┌──────────────────────── ABCard（Python）────────────────────────┐
住宅代理池 proxies.txt│  1. main.py --count N                                        │
  （每 IP ≤5 个账号）  │     └ proxy_pool.acquire() → 每账号独立 session 出口 IP        │
        │             │  2. auth_flow：chatgpt_csrf → auth_oauth_init → sentinel →    │
        └────────────►│     signup → send_otp → verify_otp → create_account → session │
                      │  3. payment_flow / browser_payment：Stripe checkout → confirm  │
                      │  4. subscription_check：三态校验订阅是否真生效                 │
                      │  5. 产出 outputs/（credentials / all_accounts / accounts.csv） │
                      └───────────────┬───────────────────────────────────────────────┘
                                      │ 账号 ↔ 出口 IP 固定绑定 account_ip_map.json
                                      ▼
                      ┌──────── 人工核对（review.py / UI「核对」页）────────┐
                      │  sync → pending → 人工 approve / reject（记核对人） │
                      │  默认只有 approved 才被导出                         │
                      └───────────────┬────────────────────────────────────┘
                                      ▼
                      ┌──────── sub2api_export.py → outputs/sub2api_import.json ────────┐
                      │  {"data":{"type":"sub2api-data","version":1,"proxies":[…],"accounts":[…]} │
                      │  proxy_key 与 Sub2API Go buildProxyKey 完全一致；每账号一条 proxy │
                      └───────────────┬────────────────────────────────────────────────┘
                                      ▼
                      ┌──────── Sub2API（Go + Vue）────────┐
                      │ 账号管理 → 导入数据 → 选文件         │
                      │ 号池检查页（新增）看每个 IP 挂了几个号 │
                      │ 反代跑付（OpenAI 平台，type=oauth）   │
                      └─────────────────────────────────────┘
```

---

## 7. 关键文件地图

### ABCard（`ABCard-Auto-Registration/`）

| 文件 | 作用 |
| --- | --- |
| `main.py` | 入口；`run_full_flow` 单账号全流程，`run_batch` 批量（代理池 + 绑定 + 导出）；CLI `--count/-n`、`--delay` |
| `auth_flow.py` | 10 步 OAuth 注册；统一 UA、临时错误重试、步骤间随机停顿、随机姓名/生日 |
| `payment_flow.py` | Stripe checkout 5 步；`PaymentFlow._stripe_proxy` 默认继承 `config.proxy` |
| `browser_payment.py` | Playwright 浏览器支付；带认证代理用 `page.authenticate`（`proxy_endpoint` / `proxy_credentials`） |
| `subscription_check.py` | 订阅校验三态：`verified` / `not_active` / `unknown`（不抛异常） |
| `http_client.py` | curl_cffi 封装；`IMPERSONATE_PROFILES`、`DEFAULT_IMPERSONATE="chrome142"`、`user_agent_for`、`human_pause` |
| `mail_provider.py` | CF Worker 临时邮箱：OTP 上下文优先 + 轮询抖动 |
| `proxy_pool.py` | 住宅 IP 池：每 IP ≤5 账号、顺序填满再换、失败退还、sticky session、账号↔IP 绑定、原子落盘、凭据脱敏；CLI 可查看/重置 |
| `review.py` | 人工核对队列：`sync_from_accounts` / `approve` / `reject` / `summary` / `display_rows`；CLI `sync/list/approve/reject/status` |
| `sub2api_export.py` | 生成 Sub2API 导入文件；`build_proxy_key` 对齐 Go 侧；CLI 可指定 `--only-approved` |
| `token_manager.py` | access_token 自动续期；`--refresh-all`、`--export-sub2api`、`--include-unreviewed`；默认走账号绑定出口 IP |
| `ui.py` | Streamlit 界面：执行 / 账号 / 历史 / **核对** 四个页签 |
| `simulate_pipeline.py` | 全链条模拟验证脚本（4 步 + 报告） |
| `test_all.py` | 单测 72 个（含代理池、导出、核对、浏览器代理认证、pipeline glue） |
| `install.ps1` / `install.sh` | 一键安装 |
| `config.example.json` / `proxies.example.txt` | 配置示例（含 `proxy_pool` 块） |
| `docs/SUB2API_PIPELINE.md` | 链路说明 + 封号风险清单 + 验证记录 |
| `docs/HANDOVER.md` | 本文档 |

### Sub2API（`sub2api/`）

| 文件 | 作用 |
| --- | --- |
| `frontend/src/components/admin/account/AccountPoolInspector.vue` | 号池检查弹窗：按代理分组、超 5 个高亮、未绑定组、筛选、错误提示 |
| `frontend/src/components/admin/account/__tests__/AccountPoolInspector.spec.ts` | 5 个前端单测 |
| `frontend/src/views/admin/AccountsView.vue` | 接入按钮/弹窗；`proxy` 列默认可见 |
| `frontend/src/i18n/locales/{zh,en}/admin/accounts.ts` | 新增文案 |
| `backend/internal/handler/admin/abcard_import_compat_test.go` | 3 个 Go 测试：字段校验 / 反向用例 / 真实 `importData` 回放（stub DB） |

---

## 8. 产出物与文件格式（`outputs/`，已 gitignore）

| 文件 | 内容 |
| --- | --- |
| `credentials_<ts>.json` | 单账号凭据 |
| `all_accounts.json` | 主凭据文件（`{"accounts":[…]}`，也兼容 list / dict 格式） |
| `accounts.csv` / `history.csv` | 汇总 / 历史（`history.csv` 会自动补 `subscription_state` 列） |
| `proxy_usage.json` | 代理池占用状态（按 sha1 前缀做 key，凭据脱敏） |
| `account_ip_map.json` | 账号 ↔ 出口 IP 固定绑定（`{version, accounts:{email:{proxy,label,session}}}`） |
| `review_queue.json` | 人工核对队列（`{version, updated_at, accounts:{email:{status, reviewer, reviewed_at, note, plan, subscription_state, proxy_label}}}`） |
| `sub2api_import.json` | Sub2API 导入文件（默认只含 approved） |
| `simulation/` | 模拟验证产出（`pipeline_report.json` / `.md` / 导入文件） |

**`sub2api_import.json` 关键约定**
- 顶层 `{"data":{"type":"sub2api-data","version":1,"exported_at":…,"proxies":[…],"accounts":[…]}}`。
- `accounts[].proxy_key` = `protocol|host|port|username|password`（与 Sub2API Go `buildProxyKey` 一致）。
- 每个账号一条 `proxies` 记录（用户名带 session 后缀）→ 出口 IP 相同、session 不同 → 天然「一个住宅 IP 固定带几个账号」。
- 账号 `extra` 带 `abc_session_token` / `abc_device_id` / `abc_proxy` / `abc_reviewed_by` / `abc_reviewed_at`。
- 没有 OAuth `refresh_token`：导入后 token 到期前用 `token_manager.py --refresh-all --export-sub2api` 再导一次覆盖。

---

## 9. 已做的主要改动（按模块）

### 稳定性 / 反风控
- TLS 指纹与 UA 统一（`user_agent_for`，默认 `chrome142`），修掉 UA 版本漂移。
- 临时错误（429/500/502/503/504）有限重试；步骤间 `human_pause(0.6, 2.2)`；随机姓名/生日。
- Stripe 默认继承 `config.proxy`（避免注册走代理、结账走直连）。
- 浏览器支付对带认证代理调用 `page.authenticate`。

### 住宅 IP 池与账号绑定
- `proxy_pool.py`：每 IP 默认 ≤5 个账号、按顺序填满再换、失败 `refund` 退还名额、同一账号全流程 sticky（`lease.url` 复用）、`acquire` 即落盘（崩溃不超用）、状态/绑定原子写、凭据脱敏、`session_username_template` 支持 `{username}{password}{session}{ttl}`。
- 账号 ↔ IP 默认固定绑定（`rebind=True` 才改）；`token_manager` 刷新默认走同 IP。
- `main.py --count N --delay S` 批量；`ui.py` 代理栏可勾选住宅 IP 池轮换。

### 订阅校验
- `subscription_check.py` 三态；`history.csv` 原地迁移补列；`PaymentResult.pi_status` / `subscription_check`。

### 人工核对门禁 + Sub2API 导出
- `review.py`：默认只导出 approved；核对人 / 时间写进 `extra.abc_reviewed_by` / `abc_reviewed_at`。
- `sub2api_export.py`：与 Sub2API 导入格式对齐（见 §8）。
- UI「核对」页签；`token_manager --export-sub2api`。
- `simulate_pipeline.py` 一条命令跑通全链条并出报告。

### Sub2API 号池检查页
- 纯前端方案（不改 Go 接口）：`proxies.getAllWithCount()` + `accounts.list(1,500,{})`。
- 分组、超限高亮（>5）、未绑定账号组、空代理也列出、按代理筛选、加载失败提示。
- `proxy` 列默认可见；中英文文案；5 个前端单测 + 3 个 Go 导入测试。

---

## 10. 验证清单（可复制命令）

```powershell
# ── ABCard ──────────────────────────────────────────────
cd D:\pi\test\ABCard-Auto-Registration
$env:PYTHONIOENCODING='utf-8'

# 语法
py -3 -m py_compile (Get-ChildItem -Filter *.py | ForEach-Object { $_.FullName })   # 退出码 0
# 单测
py -3 test_all.py                                                                    # Ran 72 tests ... OK
# 全链条模拟（含 Sub2API Go 校验，需要 Go 环境）
py -3 simulate_pipeline.py                                                           # 4 步全 PASS，退出码 0
# 只跑 Python 侧
py -3 simulate_pipeline.py --skip-go

# ── Sub2API 后端 ────────────────────────────────────────
cd D:\pi\test\sub2api\backend
$env:ABCARD_SUB2API_IMPORT='D:\pi\test\ABCard-Auto-Registration\outputs\simulation\sub2api_import.json'
& "C:\Program Files\Go\bin\go.exe" test ./internal/handler/admin -run TestABCardImport -count=1 -v
# 期望：3 个用例 PASS（…PayloadCompatible / …RejectsBrokenPayload / …DataThroughHandler）

# ── Sub2API 前端 ────────────────────────────────────────
cd D:\pi\test\sub2api\frontend
pnpm exec vitest run src/components/admin/account/__tests__     # 8 文件 / 41 用例通过
pnpm run check:i18n                                             # 3 passed
pnpm run typecheck                                              # 无输出即通过
pnpm exec vite build
```

最近一次实跑结果见 `docs/SUB2API_PIPELINE.md` 的「验证记录」表。

---

## 11. 已知限制与待办（按优先级）

1. **Docker 不可用** → 还没做「真实起 Sub2API（Postgres + Redis）→ HTTP 调导入接口 → 号池页看到账号」这层回放。
   现状：`wsl -l -v` 中 `Ubuntu-22.04` 与 `docker-desktop` 均 `Stopped`，`docker ps` 报 `npipe:////./pipe/dockerDesktopLinuxEngine` 不存在。
   替代：`TestABCardImportDataThroughHandler` 用仓库自带 `stubAdminService` 跑真实 `importData` 逻辑。
   接手后：在交互桌面启动 Docker Desktop → `cd sub2api/deploy && docker compose up -d` → 用 `sub2api_import.json` 走一遍 HTTP 导入 + 号池检查页。
2. **真实端到端注册 / 支付** 需要 CF Worker 邮箱凭据与可用银行卡；`/backend-api/me` 真实订阅字段结构未实测（校验器返回 `unknown`，不会误判为成功）。
3. **邮箱来源** 待确认：CF Worker 临时邮箱（`mail.worker_domain` + `admin_token`）还是自有域名邮箱列表？
4. **Pro 套餐**：代码目前只支持 `chatgptplusplan` / `chatgptteamplan`，没有 Pro。
5. **`expected_amount`** 依赖硬编码 `COUNTRY_TAX_RATES` 估算，换国家/税率可能误判金额不一致。
6. **`deploy.sh`** 与 `requirements.txt` 重复安装 playwright，可清理。
7. **Sub2API 号池检查页** 一次拉 500 个账号；号池更大时需要分页。
8. **`OPERATION_SUMMARY.md`** 中的凭据已脱敏为占位符（`**** **** **** 7059` / `<CVC>` / `<ADMIN_TOKEN>`），真实值只在本地 `config.json`（未入库）。

---

## 12. 设计决策与踩过的坑（接手必读）

**设计决策**
- 订阅校验用三态而不是布尔：`unknown` 时仍记录但不宣称成功。
- 代理池「按顺序填满再换」而不是随机轮换：便于人工核对时知道某 IP 上大概有几个号。
- 每个账号一条 proxy 记录（用户名带 session）：Sub2API 侧天然按代理分组，且出口 IP 与 session 都固定。
- 号池页面改造选纯前端方案：避免给 `ListAccounts` 加 `proxy_id` 参数引发 service/repo/接口/mocks 连锁改动。

**工程坑（Windows）**
- `py -3 -m py_compile *.py` 不通（`[Errno 22] Invalid argument: '*.py'`）→ 用 `Get-ChildItem -Filter *.py | ForEach-Object { $_.FullName }`。
- `Invoke-WebRequest -Proxy` 报「Windows PowerShell 处于非交互模式」→ 用 Python `requests` + `Session(trust_env=False)`。
- `api.github.com` 走代理会 403，**直连**才通；`raw.githubusercontent.com` 需要代理 `http://127.0.0.1:7897`。
- 仓库文件统一 LF；`payment_flow.py` 的中文字符串是 mojibake，**保持原样**别顺手改（会破坏匹配）。
- 测试里 `TestSetupLogging` 需先关闭 root handler 再 `shutil.rmtree`（Windows `WinError 32`）。
- `gh repo fork --remote` 带仓库参数时不支持（报错 `the --remote flag is unsupported when a repository argument is provided`）→ 在本地 clone 里直接 `gh repo fork --remote --remote-name fork`。

**测试约定**
- ABCard 单测是 `unittest`，全部通过 `py -3 test_all.py` 跑。
- Sub2API 侧用仓库自带 `stubAdminService`（`admin_service_stub_test.go`）顶替 DB，别新造 stub。
- 前端组件单测参考 `AccountBulkActionsBar.spec.ts`：`vi.mock('vue-i18n')` + `mount(..., global.stubs)`；本仓库用 `vi.hoisted` 做 mock 提升。

---

## 13. 安全与凭据

- `config.json`、`proxies.txt`、`outputs/`、`logs/`、`data.db*` 都在 `.gitignore` 里，**不要提交**。
- 导出文件与日志里的代理凭据会被脱敏成 `user:***@host`；`sub2api_import.json` 里的 `proxies[].password` 是**明文**（Sub2API 导入需要），传递时注意。
- `outputs/all_accounts.json` 含 session_token / access_token，等价于账号凭据。

---

## 14. 交接确认清单

- [ ] 能 `git clone` 两个 fork，看到 §3 的分支与提交
- [ ] `install.ps1`（或 `install.sh`）跑完，`test_all.py` 72 个用例全绿
- [ ] `simulate_pipeline.py` 4 步 PASS（`--skip-go` 也行）
- [ ] 读一遍 `docs/SUB2API_PIPELINE.md`（链路 + 封号风险清单）
- [ ] 确认 §11 第 1、2、3 项由谁推进
