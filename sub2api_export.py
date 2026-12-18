"""
导出为 Sub2API 可直接导入的账号池数据
=====================================
目标：ABCard 注册/付款产出的账号 + 每个账号固定的住宅 IP，一次性喂给
[Sub2API](https://github.com/Wei-Shaw/sub2api) 的「账号管理 → 导入数据」。

字段依据 Sub2API 源码：
- `backend/internal/handler/admin/account_data.go`
  DataPayload{type,version,exported_at,proxies[],accounts[]}
  DataProxy{proxy_key,name,protocol,host,port,username,password,status}
  DataAccount{name,platform,type,credentials,extra,proxy_key,concurrency,priority,...}
  proxy_key = "<protocol>|<host>|<port>|<username>|<password>"
- `backend/internal/handler/admin/account_codex_import.go`（Codex 会话导入，字段同源）
  credentials 里用 access_token / refresh_token / id_token / chatgpt_account_id /
  email / plan_type / expires_at；platform="openai"，type="oauth"。

说明：
- ABCard 产出的是网页会话（session_token）+ 网页换出来的 access_token，没有 OAuth
  refresh_token。Sub2API 允许 accessToken-only 导入（不会自动续期），所以：
  - access_token 写进 credentials；
  - session_token / device_id 放进 extra，供 ABCard 的 token_manager 续期；
  - 续期后重新跑一次本脚本 + 导入（update_existing）即可刷新 Sub2API 里的 token。
- 每个账号绑定的住宅代理（含 session 串的用户名）会作为独立的 proxy 记录写入，
  并在 account.proxy_key 上引用 → Sub2API 里「每个住宅 IP 固定带哪几个账号」直接成立。
"""
import argparse
import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

DEFAULT_ACCOUNTS_FILE = "outputs/all_accounts.json"
DEFAULT_BINDING_FILE = "outputs/account_ip_map.json"
DEFAULT_OUT_FILE = "outputs/sub2api_import.json"
DEFAULT_REVIEW_FILE = "outputs/review_queue.json"

PLATFORM_OPENAI = "openai"
ACCOUNT_TYPE_OAUTH = "oauth"


# ── 工具函数 ──────────────────────────────────────────────────────────

def parse_proxy_url(url: str) -> Optional[dict]:
    """把 http://user:pass@host:port 解析成 Sub2API 的 proxy 字段。"""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        protocol = (parts.scheme or "http").lower()
        if protocol == "socks5h":
            protocol = "socks5"
        host = parts.hostname or ""
        port = parts.port or 0
        username = unquote(parts.username or "")
        password = unquote(parts.password or "")
        if not host or not port:
            return None
        return {
            "protocol": protocol,
            "host": host,
            "port": int(port),
            "username": username,
            "password": password,
        }
    except Exception:
        return None


def build_proxy_key(p: dict) -> str:
    """与 Sub2API buildProxyKey 完全一致：protocol|host|port|username|password"""
    return "|".join([
        str(p.get("protocol", "")).strip(),
        str(p.get("host", "")).strip(),
        str(int(p.get("port", 0))),
        str(p.get("username", "")).strip(),
        str(p.get("password", "")).strip(),
    ])


def _jwt_claims(token: str) -> dict:
    if not token:
        return {}
    try:
        import jwt  # PyJWT
        return jwt.decode(token, options={"verify_signature": False}) or {}
    except Exception:
        return {}


def plan_from_access_token(access_token: str) -> str:
    """从 access_token 的 JWT 里读套餐类型（plus / team / free / pro ...）。"""
    claims = _jwt_claims(access_token)
    auth = claims.get("https://api.openai.com/auth") or {}
    plan = auth.get("chatgpt_plan_type") or claims.get("plan_type") or ""
    return str(plan or "")


def expires_at_from_access_token(access_token: str) -> Optional[str]:
    """access_token 的 exp → ISO8601 (UTC)，Sub2API 的 credentials.expires_at 用这个格式。"""
    claims = _jwt_claims(access_token)
    exp = claims.get("exp")
    if not exp:
        return None
    try:
        return datetime.fromtimestamp(int(exp), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


def account_id_from_access_token(access_token: str) -> str:
    claims = _jwt_claims(access_token)
    auth = claims.get("https://api.openai.com/auth") or {}
    return str(auth.get("chatgpt_account_id") or "")


# ── 核心：构建导入 payload ────────────────────────────────────────────

def build_sub2api_payload(accounts: List[dict], bindings: Dict[str, dict],
                          concurrency: int = 0, priority: int = 0,
                          reviews: Optional[Dict[str, dict]] = None) -> dict:
    """
    accounts: all_accounts.json 里的账号 dict 列表
    bindings: {"<email小写>": {"proxy": "...", "label": "...", "session": "...", "proxy_key": "..."}}
    reviews: {"<email小写>": {"reviewer": "...", "reviewed_at": "..."}}（人工核对信息，写进 extra）
    """
    proxies: List[dict] = []
    seen_proxy_keys = set()
    out_accounts: List[dict] = []

    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        email = str(acc.get("email", "")).strip()
        access_token = str(acc.get("access_token", "")).strip()
        if not email or not access_token:
            continue
        binding = bindings.get(email.lower()) or {}
        proxy_url = binding.get("proxy") or acc.get("proxy") or ""

        proxy_key = None
        parsed = parse_proxy_url(proxy_url)
        if parsed:
            proxy_key = build_proxy_key(parsed)
            if proxy_key not in seen_proxy_keys:
                seen_proxy_keys.add(proxy_key)
                session = binding.get("session") or ""
                proxies.append({
                    "proxy_key": proxy_key,
                    "name": f"abc-{email.split('@')[0]}-{session}" if session else f"abc-{email.split('@')[0]}",
                    "protocol": parsed["protocol"],
                    "host": parsed["host"],
                    "port": parsed["port"],
                    "username": parsed["username"],
                    "password": parsed["password"],
                    "status": "active",
                })

        subscription = acc.get("subscription") or {}
        plan = (subscription.get("plan") if isinstance(subscription, dict) else "") \
            or plan_from_access_token(access_token) or acc.get("plan", "") or ""

        credentials = {
            "access_token": access_token,
            "email": email,
        }
        token_exp = expires_at_from_access_token(access_token)
        if token_exp:
            credentials["expires_at"] = token_exp
        account_id = account_id_from_access_token(access_token)
        if account_id:
            credentials["chatgpt_account_id"] = account_id
        if plan:
            credentials["plan_type"] = plan

        extra = {
            "abc_email": email,
            "abc_session_token": acc.get("session_token", ""),
            "abc_device_id": acc.get("device_id", ""),
            "abc_proxy": binding.get("label", ""),
            "abc_proxy_session": binding.get("session", ""),
        }
        review = (reviews or {}).get(email.lower()) or {}
        if review:
            extra["abc_reviewed_by"] = review.get("reviewer", "")
            extra["abc_reviewed_at"] = review.get("reviewed_at", "")
        if subscription:
            extra["abc_subscription"] = subscription

        item = {
            "name": email,
            "platform": PLATFORM_OPENAI,
            "type": ACCOUNT_TYPE_OAUTH,
            "credentials": credentials,
            "extra": {k: v for k, v in extra.items() if v not in ("", None, {})},
            "concurrency": int(concurrency or 0),
            "priority": int(priority or 0),
        }
        if proxy_key:
            item["proxy_key"] = proxy_key
        out_accounts.append(item)

    return {
        "data": {
            "type": "sub2api-data",
            "version": 1,
            "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "proxies": proxies,
            "accounts": out_accounts,
        }
    }


def _load_json(path: str, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"读取 {path} 失败: {e}")
        return default


def _accounts_list(raw) -> List[dict]:
    if isinstance(raw, list):
        return [a for a in raw if isinstance(a, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
        return [a for a in raw["accounts"] if isinstance(a, dict)]
    if isinstance(raw, dict) and raw.get("email"):
        return [raw]
    return []


def export_sub2api(
    accounts_file: str = DEFAULT_ACCOUNTS_FILE,
    binding_file: str = DEFAULT_BINDING_FILE,
    out_file: str = DEFAULT_OUT_FILE,
    concurrency: int = 0,
    priority: int = 0,
    review_file: str = DEFAULT_REVIEW_FILE,
    only_approved: bool = True,
) -> str:
    """
    读账号 + 绑定表（+ 人工核对队列）→ 写 Sub2API 导入文件，返回输出路径。

    only_approved=True（默认）时只导出审核队列里 status=approved 的账号，
    核对人 / 核对时间写进账号 extra（abc_reviewed_by / abc_reviewed_at）。
    """
    accounts = _accounts_list(_load_json(accounts_file, {"accounts": []}))
    bindings = (_load_json(binding_file, {"accounts": {}}) or {}).get("accounts", {}) or {}
    reviews: Dict[str, dict] = {}
    if only_approved:
        from review import load_queue, filter_accounts, review_map, summary as review_summary
        queue = load_queue(review_file)
        kept = filter_accounts(accounts, queue)
        stats = review_summary(queue)
        logger.info(
            f"人工核对门禁: 导出 {len(kept)}/{len(accounts)} 个账号"
            f"（队列 pending={stats['pending']} approved={stats['approved']} "
            f"rejected={stats['rejected']}）"
        )
        accounts = kept
        reviews = review_map(queue)
    payload = build_sub2api_payload(accounts, bindings, concurrency=concurrency,
                                    priority=priority, reviews=reviews)

    d = os.path.dirname(os.path.abspath(out_file))
    os.makedirs(d, exist_ok=True)
    tmp = out_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, out_file)
    data = payload["data"]
    logger.info(
        f"Sub2API 导入文件已生成: {out_file} "
        f"(accounts={len(data['accounts'])}, proxies={len(data['proxies'])})"
    )
    return out_file


def _cli():
    parser = argparse.ArgumentParser(description="导出 Sub2API 可导入的账号池数据")
    parser.add_argument("--accounts", default=DEFAULT_ACCOUNTS_FILE, help="all_accounts.json 路径")
    parser.add_argument("--bindings", default=DEFAULT_BINDING_FILE, help="account_ip_map.json 路径")
    parser.add_argument("--out", default=DEFAULT_OUT_FILE, help="输出文件路径")
    parser.add_argument("--review", default=DEFAULT_REVIEW_FILE, help="review_queue.json 路径")
    parser.add_argument("--include-unreviewed", action="store_true",
                        help="忽略人工核对队列，导出全部账号（默认只导出 approved）")
    parser.add_argument("--concurrency", type=int, default=0)
    parser.add_argument("--priority", type=int, default=0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    path = export_sub2api(args.accounts, args.bindings, args.out,
                           concurrency=args.concurrency, priority=args.priority,
                           review_file=args.review,
                           only_approved=not args.include_unreviewed)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)["data"]
    print(f"账号 {len(data['accounts'])} 个，代理 {len(data['proxies'])} 条 → {path}")
    for a in data["accounts"][:10]:
        print(f"  {a['name']}  plan={a['credentials'].get('plan_type', '-')}  "
              f"proxy={'yes' if a.get('proxy_key') else 'no'}  "
              f"reviewed_by={a.get('extra', {}).get('abc_reviewed_by', '-')}")


if __name__ == "__main__":
    _cli()
