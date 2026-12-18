# ABCard — ChatGPT Business / Plus 自动开通

全自动注册 ChatGPT 账号 + 开通 Business 或 Plus 套餐（首月免费），支持 Web UI 操作。

## 展示

> 默认关闭积分系统


<p align="center">
  <img src="image.png" width="50%">
</p>



## 功能

- **自动注册** — 临时邮箱创建、OTP 验证、账号注册一条龙
- **首月免费** — Business (`team-1-month-free`) 或 Plus (`plus-1-month-free`)
- **自动支付** — Xvfb + Chrome 自动填写 Stripe 表单、绕过 hCaptcha
- **Web UI** — 粘贴卡片信息即可操作，支持选择已有账号或手动输入 Token
- **计划选择** — 支持 Business (团队版 5席位 $0) 和 Plus (个人版 $0)
- **兑换码管控** — Web UI 需兑换码才能使用，支持次数/有效期限制
- **更多功能不一一列举**

## 工作原理

```
Phase 1: 账号注册 (API)
  MailProvider → 创建临时邮箱
  AuthFlow.run_register() → 10步注册流程
  输出: email, session_token, access_token, device_id

Phase 2: 创建 Checkout Session (API)
  POST /backend-api/payments/checkout
  Business: plan_name=chatgptteamplan, promo_campaign_id=team-1-month-free
  Plus:     plan_name=chatgptplusplan,  promo_campaign_id=plus-1-month-free
  返回: checkout_session_id, publishable_key, client_secret

Phase 3: 浏览器支付 (Playwright CDP + Xvfb + SwiftShader)
  启动 Chrome (有头模式 on Xvfb, navigator.webdriver=false)
  → Cloudflare 通关
  → 填写 Stripe Payment Element (卡号/过期/CVC)
  → 填写 Stripe Address Element (账单地址)
  → 提交 → hCaptcha 自动点击 → 等待激活确认
```

### hCaptcha 绕过原理

Stripe hCaptcha 分两层：
1. **Invisible** (自动) — 若检测到机器人则展示第二层
2. **Visible checkbox** — SwiftShader 软件渲染 WebGL 使其通过，无图片挑战

最好使用 **Xvfb + `--use-gl=angle --use-angle=swiftshader-webgl`**，`--headless=new` 会被识别拦截。

> **注意**: checkbox 自动点击仅在住宅 IP 代理下有效；数据中心 IP（Azure/Vultr 等）会触发图片验证，可能无法自动通过。

## 促销码说明

| 促销 ID | 计划 | 效果 |
|---------|------|------|
| `team-1-month-free` | Business | 首月 $0（5席位）|
| `plus-1-month-free` | Plus | 首月 $0（个人）|

## 配置

复制配置模板并填写你的凭证:

```bash
cp config.example.json config.json
```

编辑 `config.json` 填写:
- `mail.worker_domain` / `mail.admin_token` / `mail.email_domain` — 临时邮箱服务
- `card` — 信用卡信息
- `billing` — 账单地址
- `captcha.client_key` — YesCaptcha API Key (可选, API 模式才需要)
- `proxy` — 代理地址（最好为住宅 IP）
- `code_system_enabled` — 兑换码门禁开关（默认 `false`，无拦截；设为 `true` 启用）
- `proxy_pool` — 住宅 IP 池（可选，批量注册时强烈建议开启）：

```json
{
  "proxy_pool": {
    "enabled": true,
    "proxies": [],
    "file": "proxies.txt",
    "max_accounts_per_ip": 5,
    "session_username_template": "{username}-session-{session}",
    "session_ttl_minutes": 30,
    "sticky_session": true,
    "cooldown_seconds": 0,
    "reset_on_exhausted": false
  }
}
```

  - 代理写在 `proxies.txt`（每行一个，`http://user:pass@host:port`，行尾可加 `| 3` 单独限制该 IP 的账号数）或直接写在 `proxies` 数组里。
  - 每个 IP 最多承载 `max_accounts_per_ip` 个账号（默认 5），用满自动换下一个 IP；同一个账号的注册 → 结账 → 支付全程固定同一个 IP。
  - 住宅代理的“会话串”用 `session_username_template`（如 `{username}-session-{session}`）实现，每个账号一个独立 session（= 固定出口 IP）。
  - 用量记录在 `outputs/proxy_usage.json`，重启后继续累计；`python3 proxy_pool.py` 查看，`python3 proxy_pool.py --reset` 清零。
  - 批量注册：`python3 main.py -c config.json --count 10 --delay 20`（每个 IP 用满即换，池子用满则停止）。

## 产出物（每个账号）

一次「注册 + 支付」成功后，`outputs/` 下会产出：

| 文件 | 内容 |
|------|------|
| `credentials_<ts>.json` | 该账号凭证：`email` / `session_token` / `access_token` / `device_id` |
| `all_accounts.json` | 主账号表（按 email upsert，供 `token_manager.py` 使用），支付后附带 `subscription` / `plan` |
| `accounts.csv` | 账号摘要（token 截断显示） |
| `history.csv` | 每次运行一行：状态、checkout session、支付状态、`subscription_state`、错误、明细文件 |
| `success_<ts>.json` / `failed_<ts>.json` | 完整流程明细（auth + payment + subscription） |
| `proxy_usage.json` | 住宅 IP 用量（每个 IP 已用几个账号名额） |
| `account_ip_map.json` | **账号 ↔ 住宅 IP 固定绑定**（email → 代理 URL / session） |
| `sub2api_import.json` | 可直接导入 Sub2API 的账号池数据（见下） |

## 对接 Sub2API（账号池）

[Sub2API](https://github.com/Wei-Shaw/sub2api) 用「账号 + 代理」做池子，字段来自其
`backend/internal/handler/admin/account_data.go`。本仓库提供导出脚本：

```bash
python3 sub2api_export.py            # 读 outputs/all_accounts.json + account_ip_map.json
# → outputs/sub2api_import.json（Sub2API 后台「账号管理 → 导入数据」直接上传）
```

- 每个账号固定绑定注册时那张住宅 IP（`account_ip_map.json`），导出时写入为独立的
  `proxies[]` 记录（`proxy_key = protocol|host|port|username|password`）并由
  `accounts[].proxy_key` 引用 → Sub2API 里天然就是「每个住宅 IP 固定带这几个账号」。
- 账号写入 `platform=openai` / `type=oauth`，`credentials` 含 `access_token`、`email`、
  `plan_type`、`expires_at`、`chatgpt_account_id`；`extra` 里附带 `abc_session_token` /
  `abc_device_id`。
- ABCard 没有 OAuth `refresh_token`（Sub2API 允许 accessToken-only 导入），续期方式：
  `python3 token_manager.py --refresh-all`（默认走该账号绑定的住宅 IP）刷新 `access_token` 后，
  重新跑 `sub2api_export.py` 并再次导入即可覆盖更新。
- 若使用 `sub2api-state-kit` 之类的 STATE 票据插件：账号的业务出口就是导出里的 `proxy_key`，
  与注册时同一出口 IP，复验最容易过；动态池只用于采票，不需要和业务出口一致。

### 人工核对（上传前门禁）

注册/支付产出的账号默认先进入待核对队列，**只有人工 approve 的账号才会被导出**：

```bash
python3 review.py sync                              # 新账号入队（pending）
python3 review.py list                              # 查看待核对账号
python3 review.py approve a@b.com --reviewer 张三 --note "订阅 verified"
python3 review.py reject  c@d.com --reviewer 张三 --note "邮箱可疑"
python3 review.py status                            # 队列统计
python3 sub2api_export.py                           # 默认只导出 approved
python3 sub2api_export.py --include-unreviewed      # 需要时导出全部
```

核对人 / 核对时间会写进导出账号的 `extra.abc_reviewed_by` / `extra.abc_reviewed_at`。

token 续期后可以直接重新导出（默认仍只导出已核对通过的账号）：

```bash
python3 token_manager.py --refresh-all --export-sub2api
python3 token_manager.py --refresh-all --export-sub2api --include-unreviewed
```
Web UI 里也有同名面板：`streamlit run ui.py` → **核对** 页签，可「同步账号到核对队列」「逐条 通过/拒绝（必须填核对人）」「导出 Sub2API 导入文件（仅已通过）」。

### 全链条模拟验证

```bash
python3 simulate_pipeline.py          # 注册(mock) → 凭证+IP绑定 → 人工核对 → 导出 → Sub2API Go 校验 → 报告
python3 simulate_pipeline.py --skip-go
```

产物在 `outputs/simulation/`（含 `pipeline_report.md`）。完整研究记录、Sub2API 字段说明、
号池页面改造与封号风险清单见 [docs/SUB2API_PIPELINE.md](docs/SUB2API_PIPELINE.md)。

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
sudo apt-get install -y xvfb  # 虚拟显示
```

### 2. 安装浏览器

```bash
playwright install chromium
```

### 3. 启动 Web UI

```bash
# 启动 Xvfb 虚拟显示
Xvfb :99 -screen 0 1920x1080x24 -ac &
export DISPLAY=:99

# 启动 UI
streamlit run ui.py --server.address 0.0.0.0 --server.port 8503
```

浏览器访问 `http://localhost:8503`。

### 4. 开发者模式

显示日志、Stripe 响应、高级配置：

```bash
streamlit run ui.py --server.port 8503 -- --dev
```

## Web UI 使用

1. **输入兑换码**：输入管理员提供的兑换码验证（顶部显示剩余次数）
2. **选择计划**: Business (团队版) 或 Plus (个人版)
3. **选择账号来源**：新注册 / 选择已有账号 / 手动输入 Token
4. **粘贴卡片信息**：支持键值对和纯文本格式自动识别
5. **填写账单地址**：国家/姓名/地址/城市/州/邮编
6. **点击执行**：进度条显示当前步骤，完成后显示结果

## 兑换码管理

使用前需要先生成兑换码:

```bash
# 生成 10 个一次性兑换码
python3 admin_cli.py generate 10

# 生成 5 个可用 3 次的兑换码
python3 admin_cli.py generate 5 --uses 3

# 生成带过期时间的兑换码 (30天)
python3 admin_cli.py generate 1 --uses 99 --expires 30 --note "VIP"

# 查看所有兑换码及使用情况
python3 admin_cli.py list

# 查看单个兑换码详情
python3 admin_cli.py info XXXX-XXXX-XXXX

# 查看执行历史
python3 admin_cli.py history XXXX-XXXX-XXXX
```

### 额度扣减规则

| 模式 | 执行结果 | 净消耗 |
|------|---------|--------|
| 新注册 | ✅ 成功 | **2** (注册+Token查看) |
| 新注册 | ❌ 失败/终止 | **1** (尝试成本) |
| 已有账号 | ✅/❌ | **1** |

## 代码调用

```python
import os, subprocess
from browser_payment import BrowserPayment
from auth_flow import AuthFlow
from mail_provider import MailProvider
from config import Config

# 启动 Xvfb
subprocess.Popen(["Xvfb", ":99", "-screen", "0", "1920x1080x24", "-ac"])
os.environ["DISPLAY"] = ":99"

# 注册账号
cfg = Config()
cfg.proxy = "http://proxy:port"
af = AuthFlow(config=cfg)
mp = MailProvider(cfg.mail.worker_domain, cfg.mail.admin_token, cfg.mail.email_domain)
auth = af.run_register(mp)

# 运行支付
bp = BrowserPayment(proxy=cfg.proxy, headless=False, slow_mo=80)
result = bp.run_full_flow(
    session_token=auth.session_token,
    access_token=auth.access_token,
    device_id=auth.device_id,
    card_number="4242424242424242",
    card_exp_month="03",
    card_exp_year="32",
    card_cvc="123",
    billing_name="John Doe",
    billing_country="US",
    billing_zip="63640",
    billing_line1="123 Main St",
    billing_city="Springfield",
    billing_state="MO",
    billing_currency="USD",
    workspace_name="MyWorkspace",  # Business 模式下用
    chatgpt_proxy=cfg.proxy,
    plan_type="plus",  # "team" 或 "plus"
)
print(f"Success: {result['success']}")
```

## 项目结构

```
auto_bindcard/
├── browser_payment.py     # 核心: 浏览器支付 (Checkout + Stripe 填表 + hCaptcha)
├── auth_flow.py           # API 注册 (10 步)
├── mail_provider.py       # 临时邮箱 + OTP
├── config.py              # 配置管理
├── ui.py                  # Web UI (Streamlit)
├── database.py            # SQLite 数据库层
├── code_manager.py        # 兑换码管理 (生成/验证/计次)
├── admin_cli.py           # 兑换码管理 CLI
├── payment_flow.py        # API 模式支付 (备用)
├── http_client.py         # HTTP 客户端 (curl_cffi)
├── stripe_fingerprint.py  # Stripe 设备指纹
├── browser_challenge.py   # hCaptcha 绕过策略
├── captcha_solver.py      # YesCaptcha 打码服务
├── logger.py              # 日志 & 结果持久化
├── main.py                # CLI 入口
├── test_all.py            # 单元测试
├── config.example.json    # 配置模板
├── requirements.txt
└── README.md
```

## 环境要求

| 组件 | 版本/说明 |
|------|----------|
| Python | 3.10+ |
| Chrome | Playwright 内置 (chromium) |
| Xvfb | 虚拟显示 (`--headless=new` 不可用) |
| 代理 | 最好为住宅 IP |

## 已知限制

1. **可能不支持 `--headless=new`** — HeadlessChrome UA 被检测，Stripe 不加载。最好用 Xvfb。
2. **数据中心 IP 可能无效** — Azure/Vultr 等 IP 会触发 hCaptcha 图片验证，可能无法自动通过，最好使用住宅 IP 代理。
3. **3DS 验证** — 如果卡触发 3D Secure，可能无法自动完成。
4. **卡片被拒** — 如果 Stripe 返回 "支付被拒"，是卡本身的问题，不是代码问题。

## 部署

```bash
# 使用自动部署脚本 (Ubuntu/Debian)
sudo bash deploy.sh
```

脚本会自动创建系统服务、配置 Swap（1G 小机必需）、安装所有依赖。

## License

MIT

📩 Disclaimer | 免责声明
本工具仅供学习和研究使用，使用本工具所产生的任何后果由使用者自行承担。
This tool is only for learning and research purposes, and any consequences arising from the use of this tool are borne by the user.
