"""
自动化绑卡支付 - 配置文件
"""
import os
import json
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class MailConfig:
    """邮箱服务配置"""
    worker_domain: str = ""
    admin_token: str = ""
    email_domain: str = ""


@dataclass
class CardInfo:
    """信用卡信息"""
    number: str = ""
    cvc: str = ""
    exp_month: str = ""
    exp_year: str = ""


@dataclass
class BillingInfo:
    """账单信息"""
    name: str = "Taro Yamada"
    email: str = ""
    country: str = "JP"
    currency: str = "JPY"
    address_line1: str = "1-1-1 Shibuya"
    address_state: str = "Tokyo"
    postal_code: str = "150-0002"


@dataclass
class TeamPlanConfig:
    """团队计划配置"""
    plan_name: str = "chatgptteamplan"
    workspace_name: str = "MyWorkspace"
    price_interval: str = "month"
    seat_quantity: int = 5
    promo_campaign_id: str = "team0dollar"


@dataclass
class ProxyPoolConfig:
    """住宅 IP 池配置：每个 IP 最多承载 N 个账号，用满后换下一个 IP"""
    enabled: bool = False
    # 直接内联的代理列表，或使用 file 指向的文件（默认 proxies.txt，每行一个）
    proxies: list = field(default_factory=list)
    file: str = "proxies.txt"
    max_accounts_per_ip: int = 5
    # 住宅代理会话串模板（占位符: {username} {password} {session} {ttl}），
    # 例如 "{username}-session-{session}"；留空则直接使用原始代理 URL
    session_username_template: str = ""
    session_ttl_minutes: int = 30
    # 同一账号流程复用同一个 session（= 固定出口 IP）
    sticky_session: bool = True
    # 同一 IP 两次使用之间的最小间隔（秒），0 = 不等待
    cooldown_seconds: float = 0.0
    # 所有 IP 都用满后：True = 重置计数重新轮转，False = 停止并返回 None
    reset_on_exhausted: bool = False
    state_file: str = "outputs/proxy_usage.json"
    # 账号 ↔ 住宅 IP 固定绑定表（同一账号永远走同一出口 IP）
    binding_file: str = "outputs/account_ip_map.json"


@dataclass
class CaptchaConfig:
    """验证码打码服务配置"""
    api_url: str = "https://api.yescaptcha.com"
    client_key: str = ""


@dataclass
class Config:
    """总配置"""
    mail: MailConfig = field(default_factory=MailConfig)
    card: CardInfo = field(default_factory=CardInfo)
    billing: BillingInfo = field(default_factory=BillingInfo)
    team_plan: TeamPlanConfig = field(default_factory=TeamPlanConfig)
    captcha: CaptchaConfig = field(default_factory=CaptchaConfig)
    proxy: Optional[str] = None
    # 住宅 IP 池（每个 IP 最多 N 个账号，用满自动换 IP）
    proxy_pool: ProxyPoolConfig = field(default_factory=ProxyPoolConfig)
    # 已有凭证（可选，跳过注册直接支付时使用）
    session_token: Optional[str] = None
    access_token: Optional[str] = None
    device_id: Optional[str] = None
    # Stripe
    stripe_build_hash: str = "f197c9c0f0"

    @classmethod
    def from_file(cls, path: str) -> "Config":
        """从 JSON 文件加载配置"""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cfg = cls()
        if "mail" in data:
            cfg.mail = MailConfig(**data["mail"])
        if "card" in data:
            cfg.card = CardInfo(**data["card"])
        if "billing" in data:
            cfg.billing = BillingInfo(**data["billing"])
        if "team_plan" in data:
            cfg.team_plan = TeamPlanConfig(**data["team_plan"])
        if "captcha" in data:
            cfg.captcha = CaptchaConfig(**data["captcha"])
        if "proxy_pool" in data and isinstance(data["proxy_pool"], dict):
            _known = ProxyPoolConfig.__dataclass_fields__.keys()
            cfg.proxy_pool = ProxyPoolConfig(**{k: v for k, v in data["proxy_pool"].items() if k in _known})
        cfg.proxy = data.get("proxy")
        cfg.session_token = data.get("session_token")
        cfg.access_token = data.get("access_token")
        cfg.device_id = data.get("device_id")
        cfg.stripe_build_hash = data.get("stripe_build_hash", cfg.stripe_build_hash)
        return cfg

    def to_dict(self) -> dict:
        return {
            "mail": self.mail.__dict__,
            "card": self.card.__dict__,
            "billing": self.billing.__dict__,
            "team_plan": self.team_plan.__dict__,
            "captcha": self.captcha.__dict__,
            "proxy_pool": dict(self.proxy_pool.__dict__),
            "proxy": self.proxy,
            "session_token": self.session_token,
            "access_token": self.access_token,
            "device_id": self.device_id,
            "stripe_build_hash": self.stripe_build_hash,
        }
