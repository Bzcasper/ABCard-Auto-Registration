"""
邮箱服务 - 临时邮箱创建 & OTP 获取
复用现有的 Worker 邮箱 API
"""
import re
import time
import random
import string
import logging

from http_client import create_http_session

logger = logging.getLogger(__name__)


class MailProvider:
    """临时邮箱提供者"""

    def __init__(self, worker_domain: str, admin_token: str, email_domain: str):
        self.worker_domain = worker_domain.rstrip("/")
        self.admin_token = admin_token
        self.email_domain = email_domain
        self.session = create_http_session()
        self.jwt: str | None = None

    def _random_name(self) -> str:
        letters1 = "".join(random.choices(string.ascii_lowercase, k=5))
        numbers = "".join(random.choices(string.digits, k=random.randint(1, 3)))
        letters2 = "".join(random.choices(string.ascii_lowercase, k=random.randint(1, 3)))
        return letters1 + numbers + letters2

    def create_mailbox(self) -> str:
        """创建临时邮箱，返回邮箱地址"""
        name = self._random_name()
        headers = {
            "x-admin-auth": self.admin_token,
            "Content-Type": "application/json",
        }
        resp = self.session.post(
            f"{self.worker_domain}/admin/new_address",
            json={"enablePrefix": True, "name": name, "domain": self.email_domain},
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        result = resp.json()
        email = result.get("address")
        self.jwt = result.get("jwt")
        if not email:
            raise RuntimeError(f"邮箱创建失败: {result}")
        logger.info(f"临时邮箱已创建: {email}")
        return email

    def _fetch_emails(self):
        """获取邮件列表"""
        headers = {"Authorization": f"Bearer {self.jwt}"}
        resp = self.session.get(
            f"{self.worker_domain}/api/mails",
            params={"limit": 10, "offset": 0},
            headers=headers,
            timeout=30,
        )
        if resp.status_code == 200:
            return resp.json().get("results", [])
        return []

    _OTP_CONTEXT_PATTERNS = (
        r"(?:代码|验证码)\s*(?:为|是)?\s*[:：]?\s*(\d{6})",
        r"(?:code|verification\s+code|otp)\s*(?:is)?\s*[:：]?\s*(\d{6})",
    )
    _OTP_DIGITS = re.compile(r"\b(\d{6})\b")
    _OTP_CONTEXT_HINT = re.compile(r"代码|验证码|code|verification|otp", re.IGNORECASE)

    @classmethod
    def _extract_otp(cls, content: str) -> str | None:
        """从邮件内容中提取 6 位 OTP。

        先按上下文匹配（code is / 代码为 / 验证码: ...），再退化到
        含上下文关键词的行里的 6 位数字，避免把邮件里的日期、编号等
        其它 6 位数字误当成验证码。
        """
        if not content:
            return None
        for pattern in cls._OTP_CONTEXT_PATTERNS:
            m = re.search(pattern, content, re.IGNORECASE)
            if m:
                return m.group(1)
        for line in content.splitlines():
            if cls._OTP_CONTEXT_HINT.search(line):
                m = cls._OTP_DIGITS.search(line)
                if m:
                    return m.group(1)
        return None

    def wait_for_otp(self, email: str, timeout: int = 120) -> str:
        """阻塞等待 OTP 验证码"""
        logger.info(f"等待 OTP 验证码 (最长 {timeout}s)...")
        start = time.time()
        while time.time() - start < timeout:
            emails = self._fetch_emails()
            for item in emails:
                sender = item.get("source", "").lower()
                raw = item.get("raw", "")
                if "openai" in sender or "openai" in raw.lower():
                    otp = self._extract_otp(raw)
                    if otp:
                        logger.info(f"收到 OTP: {otp}")
                        return otp
            time.sleep(3 + random.uniform(0.5, 2.0))
        raise TimeoutError(f"等待 OTP 超时 ({timeout}s)")
