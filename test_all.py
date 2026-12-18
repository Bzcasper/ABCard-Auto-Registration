"""
自动化绑卡支付 - 单元测试
测试可脱离外部服务运行的模块逻辑
"""
import json
import os
import sys
import uuid
import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))

from config import Config, CardInfo, BillingInfo, MailConfig, TeamPlanConfig
from mail_provider import MailProvider
from stripe_fingerprint import StripeFingerprint
from auth_flow import AuthFlow, AuthResult
from payment_flow import PaymentFlow, PaymentResult
from logger import setup_logging, ResultStore


class TestConfig(unittest.TestCase):
    """配置模块测试"""

    def test_default_config(self):
        cfg = Config()
        self.assertEqual(cfg.billing.country, "JP")
        self.assertEqual(cfg.team_plan.plan_name, "chatgptteamplan")
        self.assertIsNone(cfg.proxy)
        self.assertEqual(cfg.stripe_build_hash, "f197c9c0f0")

    def test_config_from_file(self):
        test_data = {
            "card": {"number": "4242424242424242", "cvc": "123", "exp_month": "12", "exp_year": "2030"},
            "billing": {"name": "Test", "country": "US", "currency": "USD"},
            "proxy": "http://127.0.0.1:7890",
        }
        test_path = "/tmp/test_config_bindcard.json"
        with open(test_path, "w") as f:
            json.dump(test_data, f)
        try:
            cfg = Config.from_file(test_path)
            self.assertEqual(cfg.card.number, "4242424242424242")
            self.assertEqual(cfg.billing.country, "US")
            self.assertEqual(cfg.proxy, "http://127.0.0.1:7890")
        finally:
            os.remove(test_path)

    def test_config_to_dict(self):
        cfg = Config()
        d = cfg.to_dict()
        self.assertIn("card", d)
        self.assertIn("billing", d)
        self.assertIn("mail", d)
        self.assertEqual(d["billing"]["country"], "JP")


class TestMailProvider(unittest.TestCase):
    """邮箱服务测试"""

    def test_random_name_format(self):
        mp = MailProvider("https://test.com", "token", "test.com")
        name = mp._random_name()
        self.assertTrue(len(name) >= 7)
        self.assertTrue(name[0].isalpha())

    def test_extract_otp_code_is(self):
        self.assertEqual(MailProvider._extract_otp("Your code is 123456"), "123456")

    def test_extract_otp_chinese(self):
        self.assertEqual(MailProvider._extract_otp("你的代码为 654321"), "654321")

    def test_extract_otp_plain_digits(self):
        self.assertEqual(MailProvider._extract_otp("验证码: 789012"), "789012")

    def test_extract_otp_no_code(self):
        self.assertIsNone(MailProvider._extract_otp("Hello world"))

    @patch.object(MailProvider, '_fetch_emails')
    def test_wait_for_otp_success(self, mock_fetch):
        mock_fetch.return_value = [
            {"source": "noreply@openai.com", "raw": "Your code is 999888"}
        ]
        mp = MailProvider("https://test.com", "token", "test.com")
        mp.jwt = "fake_jwt"
        otp = mp.wait_for_otp("test@test.com", timeout=5)
        self.assertEqual(otp, "999888")

    @patch.object(MailProvider, '_fetch_emails')
    def test_wait_for_otp_timeout(self, mock_fetch):
        mock_fetch.return_value = []
        mp = MailProvider("https://test.com", "token", "test.com")
        mp.jwt = "fake_jwt"
        with self.assertRaises(TimeoutError):
            mp.wait_for_otp("test@test.com", timeout=1)


class TestStripeFingerprint(unittest.TestCase):
    """Stripe 指纹测试"""

    def test_default_values(self):
        fp = StripeFingerprint()
        self.assertTrue(len(fp.muid) == 36)  # UUID v4
        self.assertTrue(len(fp.sid) == 36)

    def test_get_params(self):
        fp = StripeFingerprint()
        fp.guid = "test-guid"
        fp.muid = "test-muid"
        fp.sid = "test-sid"
        params = fp.get_params()
        self.assertEqual(params["guid"], "test-guid")
        self.assertEqual(params["muid"], "test-muid")
        self.assertEqual(params["sid"], "test-sid")

    @patch('stripe_fingerprint.create_http_session')
    def test_fallback_on_failure(self, mock_session_fn):
        mock_session = MagicMock()
        mock_session.post.side_effect = Exception("Network error")
        mock_session_fn.return_value = mock_session
        fp = StripeFingerprint()
        fp.session = mock_session
        result = fp.fetch_from_m_stripe()
        self.assertFalse(result)
        self.assertTrue(len(fp.guid) > 0)  # fallback 生成了值


class TestAuthResult(unittest.TestCase):
    """认证结果测试"""

    def test_is_valid_true(self):
        ar = AuthResult()
        ar.session_token = "token123"
        ar.access_token = "access123"
        self.assertTrue(ar.is_valid())

    def test_is_valid_false(self):
        ar = AuthResult()
        ar.session_token = "token123"
        self.assertFalse(ar.is_valid())

    def test_to_dict(self):
        ar = AuthResult()
        ar.email = "test@test.com"
        ar.session_token = "st"
        d = ar.to_dict()
        self.assertEqual(d["email"], "test@test.com")
        self.assertIn("device_id", d)


class TestPaymentResult(unittest.TestCase):
    """支付结果测试"""

    def test_default(self):
        pr = PaymentResult()
        self.assertFalse(pr.success)
        self.assertEqual(pr.error, "")

    def test_to_dict(self):
        pr = PaymentResult()
        pr.checkout_session_id = "cs_test_xxx"
        pr.success = True
        d = pr.to_dict()
        self.assertEqual(d["checkout_session_id"], "cs_test_xxx")
        self.assertTrue(d["success"])


class TestResultStore(unittest.TestCase):
    """结果持久化测试"""

    def setUp(self):
        self.test_dir = "/tmp/test_bindcard_outputs"
        self.store = ResultStore(output_dir=self.test_dir)

    def tearDown(self):
        import shutil
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir)

    def test_save_result(self):
        path = self.store.save_result({"test": True}, "test")
        self.assertTrue(os.path.exists(path))
        with open(path) as f:
            data = json.load(f)
        self.assertTrue(data["test"])

    def test_append_history(self):
        self.store.append_history(
            email="test@test.com",
            status="success",
            checkout_session_id="cs_xxx",
        )
        self.assertTrue(os.path.exists(self.store.history_file))
        with open(self.store.history_file) as f:
            lines = f.readlines()
        self.assertEqual(len(lines), 2)  # header + 1 row

    def test_save_credentials(self):
        path = self.store.save_credentials({"session_token": "xxx"})
        self.assertTrue(os.path.exists(path))


class TestPaymentFlowConfirmFormData(unittest.TestCase):
    """支付 confirm 参数构造测试"""

    def test_confirm_form_data_structure(self):
        """验证 confirm 请求的表单数据包含所有必需字段"""
        config = Config()
        config.card = CardInfo(
            number="4242424242424242", cvc="123",
            exp_month="12", exp_year="2030"
        )
        config.billing = BillingInfo(
            name="Test", email="test@x.com",
            country="JP", currency="JPY",
        )

        auth = AuthResult()
        auth.session_token = "fake_session"
        auth.access_token = "fake_access"
        auth.device_id = str(uuid.uuid4())
        auth.email = "test@x.com"

        pf = PaymentFlow(config, auth)

        # 验证指纹参数存在
        fp_params = pf.fingerprint.get_params()
        self.assertIn("guid", fp_params)
        self.assertIn("muid", fp_params)
        self.assertIn("sid", fp_params)


class TestSetupLogging(unittest.TestCase):
    """日志配置测试"""

    def test_setup_logging_creates_file(self):
        import shutil
        import logging
        import tempfile
        test_dir = os.path.join(tempfile.mkdtemp(prefix="abcard_logs_"), "logs")
        try:
            log_file = setup_logging(debug=False, log_dir=test_dir)
            self.assertTrue(os.path.exists(log_file))
        finally:
            # Windows 下必须先关闭文件 handler 才能删除日志文件
            for h in list(logging.getLogger().handlers):
                try:
                    h.close()
                except Exception:
                    pass
            logging.getLogger().handlers.clear()
            shutil.rmtree(os.path.dirname(test_dir), ignore_errors=True)


class TestUAConsistency(unittest.TestCase):
    """UA 必须与 curl_cffi impersonate 版本一致"""

    def test_default_impersonate_has_profile(self):
        from http_client import DEFAULT_IMPERSONATE, IMPERSONATE_PROFILES
        self.assertIn(DEFAULT_IMPERSONATE, IMPERSONATE_PROFILES)

    def test_user_agent_matches_profile_version(self):
        from http_client import user_agent_for, IMPERSONATE_PROFILES
        for profile, ua in IMPERSONATE_PROFILES.items():
            version = profile.replace("chrome", "Chrome/") + ".0.0.0"
            self.assertIn(version, user_agent_for(profile), profile)
        self.assertIn("Chrome/142.0.0.0", user_agent_for("chrome142"))
        self.assertIn("Chrome/136.0.0.0", user_agent_for("chrome136"))

    def test_unknown_profile_falls_back(self):
        from http_client import user_agent_for, USER_AGENT
        self.assertEqual(user_agent_for("nope"), USER_AGENT)

    def test_human_pause_within_bounds(self):
        from http_client import human_pause
        with patch("http_client.time.sleep") as m:
            d = human_pause(0.5, 1.5)
        self.assertTrue(0.5 <= d <= 1.5)
        m.assert_called_once()


class TestOtpExtractionVariants(unittest.TestCase):
    """OTP 提取：优先上下文，其次关键词行"""

    def _mp(self):
        return MailProvider(worker_domain="http://x", admin_token="t", email_domain="x.com")

    def test_context_number_wins(self):
        body = "Your order #123456 shipped. Your ChatGPT verification code is 987654."
        self.assertEqual(self._mp()._extract_otp(body), "987654")

    def test_html_context(self):
        html = "<p>Your <b>verification code</b>: <span>432198</span></p>"
        self.assertEqual(self._mp()._extract_otp(html), "432198")

    def test_no_number_returns_none(self):
        self.assertIsNone(self._mp()._extract_otp("no digits here"))


class TestSubscriptionCheck(unittest.TestCase):
    """付款后权益校验的三态解析"""

    def test_extract_verified_from_flat(self):
        from subscription_check import extract_subscription
        r = extract_subscription({"has_active_subscription": True, "subscription_plan": "chatgptplusplan"})
        self.assertEqual(r["state"], "verified")
        self.assertEqual(r["plan"], "chatgptplusplan")

    def test_extract_verified_nested_subscription(self):
        from subscription_check import extract_subscription
        r = extract_subscription({"accounts": {"default": {"subscription": {"status": "active", "plan": "plus"}}}})
        self.assertEqual(r["state"], "verified")
        self.assertEqual(r["plan"], "plus")

    def test_extract_not_active(self):
        from subscription_check import extract_subscription
        r = extract_subscription({"has_active_subscription": False, "subscription_plan": "free"})
        self.assertEqual(r["state"], "not_active")
        self.assertEqual(r["plan"], "")

    def test_extract_unknown(self):
        from subscription_check import extract_subscription
        self.assertEqual(extract_subscription({"foo": "bar"})["state"], "unknown")
        self.assertEqual(extract_subscription([])["state"], "unknown")

    def test_check_subscription_uses_second_endpoint(self):
        from subscription_check import check_subscription
        s = MagicMock()
        r1 = MagicMock(status_code=401)
        r2 = MagicMock(status_code=200)
        r2.json.return_value = {"has_active_subscription": True, "subscription_plan": "chatgptplusplan"}
        s.get.side_effect = [r1, r2]
        res = check_subscription(s, endpoints=("https://a", "https://b"))
        self.assertEqual(res["state"], "verified")
        self.assertEqual(res["source"], "https://b")

    def test_check_subscription_survives_exceptions(self):
        from subscription_check import check_subscription
        s = MagicMock()
        s.get.side_effect = RuntimeError("network down")
        res = check_subscription(s, endpoints=("https://a",))
        self.assertEqual(res["state"], "unknown")


class TestStripeProxyInheritance(unittest.TestCase):
    """Stripe 请求默认与 ChatGPT 共用代理，保证出口 IP 一致"""

    def _pf(self, proxy=None, stripe_proxy=None):
        cfg = Config()
        cfg.proxy = proxy
        auth = AuthResult()
        auth.session_token = "s"
        auth.device_id = "d"
        return PaymentFlow(cfg, auth, stripe_proxy=stripe_proxy)

    def test_default_inherits_config_proxy(self):
        pf = self._pf(proxy="http://127.0.0.1:7897")
        self.assertEqual(pf._stripe_proxy, "http://127.0.0.1:7897")

    def test_explicit_override_wins(self):
        pf = self._pf(proxy="http://a:1", stripe_proxy="http://b:2")
        self.assertEqual(pf._stripe_proxy, "http://b:2")

    def test_none_when_no_proxy(self):
        self.assertIsNone(self._pf(proxy=None)._stripe_proxy)


class TestMasterCredentialsFile(unittest.TestCase):
    """upsert 主账号文件，token_manager 可读取"""

    def test_upsert_and_token_manager_roundtrip(self):
        import shutil
        import tempfile
        from token_manager import TokenManager
        tmp = tempfile.mkdtemp()
        try:
            store = ResultStore(output_dir=tmp)
            store.upsert_master_credentials({"email": "a@x.com", "session_token": "s1", "access_token": "t1"})
            store.upsert_master_credentials({"email": "a@x.com", "session_token": "s2", "access_token": "t2"})
            store.upsert_master_credentials({"email": "b@x.com", "session_token": "s3", "access_token": "t3"})
            with open(os.path.join(tmp, "all_accounts.json"), encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(len(data["accounts"]), 2)
            tm = TokenManager(credentials_path=os.path.join(tmp, "all_accounts.json"))
            creds = tm.load_credentials("a@x.com")
            self.assertIsNotNone(creds)
            self.assertEqual(creds.session_token, "s2")
            self.assertEqual(len(tm.load_all_credentials()), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_token_manager_accepts_list_and_flat(self):
        import shutil
        import tempfile
        from token_manager import TokenManager
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "list.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump([{"email": "l@x.com", "session_token": "s"}], f)
            self.assertEqual(len(TokenManager(credentials_path=p).load_all_credentials()), 1)
            p2 = os.path.join(tmp, "flat.json")
            with open(p2, "w", encoding="utf-8") as f:
                json.dump({"email": "f@x.com", "session_token": "s"}, f)
            self.assertEqual(len(TokenManager(credentials_path=p2).load_all_credentials()), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestHistoryMigration(unittest.TestCase):
    """旧 history.csv 缺列时自动补列"""

    def test_old_history_gets_subscription_column(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "history.csv")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write("timestamp,email,status,checkout_session_id,payment_status,error,detail_file\n")
                f.write("t,e@x.com,success,cs1,200,err,f.json\n")
            store = ResultStore(output_dir=tmp)
            store.append_history(email="n@x.com", status="failed", subscription_state="unknown")
            with open(path, encoding="utf-8", newline="") as f:
                rows = list(__import__("csv").reader(f))
            self.assertIn("subscription_state", rows[0])
            self.assertEqual(len(rows), 3)
            for row in rows[1:]:
                self.assertEqual(len(row), len(rows[0]))
            self.assertEqual(rows[1][rows[0].index("error")], "err")
            self.assertEqual(rows[2][rows[0].index("subscription_state")], "unknown")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestAccountIpBinding(unittest.TestCase):
    """账号 ↔ 住宅 IP 固定绑定"""

    def _pool(self, tmp, **kw):
        from config import ProxyPoolConfig
        from proxy_pool import ProxyPool
        kw.setdefault("proxies", ["http://u:p@gw1.example.com:8000", "http://u:p@gw2.example.com:8000"])
        kw.setdefault("file", "")
        kw.setdefault("max_accounts_per_ip", 2)
        cfg = ProxyPoolConfig(
            enabled=True,
            state_file=os.path.join(tmp, "usage.json"),
            binding_file=os.path.join(tmp, "account_ip_map.json"),
            **kw,
        )
        return ProxyPool(cfg)

    def test_bind_persists_and_keeps_first(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp)
            l1 = pool.acquire()
            rec = pool.bind("A@X.com", l1)
            self.assertEqual(rec["proxy_key"], l1.key)
            self.assertEqual(rec["proxy"], l1.url)
            # 已绑定账号再次绑定到另一张 IP：默认保持原绑定
            l2 = pool.acquire()
            rec2 = pool.bind("a@x.com", l2)
            self.assertEqual(rec2["proxy_key"], l1.key)
            # rebind=True 才改绑
            rec3 = pool.bind("a@x.com", l2, rebind=True)
            self.assertEqual(rec3["proxy_key"], l2.key)
            # 新实例（重启）仍读得到
            pool2 = self._pool(tmp)
            self.assertEqual(pool2.binding_for("a@x.com")["proxy_key"], l2.key)
            self.assertIn("a@x.com", pool2.accounts_on(l2.key))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_lease_for_account_reuses_proxy(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, session_username_template="{username}-session-{session}")
            l1 = pool.acquire(account_id="b@x.com")
            pool.bind("b@x.com", l1)
            again = pool.lease_for_account("B@X.com")
            self.assertIsNotNone(again)
            self.assertEqual(again.url, l1.url)
            self.assertEqual(again.session, l1.session)
            self.assertIsNone(pool.lease_for_account("nobody@x.com"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bound_proxy_for_reads_binding_file(self):
        import shutil
        import tempfile
        from proxy_pool import bound_proxy_for
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, session_username_template="{username}-session-{session}")
            lease = pool.acquire(account_id="c@x.com")
            pool.bind("c@x.com", lease)
            self.assertEqual(bound_proxy_for("c@x.com", pool.binding_file), lease.url)
            self.assertEqual(bound_proxy_for("C@X.COM", pool.binding_file), lease.url)
            self.assertIsNone(bound_proxy_for("nobody@x.com", pool.binding_file))
            self.assertIsNone(bound_proxy_for("c@x.com", os.path.join(tmp, "missing.json")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSub2ApiExport(unittest.TestCase):
    """导出 Sub2API 可导入的账号池数据"""

    def _jwt(self, plan="plus", account_id="acc_1", exp=4102444800):
        import jwt
        return jwt.encode(
            {
                "exp": exp,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": plan,
                    "chatgpt_account_id": account_id,
                },
            },
            "secret",
            algorithm="HS256",
        )

    def test_parse_proxy_url_and_key(self):
        from sub2api_export import parse_proxy_url, build_proxy_key
        p = parse_proxy_url("http://user-session-ab12:pa%40ss@gw.example.com:8000")
        self.assertEqual(p["protocol"], "http")
        self.assertEqual(p["host"], "gw.example.com")
        self.assertEqual(p["port"], 8000)
        self.assertEqual(p["username"], "user-session-ab12")
        self.assertEqual(p["password"], "pa@ss")
        self.assertEqual(build_proxy_key(p), "http|gw.example.com|8000|user-session-ab12|pa@ss")
        self.assertIsNone(parse_proxy_url(""))
        self.assertEqual(parse_proxy_url("socks5h://u:p@h:1080")["protocol"], "socks5")

    def test_build_payload_links_account_to_proxy(self):
        from sub2api_export import build_sub2api_payload
        at = self._jwt()
        accounts = [{"email": "u1@x.com", "access_token": at, "session_token": "st1", "device_id": "d1"}]
        bindings = {"u1@x.com": {
            "proxy": "http://user-session-ab12:pass@gw.example.com:8000",
            "label": "http://user:***@gw.example.com:8000",
            "session": "ab12",
        }}
        payload = build_sub2api_payload(accounts, bindings)
        data = payload["data"]
        self.assertEqual(data["type"], "sub2api-data")
        self.assertEqual(len(data["accounts"]), 1)
        self.assertEqual(len(data["proxies"]), 1)
        acc = data["accounts"][0]
        self.assertEqual(acc["name"], "u1@x.com")
        self.assertEqual(acc["platform"], "openai")
        self.assertEqual(acc["type"], "oauth")
        self.assertEqual(acc["credentials"]["access_token"], at)
        self.assertEqual(acc["credentials"]["plan_type"], "plus")
        self.assertEqual(acc["credentials"]["chatgpt_account_id"], "acc_1")
        self.assertIn("expires_at", acc["credentials"])
        self.assertEqual(acc["extra"]["abc_session_token"], "st1")
        # 账号通过 proxy_key 绑定到对应住宅代理
        self.assertEqual(acc["proxy_key"], data["proxies"][0]["proxy_key"])
        self.assertEqual(data["proxies"][0]["username"], "user-session-ab12")

    def test_payload_dedupes_proxies_and_skips_incomplete(self):
        from sub2api_export import build_sub2api_payload
        at = self._jwt()
        proxy = "http://user-session-ab12:pass@gw.example.com:8000"
        accounts = [
            {"email": "u1@x.com", "access_token": at},
            {"email": "u2@x.com", "access_token": at},
            {"email": "no-token@x.com", "access_token": ""},
            {"access_token": at},
        ]
        bindings = {e: {"proxy": proxy, "session": "ab12"} for e in ("u1@x.com", "u2@x.com")}
        data = build_sub2api_payload(accounts, bindings)["data"]
        self.assertEqual(len(data["accounts"]), 2)
        self.assertEqual(len(data["proxies"]), 1)  # 同一代理只写一条
        self.assertTrue(all(a["proxy_key"] == data["proxies"][0]["proxy_key"] for a in data["accounts"]))

    def test_export_sub2api_writes_file(self):
        import shutil
        import tempfile
        from review import approve, enqueue_accounts, save_queue
        from sub2api_export import export_sub2api
        tmp = tempfile.mkdtemp()
        try:
            acc_file = os.path.join(tmp, "all_accounts.json")
            bind_file = os.path.join(tmp, "account_ip_map.json")
            out = os.path.join(tmp, "sub2api_import.json")
            queue_file = os.path.join(tmp, "review_queue.json")
            at = self._jwt(plan="team")
            account = {"email": "u1@x.com", "access_token": at,
                       "subscription": {"state": "verified", "plan": "team"}}
            with open(acc_file, "w", encoding="utf-8") as f:
                json.dump({"accounts": [account]}, f)
            with open(bind_file, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "accounts": {"u1@x.com": {
                    "proxy": "http://u-s:pass@gw:8000", "label": "http://u:***@gw:8000", "session": "s"}}}, f)
            # 人工核对通过后才允许导出
            q = enqueue_accounts([account])
            approve(q, "u1@x.com", "张三", "订阅已验证")
            save_queue(q, queue_file)
            path = export_sub2api(acc_file, bind_file, out, review_file=queue_file)
            self.assertEqual(path, out)
            with open(out, encoding="utf-8") as f:
                data = json.load(f)["data"]
            self.assertEqual(len(data["accounts"]), 1)
            self.assertEqual(data["accounts"][0]["credentials"]["plan_type"], "team")
            self.assertEqual(data["accounts"][0]["extra"]["abc_reviewed_by"], "张三")
            self.assertEqual(data["proxies"][0]["host"], "gw")
            self.assertEqual(data["proxies"][0]["port"], 8000)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_plan_fallback_from_jwt(self):
        from sub2api_export import plan_from_access_token, expires_at_from_access_token
        at = self._jwt(plan="plus", exp=4102444800)
        self.assertEqual(plan_from_access_token(at), "plus")
        self.assertTrue(expires_at_from_access_token(at).startswith("2100-"))
        self.assertEqual(plan_from_access_token("not-a-jwt"), "")



class TestReviewQueue(unittest.TestCase):
    """真人核对门禁：入队 / approve / reject / 只导出通过审核的账号"""

    def _jwt(self, plan="plus", account_id="acc_1", exp=4102444800):
        import jwt
        return jwt.encode(
            {
                "exp": exp,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": plan,
                    "chatgpt_account_id": account_id,
                },
            },
            "secret",
            algorithm="HS256",
        )

    def test_enqueue_is_idempotent_and_preserves_decisions(self):
        from review import (STATUS_APPROVED, STATUS_PENDING, approve, enqueue_accounts,
                            summary)
        accounts = [
            {"email": "A@X.com", "subscription": {"plan": "plus"}, "subscription_state": "verified"},
            {"email": "b@x.com"},
            {"email": ""},          # 无邮箱忽略
            "not-a-dict",
        ]
        q = enqueue_accounts(accounts)
        self.assertEqual(summary(q)["pending"], 2)
        self.assertIn("a@x.com", q["accounts"])          # email 归一化成小写
        self.assertEqual(q["accounts"]["a@x.com"]["status"], STATUS_PENDING)
        self.assertEqual(q["accounts"]["a@x.com"]["plan"], "plus")
        self.assertEqual(q["accounts"]["a@x.com"]["subscription_state"], "verified")
        approve(q, "a@x.com", "张三")
        # 再次同步：不覆盖已有审核结论，只刷新快照
        q = enqueue_accounts([{"email": "a@x.com", "subscription": {"plan": "team"}}], q)
        self.assertEqual(q["accounts"]["a@x.com"]["status"], STATUS_APPROVED)
        self.assertEqual(q["accounts"]["a@x.com"]["reviewer"], "张三")
        self.assertEqual(q["accounts"]["a@x.com"]["plan"], "team")
        self.assertEqual(summary(q)["pending"], 1)

    def test_decide_requires_reviewer_and_known_account(self):
        from review import approve, enqueue_accounts, reject
        q = enqueue_accounts([{"email": "a@x.com"}])
        with self.assertRaises(ValueError):
            approve(q, "a@x.com", "   ")
        with self.assertRaises(KeyError):
            approve(q, "missing@x.com", "张三")
        with self.assertRaises(ValueError):
            from review import decide
            decide(q, "a@x.com", "pending", "张三")
        entry = reject(q, "a@x.com", "李四", "邮箱可疑")
        self.assertEqual(entry["status"], "rejected")
        self.assertEqual(entry["reviewer"], "李四")
        self.assertTrue(entry["reviewed_at"].endswith("Z"))
        self.assertEqual(entry["note"], "邮箱可疑")

    def test_save_and_load_roundtrip(self):
        import shutil
        import tempfile
        from review import approve, enqueue_accounts, load_queue, save_queue, summary
        tmp = tempfile.mkdtemp()
        try:
            queue_file = os.path.join(tmp, "review_queue.json")
            q = enqueue_accounts([{"email": "a@x.com"}, {"email": "b@x.com"}])
            approve(q, "a@x.com", "张三")
            save_queue(q, queue_file)
            reloaded = load_queue(queue_file)
            self.assertEqual(summary(reloaded)["approved"], 1)
            self.assertEqual(summary(reloaded)["pending"], 1)
            self.assertEqual(reloaded["accounts"]["a@x.com"]["reviewer"], "张三")
            self.assertIsNone(reloaded["accounts"]["b@x.com"]["reviewed_at"])
            # 不存在的队列文件 → 空队列，不抛异常
            self.assertEqual(summary(load_queue(os.path.join(tmp, "nope.json")))["total"], 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_export_only_approved_accounts(self):
        import shutil
        import tempfile
        from review import approve, enqueue_accounts, reject, save_queue
        from sub2api_export import export_sub2api
        tmp = tempfile.mkdtemp()
        try:
            at = self._jwt()
            accounts = [
                {"email": "ok@x.com", "access_token": at},
                {"email": "pending@x.com", "access_token": at},
                {"email": "bad@x.com", "access_token": at},
            ]
            acc_file = os.path.join(tmp, "all_accounts.json")
            bind_file = os.path.join(tmp, "account_ip_map.json")
            queue_file = os.path.join(tmp, "review_queue.json")
            out = os.path.join(tmp, "sub2api_import.json")
            with open(acc_file, "w", encoding="utf-8") as f:
                json.dump({"accounts": accounts}, f)
            with open(bind_file, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "accounts": {}}, f)
            q = enqueue_accounts(accounts)
            approve(q, "ok@x.com", "张三")
            reject(q, "bad@x.com", "张三", "订阅未生效")
            save_queue(q, queue_file)
            export_sub2api(acc_file, bind_file, out, review_file=queue_file)
            with open(out, encoding="utf-8") as f:
                data = json.load(f)["data"]
            self.assertEqual([a["name"] for a in data["accounts"]], ["ok@x.com"])
            # 显式关闭门禁时导出全部
            export_sub2api(acc_file, bind_file, out, review_file=queue_file, only_approved=False)
            with open(out, encoding="utf-8") as f:
                data_all = json.load(f)["data"]
            self.assertEqual(len(data_all["accounts"]), 3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

class TestProxyPool(unittest.TestCase):
    """住宅 IP 池：每 IP 账号上限 + 自动切换 + 持久化"""

    def _pool(self, tmp, **kw):
        from config import ProxyPoolConfig
        from proxy_pool import ProxyPool
        kw.setdefault("proxies", [
            "http://u:p@gw1.example.com:8000",
            "http://u:p@gw2.example.com:8000",
        ])
        kw.setdefault("file", "")
        kw.setdefault("max_accounts_per_ip", 5)
        cfg = ProxyPoolConfig(enabled=True, state_file=os.path.join(tmp, "usage.json"), **kw)
        return ProxyPool(cfg)

    def test_parse_proxy_line_variants(self):
        from proxy_pool import _parse_proxy_line
        self.assertIsNone(_parse_proxy_line("# comment"))
        self.assertIsNone(_parse_proxy_line("   "))
        self.assertEqual(_parse_proxy_line("http://u:p@h:1"), ("http://u:p@h:1", None))
        self.assertEqual(_parse_proxy_line("u:p@h:1 | 3"), ("http://u:p@h:1", 3))
        self.assertEqual(_parse_proxy_line("http://u:p@h:1 | 2  # note"), ("http://u:p@h:1", 2))
        self.assertEqual(_parse_proxy_line("socks5://u:p@h:1"), ("socks5://u:p@h:1", None))

    def test_load_from_file_with_cap_and_dedupe(self):
        import shutil
        import tempfile
        from config import ProxyPoolConfig
        from proxy_pool import ProxyPool
        tmp = tempfile.mkdtemp()
        try:
            f = os.path.join(tmp, "proxies.txt")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("# header\n")
                fh.write("http://u:p@h1:1\n")
                fh.write("http://u:p@h2:1 | 2\n")
                fh.write("http://u:p@h1:1\n")  # 重复
                fh.write("\n")
            cfg = ProxyPoolConfig(enabled=True, file=f, max_accounts_per_ip=5,
                                  state_file=os.path.join(tmp, "u.json"))
            pool = ProxyPool(cfg)
            self.assertEqual(len(pool.entries), 2)
            self.assertEqual(pool.entries[0].max_accounts, 5)
            self.assertEqual(pool.entries[1].max_accounts, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_rotation_switches_after_cap(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp)
            hosts = [pool.acquire().label for _ in range(5)]
            self.assertTrue(all("gw1.example.com" in h for h in hosts))
            lease6 = pool.acquire()
            self.assertIn("gw2.example.com", lease6.label)
            self.assertEqual(lease6.ordinal, 1)
            for _ in range(4):
                self.assertIn("gw2.example.com", pool.acquire().label)
            # 两个 IP 都满 → None
            self.assertIsNone(pool.acquire())
            st = pool.stats()
            self.assertEqual(st.total_used, 10)
            self.assertEqual(st.available_ips, 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_persistence_across_instances(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp)
            for _ in range(4):
                pool.acquire()
            # 新实例（模拟进程重启）继续累计，不超用
            pool2 = self._pool(tmp)
            lease = pool2.acquire()
            self.assertIn("gw1.example.com", lease.label)
            self.assertEqual(lease.ordinal, 5)
            self.assertIn("gw2.example.com", pool2.acquire().label)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_reset_on_exhausted(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, proxies=["http://u:p@gw1:1"], max_accounts_per_ip=2,
                              reset_on_exhausted=True)
            self.assertIsNotNone(pool.acquire())
            self.assertIsNotNone(pool.acquire())
            lease = pool.acquire()  # 用满后重置再分配
            self.assertIsNotNone(lease)
            self.assertEqual(lease.ordinal, 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_refund_returns_slot(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, proxies=["http://u:p@gw1:1"], max_accounts_per_ip=2)
            l1 = pool.acquire()
            l2 = pool.acquire()
            self.assertIsNone(pool.acquire())
            pool.refund(l2)
            l3 = pool.acquire()
            self.assertEqual(l3.ordinal, 2)
            self.assertEqual(pool.stats().total_used, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_report_counts_success_fail(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, proxies=["http://u:p@gw1:1"], max_accounts_per_ip=3)
            l1 = pool.acquire()
            pool.report(l1, success=True)
            l2 = pool.acquire()
            pool.report(l2, success=False)
            d = pool.stats().detail[0]
            self.assertEqual(d["success"], 1)
            self.assertEqual(d["fail"], 1)
            self.assertEqual(d["used"], 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_session_template_and_mask(self):
        from proxy_pool import apply_session, mask_proxy
        url = "http://user:pass@gw.example.com:8000"
        out = apply_session(url, "ab12cd34", "{username}-session-{session}-{ttl}", 30)
        self.assertEqual(out, "http://user-session-ab12cd34-30:pass@gw.example.com:8000")
        # 无模板 / 无用户名时保持原样
        self.assertEqual(apply_session(url, "s", "", 0), url)
        self.assertEqual(apply_session("http://gw:8000", "s", "{username}-{session}", 0), "http://gw:8000")
        # 模板写错不抛异常
        self.assertEqual(apply_session(url, "s", "{bad}", 0), url)
        # 脱敏
        self.assertEqual(mask_proxy(url), "http://user:***@gw.example.com:8000")
        self.assertEqual(mask_proxy("http://gw:8000"), "http://gw:8000")

    def test_lease_uses_session_and_keeps_url_stable(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            pool = self._pool(tmp, proxies=["http://user:pass@gw1:8000"], max_accounts_per_ip=5,
                              session_username_template="{username}-session-{session}")
            lease = pool.acquire(account_id="a@b.com")
            self.assertIn("-session-", lease.url)
            self.assertTrue(lease.url.startswith("http://user-session-"))
            self.assertNotIn(":pass@", lease.label)  # 日志/标签脱敏
            # 同一个 account_id 得到同一个 session（= 同一出口 IP）
            lease2 = pool.acquire(account_id="a@b.com")
            self.assertEqual(lease.session, lease2.session)
            # 不同账号换 session
            lease3 = pool.acquire(account_id="c@d.com")
            self.assertNotEqual(lease.session, lease3.session)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_from_config_disabled_and_empty(self):
        import shutil
        import tempfile
        from config import Config
        from proxy_pool import ProxyPool
        tmp = tempfile.mkdtemp()
        try:
            cfg = Config()
            cfg.proxy_pool.state_file = os.path.join(tmp, "u.json")
            self.assertIsNone(ProxyPool.from_config(cfg))  # 默认未启用
            cfg.proxy_pool.enabled = True
            cfg.proxy_pool.file = ""
            self.assertIsNone(ProxyPool.from_config(cfg))  # 启用但无代理
            cfg.proxy_pool.proxies = ["http://u:p@gw1:1"]
            pool = ProxyPool.from_config(cfg)
            self.assertIsNotNone(pool)
            self.assertIsNotNone(pool.acquire())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_config_roundtrip_proxy_pool(self):
        import shutil
        import tempfile
        from config import Config
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "cfg.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({
                    "proxy_pool": {
                        "enabled": True,
                        "proxies": ["http://u:p@gw1:1"],
                        "max_accounts_per_ip": 4,
                        "session_username_template": "{username}-session-{session}",
                        "unknown_key_should_be_ignored": 1,
                    }
                }, f)
            cfg = Config.from_file(p)
            self.assertTrue(cfg.proxy_pool.enabled)
            self.assertEqual(cfg.proxy_pool.max_accounts_per_ip, 4)
            self.assertEqual(cfg.proxy_pool.proxies, ["http://u:p@gw1:1"])
            self.assertIn("proxy_pool", cfg.to_dict())
            self.assertEqual(cfg.to_dict()["proxy_pool"]["max_accounts_per_ip"], 4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestBrowserProxyAuth(unittest.TestCase):
    """带认证的住宅代理：--proxy-server 不能内嵌凭据，需要拆出 host:port + page.authenticate"""

    def test_proxy_endpoint_strips_credentials(self):
        from browser_payment import proxy_endpoint
        self.assertEqual(
            proxy_endpoint("http://res-user-session-ab12:pa%40ss@gw1.example.com:8000"),
            "http://gw1.example.com:8000",
        )
        self.assertEqual(proxy_endpoint("socks5://u:p@1.2.3.4:1080"), "socks5://1.2.3.4:1080")
        self.assertEqual(proxy_endpoint("gw1.example.com:8000"), "http://gw1.example.com:8000")
        self.assertEqual(proxy_endpoint(""), "")

    def test_proxy_credentials_parsed(self):
        from browser_payment import proxy_credentials
        self.assertEqual(
            proxy_credentials("http://res-user-session-ab12:pa%40ss@gw1.example.com:8000"),
            {"username": "res-user-session-ab12", "password": "pa@ss"},
        )
        # 只有用户名没有密码
        self.assertEqual(proxy_credentials("http://user@h:1"), {"username": "user", "password": ""})
        # 无凭据 / 空值 → None（不需要 page.authenticate）
        self.assertIsNone(proxy_credentials("http://h:1"))
        self.assertIsNone(proxy_credentials(""))
        self.assertIsNone(proxy_credentials(None))

    def test_authenticated_proxy_is_split_consistently(self):
        from browser_payment import proxy_credentials, proxy_endpoint
        url = "http://u-session-1234:pw@gw.example.com:8000"
        endpoint = proxy_endpoint(url)
        creds = proxy_credentials(url)
        self.assertNotIn("@", endpoint)
        self.assertNotIn("pw", endpoint)
        self.assertEqual(endpoint, "http://gw.example.com:8000")
        self.assertEqual(creds, {"username": "u-session-1234", "password": "pw"})


class TestPipelineGlue(unittest.TestCase):
    """token 续期后重新导出 + 全链条模拟脚本可跑"""

    def _jwt(self, plan="plus", account_id="acc_1", exp=4102444800):
        import jwt
        return jwt.encode(
            {
                "exp": exp,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": plan,
                    "chatgpt_account_id": account_id,
                },
            },
            "secret-key-for-tests-at-least-32-bytes",
            algorithm="HS256",
        )

    def test_export_for_sub2api_after_token_refresh(self):
        import shutil
        import tempfile
        from review import approve, enqueue_accounts, reject, save_queue
        from token_manager import _export_for_sub2api
        tmp = tempfile.mkdtemp()
        try:
            at = self._jwt()
            accounts = [
                {"email": "ok@x.com", "access_token": at, "subscription": {"plan": "plus"}},
                {"email": "bad@x.com", "access_token": at},
            ]
            acc_file = os.path.join(tmp, "all_accounts.json")
            with open(acc_file, "w", encoding="utf-8") as f:
                json.dump({"accounts": accounts}, f)
            with open(os.path.join(tmp, "account_ip_map.json"), "w", encoding="utf-8") as f:
                json.dump({"version": 1, "accounts": {"ok@x.com": {
                    "proxy": "http://u-s:p@gw:8000", "label": "http://u:***@gw:8000", "session": "s"}}}, f)
            q = enqueue_accounts(accounts)
            approve(q, "ok@x.com", "张三")
            reject(q, "bad@x.com", "张三", "订阅未生效")
            save_queue(q, os.path.join(tmp, "review_queue.json"))

            out = _export_for_sub2api(acc_file)
            self.assertEqual(out, os.path.join(tmp, "sub2api_import.json"))
            with open(out, encoding="utf-8") as f:
                data = json.load(f)["data"]
            self.assertEqual([a["name"] for a in data["accounts"]], ["ok@x.com"])
            # 忽略核对队列时导出全部
            _export_for_sub2api(acc_file, include_unreviewed=True)
            with open(out, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)["data"]["accounts"]), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_simulate_pipeline_runs_python_side(self):
        import shutil
        import subprocess
        import sys
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "simulate_pipeline.py")
            proc = subprocess.run(
                [sys.executable, script, "--skip-go", "--out-dir", tmp],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=os.path.dirname(script),
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            report_path = os.path.join(tmp, "pipeline_report.json")
            self.assertTrue(os.path.exists(report_path))
            with open(report_path, encoding="utf-8") as f:
                report = json.load(f)
            self.assertTrue(report["ok"])
            self.assertEqual(len(report["steps"]), 4)
            self.assertTrue(all(s["ok"] for s in report["steps"]))
            self.assertTrue(os.path.exists(os.path.join(tmp, "pipeline_report.md")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "sub2api_import.json")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestReviewDisplayRows(unittest.TestCase):
    """UI「核对」页表格数据：只带核对字段、不含 token"""

    def test_display_rows_shape_and_labels(self):
        from review import (approve, display_rows, enqueue_accounts, reject)
        accounts = [
            {"email": "a@x.com", "access_token": "SECRET-A", "subscription": {"plan": "plus"},
             "subscription_state": "verified", "proxy_label": "http://u:***@gw:8000"},
            {"email": "b@x.com", "access_token": "SECRET-B"},
            {"email": "c@x.com", "access_token": "SECRET-C"},
        ]
        q = enqueue_accounts(accounts)
        approve(q, "a@x.com", "张三", "订阅已验证")
        reject(q, "b@x.com", "张三", "邮箱可疑")

        rows = display_rows(q)
        self.assertEqual([r["email"] for r in rows], ["a@x.com", "b@x.com", "c@x.com"])
        by_email = {r["email"]: r for r in rows}
        self.assertEqual(by_email["a@x.com"]["status"], "approved")
        self.assertEqual(by_email["a@x.com"]["status_label"], "✅ 通过")
        self.assertEqual(by_email["a@x.com"]["reviewer"], "张三")
        self.assertEqual(by_email["a@x.com"]["plan"], "plus")
        self.assertEqual(by_email["a@x.com"]["subscription_state"], "verified")
        self.assertEqual(by_email["a@x.com"]["proxy_label"], "http://u:***@gw:8000")
        self.assertEqual(by_email["b@x.com"]["status_label"], "❌ 拒绝")
        self.assertEqual(by_email["c@x.com"]["status"], "pending")
        self.assertEqual(by_email["c@x.com"]["status_label"], "⏳ 待核对")
        self.assertEqual(by_email["c@x.com"]["plan"], "-")
        # 展示行里不能带出 token
        for r in rows:
            self.assertNotIn("SECRET", json.dumps(r, ensure_ascii=False))

    def test_ui_exposes_review_tab(self):
        """Streamlit 界面里有「核对」页，且引用 review / sub2api_export 的入口"""
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.py"), encoding="utf-8").read()
        self.assertIn('st.tabs(["执行", "账号", "历史", "核对"])', src)
        self.assertIn("with tab_review:", src)
        self.assertIn("sync_from_accounts(", src)
        self.assertIn("export_sub2api(", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
