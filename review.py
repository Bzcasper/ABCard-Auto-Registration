"""
真人核对队列（注册机产出 → 人工审核 → 只导出通过审核的账号给 Sub2API）
=====================================================================

背景：ABCard 自动注册/付款出来的账号，直接灌进 Sub2API 号池风险高——邮箱、
套餐、订阅状态、出口 IP 都可能需要人再看一眼。这里提供一个最小的审核门禁：

    outputs/all_accounts.json  ──sync──▶  outputs/review_queue.json
                                                  │
                                    approve / reject（记录核对人 + 时间）
                                                  │
                                    sub2api_export.py（默认只导出 approved）

数据结构（outputs/review_queue.json）::

    {
      "version": 1,
      "updated_at": "2026-01-01T00:00:00Z",
      "accounts": {
        "<email 小写>": {
          "email": "a@b.com",
          "status": "pending" | "approved" | "rejected",
          "queued_at": "...", "reviewed_at": null | "...",
          "reviewer": null | "张三",
          "note": "",
          "plan": "plus", "subscription_state": "verified",
          "proxy_label": "住宅-1"
        }
      }
    }

CLI::

    py -3 review.py sync                       # 把 all_accounts.json 里新账号放进待核对队列
    py -3 review.py list                       # 列出待核对账号
    py -3 review.py list --status all --json
    py -3 review.py approve a@b.com --reviewer 张三 --note "订阅已验证"
    py -3 review.py reject  c@d.com --reviewer 张三 --note "邮箱可疑"
    py -3 review.py status                     # 队列统计
"""
import argparse
import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

DEFAULT_QUEUE_FILE = "outputs/review_queue.json"
DEFAULT_ACCOUNTS_FILE = "outputs/all_accounts.json"

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
VALID_STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED)


# ── 工具 ──────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_email(email: str) -> str:
    return str(email or "").strip().lower()


def _atomic_write_json(path: str, data) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ── 队列读写 ──────────────────────────────────────────────────────────

def empty_queue() -> dict:
    return {"version": 1, "updated_at": _now_iso(), "accounts": {}}


def load_queue(path: str = DEFAULT_QUEUE_FILE) -> dict:
    """读取审核队列；文件不存在时返回空队列（不抛异常）。"""
    if not path or not os.path.exists(path):
        return empty_queue()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f) or {}
    except Exception as e:
        logger.warning(f"读取审核队列 {path} 失败: {e}")
        return empty_queue()
    if not isinstance(raw, dict):
        return empty_queue()
    accounts = raw.get("accounts")
    if not isinstance(accounts, dict):
        accounts = {}
    return {
        "version": int(raw.get("version") or 1),
        "updated_at": raw.get("updated_at") or _now_iso(),
        "accounts": accounts,
    }


def save_queue(queue: dict, path: str = DEFAULT_QUEUE_FILE) -> str:
    queue = dict(queue or {})
    queue["version"] = int(queue.get("version") or 1)
    queue["updated_at"] = _now_iso()
    queue.setdefault("accounts", {})
    _atomic_write_json(path, queue)
    return path


# ── 入队 ──────────────────────────────────────────────────────────────

def _snapshot(account: dict) -> dict:
    """从 all_accounts.json 的账号条目里抽审核需要的字段（不含 token）。"""
    subscription = account.get("subscription") or {}
    plan = ""
    if isinstance(subscription, dict):
        plan = str(subscription.get("plan") or "")
    plan = plan or str(account.get("plan") or "")
    return {
        "plan": plan,
        "subscription_state": str(account.get("subscription_state") or ""),
        "proxy_label": str(account.get("proxy_label") or ""),
    }


def enqueue_accounts(accounts: Iterable[dict], queue: Optional[dict] = None) -> dict:
    """
    把账号放进待核对队列。
    - 已在队列里的账号：保留其审核状态（approved/rejected 不会被覆盖），只刷新快照字段；
    - 新账号：status=pending。
    """
    queue = queue if queue is not None else empty_queue()
    entries = queue.setdefault("accounts", {})
    for acc in accounts or []:
        if not isinstance(acc, dict):
            continue
        email = _norm_email(acc.get("email", ""))
        if not email:
            continue
        snap = _snapshot(acc)
        existing = entries.get(email)
        if isinstance(existing, dict):
            existing.update(snap)
            existing["email"] = email
            continue
        entries[email] = {
            "email": email,
            "status": STATUS_PENDING,
            "queued_at": _now_iso(),
            "reviewed_at": None,
            "reviewer": None,
            "note": "",
            **snap,
        }
    return queue


def sync_from_accounts(accounts_file: str = DEFAULT_ACCOUNTS_FILE,
                       queue_file: str = DEFAULT_QUEUE_FILE) -> dict:
    """把 all_accounts.json 里的账号同步进审核队列（不改变已有审核结论）。"""
    accounts = _load_accounts(accounts_file)
    queue = enqueue_accounts(accounts, load_queue(queue_file))
    save_queue(queue, queue_file)
    return queue


# ── 审核动作 ──────────────────────────────────────────────────────────

def decide(queue: dict, email: str, status: str, reviewer: str, note: str = "") -> dict:
    """
    记录一次人工核对。reviewer 必填（谁核对的），并写入 reviewed_at。
    status 只能是 approved / rejected。
    """
    if status not in (STATUS_APPROVED, STATUS_REJECTED):
        raise ValueError(f"status 必须是 approved 或 rejected，收到: {status!r}")
    reviewer = str(reviewer or "").strip()
    if not reviewer:
        raise ValueError("必须提供核对人（reviewer）")
    key = _norm_email(email)
    entries = queue.setdefault("accounts", {})
    entry = entries.get(key)
    if not isinstance(entry, dict):
        raise KeyError(f"审核队列里没有账号: {email}")
    entry["status"] = status
    entry["reviewed_at"] = _now_iso()
    entry["reviewer"] = reviewer
    entry["note"] = str(note or "")
    return entry


def approve(queue: dict, email: str, reviewer: str, note: str = "") -> dict:
    return decide(queue, email, STATUS_APPROVED, reviewer, note)


def reject(queue: dict, email: str, reviewer: str, note: str = "") -> dict:
    return decide(queue, email, STATUS_REJECTED, reviewer, note)


# ── 查询 ──────────────────────────────────────────────────────────────

def entries_with_status(queue: dict, status: str = STATUS_PENDING) -> List[dict]:
    entries = (queue or {}).get("accounts", {}) or {}
    out = []
    for entry in entries.values():
        if not isinstance(entry, dict):
            continue
        if status == "all" or entry.get("status") == status:
            out.append(entry)
    out.sort(key=lambda e: (e.get("queued_at") or "", e.get("email") or ""))
    return out


REVIEW_STATUS_LABELS = {
    STATUS_PENDING: "⏳ 待核对",
    STATUS_APPROVED: "✅ 通过",
    STATUS_REJECTED: "❌ 拒绝",
}


def display_rows(queue: dict) -> List[dict]:
    """给 UI / CLI 表格用的展示行（不含 token，只带核对需要的字段）。"""
    rows: List[dict] = []
    for entry in entries_with_status(queue, "all"):
        status = str(entry.get("status") or "")
        rows.append({
            "email": entry.get("email", ""),
            "plan": entry.get("plan", "") or "-",
            "subscription_state": entry.get("subscription_state", "") or "-",
            "proxy_label": entry.get("proxy_label", "") or "-",
            "status": status,
            "status_label": REVIEW_STATUS_LABELS.get(status, status),
            "reviewer": entry.get("reviewer", "") or "-",
            "note": entry.get("note", "") or "",
        })
    return rows


def approved_emails(queue: dict) -> Set[str]:
    return {k for k, v in ((queue or {}).get("accounts", {}) or {}).items()
            if isinstance(v, dict) and v.get("status") == STATUS_APPROVED}


def filter_accounts(accounts: Iterable[dict], queue: dict,
                    statuses: Iterable[str] = (STATUS_APPROVED,)) -> List[dict]:
    """按审核结论过滤账号列表。"""
    entries = (queue or {}).get("accounts", {}) or {}
    wanted = set(statuses)
    out = []
    for acc in accounts or []:
        if not isinstance(acc, dict):
            continue
        entry = entries.get(_norm_email(acc.get("email", "")))
        if isinstance(entry, dict) and entry.get("status") in wanted:
            out.append(acc)
    return out


def review_map(queue: dict) -> Dict[str, dict]:
    """email → {reviewer, reviewed_at, status}，供导出时写进 extra。"""
    out: Dict[str, dict] = {}
    for key, entry in ((queue or {}).get("accounts", {}) or {}).items():
        if not isinstance(entry, dict):
            continue
        if entry.get("status") != STATUS_APPROVED:
            continue
        out[key] = {
            "status": entry.get("status"),
            "reviewer": entry.get("reviewer") or "",
            "reviewed_at": entry.get("reviewed_at") or "",
            "note": entry.get("note") or "",
        }
    return out


def summary(queue: dict) -> dict:
    entries = (queue or {}).get("accounts", {}) or {}
    counts = {s: 0 for s in VALID_STATUSES}
    for entry in entries.values():
        if isinstance(entry, dict) and entry.get("status") in counts:
            counts[entry["status"]] += 1
    counts["total"] = len(entries)
    return counts


def _load_accounts(accounts_file: str) -> List[dict]:
    if not accounts_file or not os.path.exists(accounts_file):
        return []
    try:
        with open(accounts_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        logger.warning(f"读取账号文件 {accounts_file} 失败: {e}")
        return []
    if isinstance(raw, list):
        return [a for a in raw if isinstance(a, dict)]
    if isinstance(raw, dict):
        if isinstance(raw.get("accounts"), list):
            return [a for a in raw["accounts"] if isinstance(a, dict)]
        if raw.get("email"):
            return [raw]
    return []


# ── CLI ───────────────────────────────────────────────────────────────

def _cli():
    parser = argparse.ArgumentParser(description="ABCard 账号人工核对队列")
    parser.add_argument("--queue", default=DEFAULT_QUEUE_FILE, help="审核队列文件路径")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="把 all_accounts.json 的新账号放入待核对队列")
    p_sync.add_argument("--accounts", default=DEFAULT_ACCOUNTS_FILE)

    p_list = sub.add_parser("list", help="列出账号")
    p_list.add_argument("--status", default=STATUS_PENDING,
                        choices=list(VALID_STATUSES) + ["all"])
    p_list.add_argument("--json", action="store_true", dest="as_json")

    p_ok = sub.add_parser("approve", help="标记账号为已核对通过")
    p_ok.add_argument("emails", nargs="+")
    p_ok.add_argument("--reviewer", required=True)
    p_ok.add_argument("--note", default="")

    p_no = sub.add_parser("reject", help="标记账号为核对不通过")
    p_no.add_argument("emails", nargs="+")
    p_no.add_argument("--reviewer", required=True)
    p_no.add_argument("--note", default="")

    sub.add_parser("status", help="打印队列统计")

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.cmd == "sync":
        queue = sync_from_accounts(args.accounts, args.queue)
        s = summary(queue)
        print(f"审核队列: {args.queue} | 待核对 {s['pending']}，通过 {s['approved']}，"
              f"拒绝 {s['rejected']}，共 {s['total']}")
        return

    queue = load_queue(args.queue)

    if args.cmd == "list":
        entries = entries_with_status(queue, args.status)
        if args.as_json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
            return
        if not entries:
            print(f"（{args.status} 状态没有账号）")
            return
        for e in entries:
            plan = e.get("plan") or "-"
            sub_state = e.get("subscription_state") or "-"
            reviewed = ""
            if e.get("reviewer"):
                reviewed = f" | {e['reviewer']} @ {e.get('reviewed_at') or '-'}"
            note = f" | {e['note']}" if e.get("note") else ""
            print(f"{e['email']:<45} plan={plan:<6} sub={sub_state:<10}"
                  f" proxy={e.get('proxy_label') or '-'}{reviewed}{note}")
        return

    if args.cmd in ("approve", "reject"):
        status = STATUS_APPROVED if args.cmd == "approve" else STATUS_REJECTED
        for email in args.emails:
            entry = decide(queue, email, status, args.reviewer, args.note)
            print(f"{entry['email']} → {entry['status']} (核对人 {entry['reviewer']}, "
                  f"{entry['reviewed_at']})")
        save_queue(queue, args.queue)
        return

    if args.cmd == "status":
        s = summary(queue)
        print(f"待核对 {s['pending']}，通过 {s['approved']}，拒绝 {s['rejected']}，共 {s['total']}")
        return


if __name__ == "__main__":
    _cli()
