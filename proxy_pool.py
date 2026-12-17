"""
住宅 IP 池 / 代理轮换
=====================
目的：降低同一出口 IP 上批量注册带来的风控与封号概率。

规则：
- 每个住宅 IP 最多承载 N 个账号（默认 5），达到上限后自动切换到下一个 IP。
- 同一个账号的整条流程（注册 → 结账 → 支付）固定使用同一个出口 IP（sticky），
  中途不换 IP；只有跨账号时才轮换。
- 用量持久化到 outputs/proxy_usage.json，进程重启后继续累计，
  不会因为重启而把同一个 IP 反复用超。
- 支持住宅代理的“会话串”（session）用户名模板，例如
  `{username}-session-{session}`：同一个账号复用一个 session 即固定出口 IP，
  换 session 即换出口 IP（多数住宅代理厂商如 Airproxy / Oxylabs / 521proxy 均为此模式）。

代理列表来源（二选一，可叠加）：
1. config.json 的 proxy_pool.proxies: ["http://user:pass@host:port", ...]
2. config.json 的 proxy_pool.file 指向的文本文件（默认 proxies.txt）：
   每行一个代理，`#` 开头为注释，可在行尾用 `| 3` 指定该 IP 的账号上限：
       http://user:pass@host:port
       http://user:pass@host:port | 3   # 这个 IP 只用 3 个账号
"""
import hashlib
import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import quote, urlsplit, urlunsplit

logger = logging.getLogger(__name__)

DEFAULT_STATE_FILE = "outputs/proxy_usage.json"
DEFAULT_PROXIES_FILE = "proxies.txt"
DEFAULT_MAX_ACCOUNTS_PER_IP = 5
DEFAULT_BINDING_FILE = "outputs/account_ip_map.json"


# ── 工具函数 ──────────────────────────────────────────────────────────

def mask_proxy(url: str) -> str:
    """脱敏代理 URL，日志/状态文件里不出现密码。"""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            auth, hostport = netloc.rsplit("@", 1)
            user = auth.split(":", 1)[0]
            netloc = f"{user}:***@{hostport}"
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except Exception:
        return "<invalid-proxy>"


def proxy_key(url: str) -> str:
    """稳定且不含凭据明文的代理标识（用于状态文件）。"""
    return hashlib.sha1((url or "").encode("utf-8")).hexdigest()[:16]


def apply_session(url: str, session: str, template: str, ttl_minutes: int = 0) -> str:
    """
    把 session 串写进代理用户名的模板替换。

    template 可用占位符: {username} {password} {session} {ttl}
    例: template="{username}-session-{session}" + ttl=30
        -> http://user-session-ab12cd34:pass@host:port
    模板为空 / 代理没有用户名时原样返回。
    """
    if not template or not url or not session:
        return url
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" not in netloc:
            return url
        auth, hostport = netloc.rsplit("@", 1)
        if ":" in auth:
            username, password = auth.split(":", 1)
        else:
            username, password = auth, ""
        new_user = template.format(
            username=username,
            password=password,
            session=session,
            ttl=str(int(ttl_minutes)) if ttl_minutes else "",
        )
        quoted_user = quote(new_user, safe="")
        if password:
            new_netloc = f"{quoted_user}:{quote(password, safe='')}@{hostport}"
        else:
            new_netloc = f"{quoted_user}@{hostport}"
        return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))
    except Exception as e:  # 模板写错不应让整个流程崩
        logger.warning(f"代理 session 模板替换失败，使用原始代理: {e}")
        return url


@dataclass
class ProxyLease:
    """一次账号流程占用的代理租约。"""
    url: str
    key: str
    label: str
    index: int
    session: str = ""
    used_before: int = 0
    max_accounts: int = DEFAULT_MAX_ACCOUNTS_PER_IP

    @property
    def ordinal(self) -> int:
        """当前是这张 IP 上的第几个账号（从 1 开始）。"""
        return self.used_before + 1


@dataclass
class _Entry:
    url: str
    max_accounts: int
    index: int

    @property
    def key(self) -> str:
        return proxy_key(self.url)


def bound_proxy_for(account_id: str, binding_file: Optional[str] = None) -> Optional[str]:
    """
    查询某账号已绑定的出口代理（含 session 串）。供 token 刷新 / 账号池复用。
    绑定文件默认 outputs/account_ip_map.json，可用环境变量 ABC_ACCOUNT_IP_MAP 覆盖。
    """
    if not account_id:
        return None
    path = binding_file or os.environ.get("ABC_ACCOUNT_IP_MAP") or DEFAULT_BINDING_FILE
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        rec = (data.get("accounts") or {}).get(str(account_id).strip().lower())
        return (rec or {}).get("proxy") or None
    except Exception:
        return None


@dataclass
class PoolStats:
    total_ips: int = 0
    available_ips: int = 0
    total_used: int = 0
    total_capacity: int = 0
    detail: list = field(default_factory=list)


# ── 配置读取 ──────────────────────────────────────────────────────────

def _parse_proxy_line(line: str):
    """解析一行代理定义 -> (url, max_accounts|None) 或 None。"""
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    # 去掉行尾注释（URL 里不会出现空白 + #）
    if " #" in raw:
        raw = raw.split(" #", 1)[0].strip()
    max_accounts = None
    if "|" in raw:
        raw, _, cap = raw.partition("|")
        raw = raw.strip()
        cap = cap.strip()
        if cap.isdigit() and int(cap) > 0:
            max_accounts = int(cap)
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    return raw, max_accounts


def load_proxy_entries(pool_cfg) -> List[_Entry]:
    """
    从配置收集代理列表。pool_cfg 为 config.ProxyPoolConfig。
    内联 proxies 在前，文件内容在后；按 URL 去重（保留首次出现的上限设置）。
    """
    entries: List[_Entry] = []
    seen = set()

    def _add(url: str, cap: Optional[int]):
        if url in seen:
            return
        seen.add(url)
        entries.append(_Entry(
            url=url,
            max_accounts=int(cap or pool_cfg.max_accounts_per_ip or DEFAULT_MAX_ACCOUNTS_PER_IP),
            index=len(entries),
        ))

    for item in (getattr(pool_cfg, "proxies", None) or []):
        if isinstance(item, dict):
            url = (item.get("url") or "").strip()
            cap = item.get("max_accounts")
        else:
            parsed = _parse_proxy_line(str(item))
            if not parsed:
                continue
            url, cap = parsed
        if url:
            if "://" not in url:
                url = "http://" + url
            _add(url, cap)

    path = getattr(pool_cfg, "file", "") or ""
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    parsed = _parse_proxy_line(line)
                    if not parsed:
                        continue
                    _add(parsed[0], parsed[1])
        except Exception as e:
            logger.warning(f"读取代理池文件 {path} 失败: {e}")
    elif path and not os.path.exists(path):
        logger.debug(f"代理池文件不存在: {path}")
    return entries


# ── 代理池 ────────────────────────────────────────────────────────────

class ProxyPool:
    """
    住宅 IP 池。典型用法（每注册一个账号调用一次 acquire）：

        pool = ProxyPool.from_config(config)
        lease = pool.acquire()
        if lease is None:  # 池子用满
            ...
        config.proxy = lease.url        # 注册 + 支付全程复用同一个 lease
        ...
        pool.report(lease, success=True)
        # 注册失败、根本没建出账号时可以把名额退回去：
        pool.refund(lease)
    """

    def __init__(self, pool_cfg, state_file: Optional[str] = None):
        self.cfg = pool_cfg
        self.entries = load_proxy_entries(pool_cfg)
        self.state_file = state_file or getattr(pool_cfg, "state_file", None) or DEFAULT_STATE_FILE
        self.max_accounts = int(getattr(pool_cfg, "max_accounts_per_ip", 0) or DEFAULT_MAX_ACCOUNTS_PER_IP)
        self._state = self._load_state()
        self.binding_file = getattr(pool_cfg, "binding_file", None) or DEFAULT_BINDING_FILE
        self._bindings = self._load_bindings()
        self._cursor = 0

    # ── 构造 ──
    @classmethod
    def from_config(cls, config, state_file: Optional[str] = None) -> Optional["ProxyPool"]:
        """config.proxy_pool.enabled 为真且至少有一个代理时返回池对象，否则 None。"""
        pool_cfg = getattr(config, "proxy_pool", None)
        if pool_cfg is None or not getattr(pool_cfg, "enabled", False):
            return None
        pool = cls(pool_cfg, state_file=state_file)
        if not pool.entries:
            logger.warning("住宅 IP 池已启用但没有可用代理（检查 proxy_pool.proxies / proxies.txt）")
            return None
        return pool

    # ── 状态持久化 ──
    def _load_state(self) -> dict:
        data = {}
        if self.state_file and os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f) or {}
            except Exception as e:
                logger.warning(f"读取代理池状态失败（按空状态处理）: {e}")
                data = {}
        if not isinstance(data, dict) or "proxies" not in data:
            data = {"version": 1, "proxies": {}}
        data.setdefault("proxies", {})
        return data

    def _save_state(self):
        if not self.state_file:
            return
        try:
            d = os.path.dirname(os.path.abspath(self.state_file))
            os.makedirs(d, exist_ok=True)
            tmp = self.state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_file)
        except Exception as e:
            logger.warning(f"写入代理池状态失败: {e}")

    def _rec(self, entry: _Entry) -> dict:
        recs = self._state.setdefault("proxies", {})
        rec = recs.get(entry.key)
        if not isinstance(rec, dict):
            rec = {"used": 0, "success": 0, "fail": 0, "label": mask_proxy(entry.url)}
            recs[entry.key] = rec
        rec.setdefault("used", 0)
        rec.setdefault("success", 0)
        rec.setdefault("fail", 0)
        rec["label"] = mask_proxy(entry.url)
        return rec

    # ── 查询 ──
    def used(self, entry: _Entry) -> int:
        return int(self._rec(entry).get("used", 0))

    def remaining(self, entry: _Entry) -> int:
        return max(0, entry.max_accounts - self.used(entry))

    def stats(self) -> PoolStats:
        st = PoolStats(total_ips=len(self.entries))
        for e in self.entries:
            rec = self._rec(e)
            u = int(rec.get("used", 0))
            st.total_used += u
            st.total_capacity += e.max_accounts
            if u < e.max_accounts:
                st.available_ips += 1
            st.detail.append({
                "label": mask_proxy(e.url),
                "key": e.key,
                "used": u,
                "max_accounts": e.max_accounts,
                "remaining": max(0, e.max_accounts - u),
                "success": int(rec.get("success", 0)),
                "fail": int(rec.get("fail", 0)),
                "last_used": rec.get("last_used", ""),
            })
        return st

    def summary(self) -> str:
        st = self.stats()
        return (f"住宅 IP 池: {st.total_ips} 个 IP, 已用 {st.total_used}/{st.total_capacity} 名额, "
                f"可用 IP {st.available_ips}/{st.total_ips}")

    # ── 分配 ──
    def _pick_entry(self) -> Optional[_Entry]:
        """按顺序填充：先用满当前 IP 的名额，再换下一个 IP。"""
        n = len(self.entries)
        for offset in range(n):
            entry = self.entries[(self._cursor + offset) % n]
            if self.used(entry) < entry.max_accounts:
                self._cursor = (self._cursor + offset) % n
                return entry
        return None

    def _reset_all(self):
        for e in self.entries:
            rec = self._rec(e)
            rec["used"] = 0
        self._cursor = 0
        self._save_state()
        logger.info("住宅 IP 池所有 IP 名额已用满，按配置重置计数重新轮转")

    def acquire(self, account_id: Optional[str] = None) -> Optional[ProxyLease]:
        """
        取一个代理租约（会立刻占用 1 个名额并落盘，崩溃也不会超用）。
        所有 IP 都达到上限时：reset_on_exhausted=True 则重置后继续，否则返回 None。
        """
        if not self.entries:
            return None
        entry = self._pick_entry()
        if entry is None:
            if not getattr(self.cfg, "reset_on_exhausted", False):
                logger.warning(f"住宅 IP 池已用满（每个 IP 已达 {self.max_accounts} 个账号上限）")
                return None
            self._reset_all()
            entry = self._pick_entry()
            if entry is None:
                return None

        rec = self._rec(entry)
        used_before = int(rec.get("used", 0))

        # 住宅代理会话串：同一账号流程固定同一个 session（= 固定出口 IP）
        session = ""
        if getattr(self.cfg, "sticky_session", True):
            if account_id:
                session = hashlib.sha1(str(account_id).encode("utf-8")).hexdigest()[:8]
            else:
                session = hashlib.sha1(
                    f"{time.time()}-{random.random()}".encode("utf-8")
                ).hexdigest()[:8]
            rec.setdefault("sessions", [])
            if session not in rec["sessions"]:
                rec["sessions"].append(session)
                rec["sessions"] = rec["sessions"][-50:]

        url = apply_session(
            entry.url, session,
            getattr(self.cfg, "session_username_template", "") or "",
            int(getattr(self.cfg, "session_ttl_minutes", 0) or 0),
        )

        # 冷却：避免同一出口 IP 刚用完马上接着用（可选）
        cooldown = float(getattr(self.cfg, "cooldown_seconds", 0) or 0)
        last_used = rec.get("last_used") or ""
        if cooldown > 0 and last_used and used_before > 0:
            try:
                prev = datetime.fromisoformat(last_used)
                if prev.tzinfo is None:
                    prev = prev.replace(tzinfo=timezone.utc)
                elapsed = (datetime.now(timezone.utc) - prev).total_seconds()
                wait = cooldown - elapsed
                if wait > 0:
                    logger.info(f"住宅 IP 冷却中，等待 {wait:.1f}s ...")
                    time.sleep(min(wait, cooldown))
            except Exception:
                pass

        rec["used"] = used_before + 1
        rec["last_used"] = datetime.now(timezone.utc).isoformat()
        self._save_state()

        lease = ProxyLease(
            url=url,
            key=entry.key,
            label=mask_proxy(entry.url),
            index=entry.index,
            session=session,
            used_before=used_before,
            max_accounts=entry.max_accounts,
        )
        logger.info(
            f"分配住宅 IP: {lease.label} | 该 IP 第 {lease.ordinal}/{lease.max_accounts} 个账号"
            + (f" | session={lease.session}" if lease.session else "")
        )
        return lease

    def report(self, lease: ProxyLease, success: bool):
        """记录一次账号流程的结果（成功/失败统计）。"""
        if lease is None:
            return
        for e in self.entries:
            if e.key == lease.key:
                rec = self._rec(e)
                if success:
                    rec["success"] = int(rec.get("success", 0)) + 1
                else:
                    rec["fail"] = int(rec.get("fail", 0)) + 1
                self._save_state()
                return

    def refund(self, lease: ProxyLease):
        """退回一个名额：流程中途失败、实际上没建出账号时调用，避免白白浪费 IP 名额。"""
        if lease is None:
            return
        for e in self.entries:
            if e.key == lease.key:
                rec = self._rec(e)
                rec["used"] = max(0, int(rec.get("used", 0)) - 1)
                self._save_state()
                logger.info(f"已退回住宅 IP 名额: {lease.label} (used={rec['used']}/{e.max_accounts})")
                return

    def reset(self):
        """清空所有 IP 的用量计数。"""
        self._state = {"version": 1, "proxies": {}}
        self._cursor = 0
        self._save_state()

    # ── 账号 ↔ 住宅 IP 固定绑定 ──
    def _load_bindings(self) -> dict:
        data = {}
        if self.binding_file and os.path.exists(self.binding_file):
            try:
                with open(self.binding_file, "r", encoding="utf-8") as f:
                    data = json.load(f) or {}
            except Exception as e:
                logger.warning(f"读取账号-IP 绑定文件失败（按空处理）: {e}")
                data = {}
        if not isinstance(data, dict) or "accounts" not in data:
            data = {"version": 1, "accounts": {}}
        data.setdefault("accounts", {})
        return data

    def _save_bindings(self):
        if not self.binding_file:
            return
        try:
            d = os.path.dirname(os.path.abspath(self.binding_file))
            os.makedirs(d, exist_ok=True)
            tmp = self.binding_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._bindings, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.binding_file)
        except Exception as e:
            logger.warning(f"写入账号-IP 绑定文件失败: {e}")

    def bind(self, account_id: str, lease: ProxyLease, rebind: bool = False) -> dict:
        """
        把账号固定绑定到某张住宅 IP 的 session 上。
        默认保持首次绑定（同一账号永远走同一出口 IP）；rebind=True 才改绑。
        """
        if not account_id or lease is None:
            return {}
        key = str(account_id).strip().lower()
        accounts = self._bindings.setdefault("accounts", {})
        now = datetime.now(timezone.utc).isoformat()
        existing = accounts.get(key)
        if existing and existing.get("proxy_key") != lease.key and not rebind:
            logger.info(f"账号 {key} 已绑定 {existing.get('label')}，保持原绑定")
            return existing
        rec = {
            "proxy_key": lease.key,
            "label": lease.label,
            "proxy": lease.url,
            "session": lease.session,
            "bound_at": (existing or {}).get("bound_at") or now,
            "updated_at": now,
        }
        accounts[key] = rec
        self._bindings["updated_at"] = now
        self._save_bindings()
        logger.info(f"账号 {key} 固定绑定住宅 IP: {lease.label}" + (f" (session={lease.session})" if lease.session else ""))
        return rec

    def binding_for(self, account_id: str) -> Optional[dict]:
        """查询账号当前绑定的 IP 记录。"""
        return (self._bindings.get("accounts") or {}).get(str(account_id).strip().lower())

    def accounts_on(self, key: str) -> list:
        """某张 IP（proxy_key）上固定了哪些账号。"""
        return [acc for acc, rec in (self._bindings.get("accounts") or {}).items()
                if rec.get("proxy_key") == key]

    def lease_for_account(self, account_id: str) -> Optional[ProxyLease]:
        """已有账号复用原出口 IP 的租约（不额外占用名额）。"""
        rec = self.binding_for(account_id)
        if not rec or not rec.get("proxy"):
            return None
        entry = next((e for e in self.entries if e.key == rec.get("proxy_key")), None)
        return ProxyLease(
            url=rec["proxy"],
            key=rec.get("proxy_key", ""),
            label=rec.get("label") or mask_proxy(rec["proxy"]),
            index=entry.index if entry else -1,
            session=rec.get("session", ""),
            used_before=max(0, self.used(entry) - 1) if entry else 0,
            max_accounts=entry.max_accounts if entry else self.max_accounts,
        )

# ── CLI：查看 / 重置代理池状态 ────────────────────────────────────────

def _cli():
    import argparse
    from config import Config

    parser = argparse.ArgumentParser(description="住宅 IP 池状态")
    parser.add_argument("--config", "-c", default="config.json")
    parser.add_argument("--reset", action="store_true", help="清空所有 IP 的用量计数")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if os.path.exists(args.config):
        cfg = Config.from_file(args.config)
    else:
        cfg = Config()
        cfg.proxy_pool.enabled = True
    if not cfg.proxy_pool.enabled:
        cfg.proxy_pool.enabled = True
    pool = ProxyPool(cfg.proxy_pool)
    if args.reset:
        pool.reset()
        print("已重置代理池用量计数")
    st = pool.stats()
    print(f"共 {st.total_ips} 个 IP, 已用 {st.total_used}/{st.total_capacity} 名额, 可用 IP {st.available_ips}/{st.total_ips}")
    for d in st.detail:
        print(f"  {d['label']}  used={d['used']}/{d['max_accounts']}  "
              f"success={d['success']} fail={d['fail']}  last_used={d['last_used'] or '-'}")


if __name__ == "__main__":
    _cli()
