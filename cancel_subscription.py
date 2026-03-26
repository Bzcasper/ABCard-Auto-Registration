"""
取消订阅 - 通过 Stripe Billing Portal 取消 ChatGPT Plus/Team 订阅

流程:
1. GET /backend-api/payments/customer_portal -> 获取 Stripe Portal URL
2. 用浏览器访问 Portal, 点击取消订阅
"""
import json
import logging
import time
import os
import subprocess
import random
import shutil
import urllib.request

from http_client import create_http_session

logger = logging.getLogger(__name__)


class SubscriptionCanceller:
    """取消 ChatGPT 订阅"""

    def __init__(self, session_token: str, access_token: str, device_id: str, proxy: str = None):
        self.session_token = session_token
        self.access_token = access_token
        self.device_id = device_id
        self.proxy = proxy
        self.session = create_http_session(proxy=proxy)
        self.session.cookies.set("__Secure-next-auth.session-token", session_token, domain=".chatgpt.com")
        if device_id:
            self.session.cookies.set("oai-did", device_id, domain=".chatgpt.com")

    def get_portal_url(self) -> str:
        """获取 Stripe Billing Portal URL"""
        logger.info("获取 Billing Portal URL...")
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }
        resp = self.session.get(
            "https://chatgpt.com/backend-api/payments/customer_portal",
            headers=headers,
            timeout=30,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"获取 Portal URL 失败: {resp.status_code} - {resp.text[:200]}")
        data = resp.json()
        portal_url = data.get("url", "")
        if not portal_url:
            raise RuntimeError(f"Portal URL 为空: {data}")
        logger.info(f"Portal URL: {portal_url[:80]}...")
        return portal_url

    def cancel_via_browser(self, headless: bool = False, timeout: int = 120) -> dict:
        """
        用浏览器自动取消订阅
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return {"success": False, "error": "playwright not installed"}

        portal_url = self.get_portal_url()
        logger.info(f"[Cancel] 打开浏览器取消订阅...")

        with sync_playwright() as p:
            chrome_path = self._find_chrome_binary()
            cdp_port = random.randint(9400, 9500)
            user_data_dir = f"/tmp/cdp-cancel-{cdp_port}"
            if os.path.exists(user_data_dir):
                shutil.rmtree(user_data_dir, ignore_errors=True)

            chrome_args = [
                chrome_path,
                f"--remote-debugging-port={cdp_port}",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--window-size=1366,900",
                f"--user-data-dir={user_data_dir}",
                "--use-gl=angle",
                "--use-angle=swiftshader-webgl",
            ]
            if self.proxy:
                chrome_args.append(f"--proxy-server={self.proxy}")
            if headless:
                chrome_args.append("--headless=new")
            chrome_args.append("about:blank")

            chrome_proc = subprocess.Popen(
                chrome_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            cdp_url = f"http://127.0.0.1:{cdp_port}"
            for _ in range(20):
                try:
                    urllib.request.urlopen(f"{cdp_url}/json/version", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)
            else:
                chrome_proc.terminate()
                return {"success": False, "error": "Chrome CDP not responding"}

            try:
                browser = p.chromium.connect_over_cdp(cdp_url)
                context = browser.contexts[0]
                page = context.new_page()
                page.set_default_timeout(timeout * 1000)

                logger.info(f"[Cancel] 导航到 Portal...")
                page.goto(portal_url, wait_until="networkidle", timeout=60000)
                time.sleep(5)

                os.makedirs("test_outputs", exist_ok=True)
                page.screenshot(path="test_outputs/cancel_portal.png", full_page=True)
                logger.info("[Cancel] 截图: test_outputs/cancel_portal.png")

                logger.info(f"[Cancel] 页面标题: {page.title()}")
                logger.info(f"[Cancel] 页面URL: {page.url}")

                all_buttons = page.query_selector_all("button, a, [role='button']")
                logger.info(f"[Cancel] 找到 {len(all_buttons)} 个可点击元素")
                for i, btn in enumerate(all_buttons[:20]):
                    try:
                        text = btn.inner_text().strip()[:50]
                        if text:
                            logger.info(f"[Cancel] 按钮 {i}: '{text}'")
                    except:
                        pass

                cancel_btn = None
                cancel_selectors = [
                    'button:has-text("Cancel subscription")',
                    'button:has-text("Cancel plan")',
                    'button:has-text("Cancel")',
                    'a:has-text("Cancel subscription")',
                    'a:has-text("Cancel plan")',
                    'a:has-text("Cancel")',
                    '[data-testid="cancel-subscription"]',
                    '[data-test="cancel-subscription"]',
                    'button[aria-label*="cancel" i]',
                    'a[aria-label*="cancel" i]',
                    'button[class*="cancel" i]',
                    'a[class*="cancel" i]',
                ]

                for sel in cancel_selectors:
                    try:
                        el = page.query_selector(sel)
                        if el and el.is_visible():
                            cancel_btn = el
                            logger.info(f"[Cancel] 找到取消按钮: {sel}")
                            break
                    except Exception:
                        pass

                if not cancel_btn:
                    for btn in all_buttons:
                        try:
                            text = btn.inner_text().strip().lower()
                            if "cancel" in text:
                                cancel_btn = btn
                                logger.info(f"[Cancel] 找到取消按钮 (fallback): {text}")
                                break
                        except Exception:
                            pass

                if not cancel_btn:
                    logger.warning("[Cancel] 未找到取消按钮, 可能已取消")
                    return {"success": False, "error": "未找到取消按钮"}

                cancel_btn.click()
                logger.info("[Cancel] 已点击取消按钮")
                time.sleep(3)

                page.screenshot(path="test_outputs/cancel_after_click.png", full_page=True)

                confirm_selectors = [
                    'button:has-text("Confirm")',
                    'button:has-text("Yes, cancel")',
                    'button:has-text("Cancel subscription")',
                    'button:has-text("确认")',
                    'button:has-text("是")',
                    '[data-testid="confirm-cancel"]',
                    'button:has-text("Yes")',
                    'button[type="submit"]',
                ]

                for sel in confirm_selectors:
                    try:
                        el = page.query_selector(sel)
                        if el and el.is_visible():
                            el.click()
                            logger.info(f"[Cancel] 确认取消: {sel}")
                            break
                    except Exception:
                        pass

                time.sleep(5)
                page.screenshot(path="test_outputs/cancel_result.png", full_page=True)

                page_content = page.content().lower()
                if any(kw in page_content for kw in ["cancelled", "canceled", "subscription ends", "已取消", "end on"]):
                    logger.info("[Cancel] 订阅已取消!")
                    return {"success": True, "portal_url": portal_url}

                return {"success": True, "portal_url": portal_url, "note": "已执行取消流程, 请检查邮箱确认"}

            except Exception as e:
                logger.error(f"[Cancel] 浏览器异常: {e}")
                return {"success": False, "error": str(e)}
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
                chrome_proc.terminate()
                try:
                    chrome_proc.wait(timeout=5)
                except Exception:
                    chrome_proc.kill()
                shutil.rmtree(user_data_dir, ignore_errors=True)

    @staticmethod
    def _find_chrome_binary() -> str:
        paths = [
            "/opt/google/chrome/chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
        ]
        for path in paths:
            if os.path.isfile(path):
                return path
        import glob
        pw_chromes = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"))
        if pw_chromes:
            return sorted(pw_chromes)[-1]
        raise FileNotFoundError("No Chrome/Chromium binary found")


def cancel_subscription(session_token: str, access_token: str, device_id: str, proxy: str = None, headless: bool = False) -> dict:
    canceller = SubscriptionCanceller(session_token, access_token, device_id, proxy)
    return canceller.cancel_via_browser(headless=headless)
