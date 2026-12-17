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


if __name__ == "__main__":
    unittest.main(verbosity=2)
