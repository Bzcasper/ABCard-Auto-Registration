"""付款后权益校验。

Stripe 的 confirm / verify_challenge 只说明“支付动作被受理”，
并不保证 ChatGPT 侧已经挂上 Plus/Team 订阅或优惠已生效。
本模块在付款后查询账号接口，解析订阅状态，给出三态结论：

    verified    —— 明确看到有效订阅（active/trialing 或 has_active_subscription=True）
    not_active  —— 明确看到“无订阅”
    unknown     —— 接口不可用 / 字段结构不认识（不要当成成功，也不要当成失败）

只用标准库 + 传入的 session（curl_cffi），方便单元测试。
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINTS = (
    "https://chatgpt.com/backend-api/me",
    "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27",
)

# 明确表示“当前有订阅”的布尔字段
_ACTIVE_KEYS = (
    "has_active_subscription",
    "is_paid_subscription",
    "is_subscribed",
    "has_subscription",
)
# 表示套餐名的字段
_PLAN_KEYS = (
    "subscription_plan",
    "plan_type",
    "plan_name",
    "product_name",
)
# 视为“有效订阅”的 subscription.status
_ACTIVE_STATUS = ("active", "trialing")
# 视为“没有订阅”的 subscription.status
_INACTIVE_STATUS = ("canceled", "cancelled", "incomplete_expired", "unpaid", "incomplete")

_MAX_DEPTH = 10


def extract_subscription(payload) -> dict:
    """从任意 JSON 结构里递归提取订阅状态。

    返回 {"state": "verified"|"not_active"|"unknown", "active": bool|None, "plan": str}
    """
    active: Optional[bool] = None
    plan: str = ""
    status_hit: Optional[bool] = None

    def walk(node, depth: int) -> None:
        nonlocal active, plan, status_hit
        if depth > _MAX_DEPTH:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                lk = str(key).lower()
                if lk in _ACTIVE_KEYS and isinstance(value, bool):
                    # 任一为 True 即认为有订阅；全为 False 才算无订阅
                    active = bool(value) if active is None else (active or bool(value))
                elif lk in _PLAN_KEYS and isinstance(value, str):
                    v = value.strip()
                    if v and v.lower() not in ("free", "none", "null") and not plan:
                        plan = v
                if lk == "subscription" and isinstance(value, dict):
                    st = str(value.get("status", "")).strip().lower()
                    if st in _ACTIVE_STATUS:
                        status_hit = True
                    elif st in _INACTIVE_STATUS:
                        status_hit = status_hit or False
                    sub_plan = value.get("plan") or value.get("plan_type")
                    if isinstance(sub_plan, str) and sub_plan and not plan:
                        plan = sub_plan
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(payload, 0)

    if active is True or status_hit is True:
        state = "verified"
    elif active is False or status_hit is False:
        state = "not_active"
    else:
        state = "unknown"
    return {"state": state, "active": active, "plan": plan}


def check_subscription(session, headers: Optional[dict] = None,
                       endpoints=DEFAULT_ENDPOINTS, timeout: int = 20) -> dict:
    """查询 ChatGPT 账号接口，返回订阅校验结果。

    结果 dict: {"state", "active", "plan", "source", "status_code"}
    永不抛异常（接口失败 → state="unknown"）。
    """
    base_headers = {"Accept": "application/json"}
    if headers:
        base_headers.update(headers)

    best = {"state": "unknown", "active": None, "plan": "",
            "source": "", "status_code": None}

    for url in endpoints:
        try:
            resp = session.get(url, headers=base_headers, timeout=timeout)
        except Exception as e:
            logger.debug(f"[订阅校验] {url} 请求失败: {e}")
            continue
        code = getattr(resp, "status_code", None)
        if code != 200:
            logger.debug(f"[订阅校验] {url} -> HTTP {code}")
            continue
        try:
            payload = resp.json()
        except Exception as e:
            logger.debug(f"[订阅校验] {url} 响应非 JSON: {e}")
            continue

        parsed = extract_subscription(payload)
        parsed["source"] = url
        parsed["status_code"] = code
        if parsed["state"] == "verified":
            return parsed
        if best["state"] == "unknown" and (
            parsed["state"] == "not_active" or parsed.get("plan")
        ):
            best = parsed

    return best


def is_verified(result: dict) -> bool:
    return bool(result) and result.get("state") == "verified"
