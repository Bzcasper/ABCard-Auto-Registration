"""
Token Manager - Automatic token refresh and validation
Handles session_token and access_token lifecycle for ChatGPT accounts.

Token Hierarchy:
- session_token: Long-lived cookie token (stored in __Secure-next-auth.session-token)
- access_token: Short-lived JWT bearer token (stored in accessToken from /api/auth/session)
- csrf_token: Request-specific token (from /api/auth/csrf)

Refresh Flow:
1. If access_token expired → use session_token to GET /api/auth/session
2. If session_token expired → need full re-auth (OTP flow)
3. Always validate tokens before use

Usage:
    from token_manager import TokenManager
    
    tm = TokenManager()
    creds = tm.load_credentials("myfzb755o@trapmoney.dpdns.org")
    if tm.needs_refresh(creds):
        creds = tm.refresh_access_token(creds)
    # creds.access_token is now fresh
"""
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List
import jwt  # PyJWT for decoding JWTs

from http_client import create_http_session, DEFAULT_IMPERSONATE, user_agent_for

logger = logging.getLogger(__name__)

# Token expiry thresholds
ACCESS_TOKEN_EXPIRY_MARGIN = 300  # Refresh if expiring within 5 minutes
SESSION_TOKEN_MAX_AGE = 60 * 60 * 24 * 30  # ~30 days (OpenAI session max)


class TokenCredentials:
    """Represents a complete set of ChatGPT credentials."""
    
    def __init__(self, data: dict):
        self.email: str = data.get("email", "")
        self.session_token: str = data.get("session_token", "")
        self.access_token: str = data.get("access_token", "")
        self.device_id: str = data.get("device_id", "")
        self.csrf_token: str = data.get("csrf_token", "")
        self.plan: str = data.get("plan", "")
        self.status: str = data.get("status", "")
        self.next_billing: str = data.get("next_billing", "")
        # Preserve card/billing metadata
        self.card_last4: str = data.get("card_last4", "")
        self.cardholder_name: str = data.get("cardholder_name", "")
        self.billing_address: str = data.get("billing_address", "")
        self.promo: str = data.get("promo", "")
        
        # Parse JWT to get expiry
        self._access_token_exp: Optional[int] = None
        self._parse_access_token_expiry()
    
    def _parse_access_token_expiry(self):
        """Parse access_token JWT to extract expiry timestamp."""
        if not self.access_token:
            return
        try:
            # JWT is base64 encoded, decode without verifying signature
            # Just to read the 'exp' claim
            decoded = jwt.decode(self.access_token, options={"verify_signature": False})
            self._access_token_exp = decoded.get("exp")
        except Exception as e:
            logger.debug(f"Failed to parse access_token expiry: {e}")
    
    def access_token_expires_at(self) -> Optional[datetime]:
        """Get access_token expiry as datetime."""
        if not self._access_token_exp:
            return None
        return datetime.fromtimestamp(self._access_token_exp, tz=timezone.utc)
    
    def access_token_expires_in_seconds(self) -> Optional[int]:
        """Get seconds until access_token expires."""
        if not self._access_token_exp:
            return None
        return max(0, self._access_token_exp - int(time.time()))
    
    def is_access_token_expired(self) -> bool:
        """Check if access_token is expired or expiring soon."""
        seconds = self.access_token_expires_in_seconds()
        if seconds is None:
            return True  # Unknown expiry, assume expired
        return seconds < ACCESS_TOKEN_EXPIRY_MARGIN
    
    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        return {
            "email": self.email,
            "session_token": self.session_token,
            "access_token": self.access_token,
            "device_id": self.device_id,
            "csrf_token": self.csrf_token,
            "plan": self.plan,
            "status": self.status,
            "next_billing": self.next_billing,
            "card_last4": self.card_last4,
            "cardholder_name": self.cardholder_name,
            "billing_address": self.billing_address,
            "promo": self.promo,
        }


class TokenManager:
    """
    Manages ChatGPT account tokens with automatic refresh.
    
    Key Methods:
    - load_all_credentials(): Load all accounts from all_accounts.json
    - needs_refresh(creds): Check if access_token needs refresh
    - refresh_access_token(creds): Refresh access_token using session_token
    - validate_credentials(creds): Verify tokens work with ChatGPT API
    - save_credentials(creds): Persist updated credentials
    """
    
    def __init__(self, credentials_path: str = None):
        """
        Initialize TokenManager.
        
        Args:
            credentials_path: Path to all_accounts.json. 
                             Defaults to /home/trap/dev/ABCard/outputs/all_accounts.json
        """
        if credentials_path:
            self.credentials_path = Path(credentials_path)
        else:
            # 默认使用仓库内 outputs/all_accounts.json，可用 ABC_ACCOUNTS_FILE 覆盖
            env_path = os.environ.get("ABC_ACCOUNTS_FILE", "").strip()
            if env_path:
                self.credentials_path = Path(env_path)
            else:
                self.credentials_path = Path(__file__).resolve().parent / "outputs" / "all_accounts.json"
        
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_mtime: float = 0
    
    def _load_raw(self) -> dict:
        """Load raw JSON from disk, with caching."""
        if not self.credentials_path.exists():
            raise FileNotFoundError(f"Credentials file not found: {self.credentials_path}")
        
        # Check if file was modified since last cache
        mtime = self.credentials_path.stat().st_mtime
        if self._cache and self._cache_mtime == mtime:
            return self._cache
        
        with open(self.credentials_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # 兼容三种结构: {"accounts":[...]} / [...] / 单个扁平账号 dict
        if isinstance(data, list):
            data = {"accounts": [a for a in data if isinstance(a, dict)]}
        elif isinstance(data, dict) and "accounts" not in data:
            if "email" in data:
                data = {"accounts": [data]}
            else:
                data = {"accounts": []}
        elif isinstance(data, dict) and not isinstance(data.get("accounts"), list):
            data["accounts"] = []

        self._cache = data
        self._cache_mtime = mtime
        return data
    
    def load_all_credentials(self) -> List[TokenCredentials]:
        """Load all account credentials."""
        data = self._load_raw()
        accounts = data.get("accounts", [])
        return [TokenCredentials(acc) for acc in accounts]
    
    def load_credentials(self, email: str) -> Optional[TokenCredentials]:
        """Load credentials for a specific email."""
        creds_list = self.load_all_credentials()
        for creds in creds_list:
            if creds.email == email:
                return creds
        return None
    
    def needs_refresh(self, creds: TokenCredentials) -> bool:
        """
        Check if credentials need a token refresh.
        
        Returns True if:
        - access_token is missing
        - access_token is expired or expiring within margin
        """
        if not creds.access_token:
            logger.info(f"[{creds.email}] No access_token, needs refresh")
            return True
        
        if creds.is_access_token_expired():
            expires_in = creds.access_token_expires_in_seconds()
            logger.info(f"[{creds.email}] access_token expired or expiring soon ({expires_in}s)")
            return True
        
        return False
    
    def refresh_access_token(self, creds: TokenCredentials, proxy: str = None) -> TokenCredentials:
        """
        Refresh access_token using session_token.
        
        Flow:
        1. Set session_token cookie
        2. GET /api/auth/session
        3. Extract new access_token from response
        4. Update session_token if changed
        
        Args:
            creds: Existing credentials (must have session_token)
            proxy: Optional proxy for the request
            
        Returns:
            Updated TokenCredentials with fresh access_token
        """
        if not creds.session_token:
            raise ValueError(f"[{creds.email}] Cannot refresh without session_token")
        
        logger.info(f"[{creds.email}] Refreshing access_token...")
        if proxy is None:
            # 默认使用该账号绑定的住宅 IP（与注册时同一出口 IP）
            try:
                from proxy_pool import bound_proxy_for
                proxy = bound_proxy_for(creds.email)
                if proxy:
                    logger.info(f"[{creds.email}] 使用绑定的住宅 IP 刷新 token")
            except Exception:
                proxy = None
        
        session = create_http_session(proxy=proxy)
        
        # Set session_token cookie
        session.cookies.set(
            "__Secure-next-auth.session-token",
            creds.session_token,
            domain=".chatgpt.com",
        )
        
        # Set device_id cookie if available
        if creds.device_id:
            session.cookies.set("oai-did", creds.device_id, domain=".chatgpt.com")
        
        # Call /api/auth/session
        headers = {
            "Accept": "application/json",
            "Referer": "https://chatgpt.com/",
            "Origin": "https://chatgpt.com",
            "User-Agent": user_agent_for(DEFAULT_IMPERSONATE),
        }

        resp = session.get(
            "https://chatgpt.com/api/auth/session",
            headers=headers,
            timeout=30,
        )
        
        if resp.status_code != 200:
            raise RuntimeError(
                f"[{creds.email}] Failed to refresh access_token: HTTP {resp.status_code}"
            )
        
        data = resp.json()
        new_access_token = data.get("accessToken", "")
        new_session_token = session.cookies.get("__Secure-next-auth.session-token", "")
        
        if not new_access_token:
            raise RuntimeError(f"[{creds.email}] No accessToken in response")
        
        # Update credentials
        creds.access_token = new_access_token
        if new_session_token and new_session_token != creds.session_token:
            logger.info(f"[{creds.email}] session_token also updated")
            creds.session_token = new_session_token
        
        # Re-parse expiry
        creds._parse_access_token_expiry()
        
        logger.info(f"[{creds.email}] access_token refreshed, expires in {creds.access_token_expires_in_seconds()}s")
        return creds
    
    def validate_credentials(self, creds: TokenCredentials, proxy: str = None) -> bool:
        """
        Validate that credentials work with ChatGPT API.
        
        Tests:
        1. Can fetch /api/auth/session
        2. access_token is valid
        
        Returns:
            True if credentials are valid and working
        """
        if not creds.session_token and not creds.access_token:
            logger.warning(f"[{creds.email}] No tokens to validate")
            return False
        
        try:
            # Try to refresh, which also validates
            refreshed = self.refresh_access_token(creds, proxy=proxy)
            return bool(refreshed.access_token)
        except Exception as e:
            logger.error(f"[{creds.email}] Validation failed: {e}")
            return False
    
    def save_credentials(self, creds: TokenCredentials):
        """Save updated credentials back to all_accounts.json."""
        data = self._load_raw()
        
        # Find and update the account
        accounts = data.get("accounts", [])
        for i, acc in enumerate(accounts):
            if acc.get("email") == creds.email:
                accounts[i] = creds.to_dict()
                break
        
        # Update timestamp
        data["updated_at"] = datetime.now().isoformat()
        
        # Write back
        with open(self.credentials_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        
        # Invalidate cache
        self._cache = None
        logger.info(f"[{creds.email}] Credentials saved")
    
    def save_all_credentials(self, creds_list: List[TokenCredentials]):
        """Save all credentials back to all_accounts.json."""
        data = self._load_raw()
        
        # Update all accounts
        accounts = data.get("accounts", [])
        email_to_creds = {c.email: c.to_dict() for c in creds_list}
        
        for i, acc in enumerate(accounts):
            email = acc.get("email")
            if email in email_to_creds:
                accounts[i] = email_to_creds[email]
        
        # Update timestamp
        data["updated_at"] = datetime.now().isoformat()
        
        # Write back
        with open(self.credentials_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        
        # Invalidate cache
        self._cache = None
        logger.info(f"Saved {len(creds_list)} credentials")
    
    def refresh_all_if_needed(self, proxy: str = None) -> List[TokenCredentials]:
        """
        Refresh all credentials that need it.
        
        Returns:
            List of all credentials (refreshed where needed)
        """
        creds_list = self.load_all_credentials()
        updated = []
        
        for creds in creds_list:
            try:
                if self.needs_refresh(creds):
                    creds = self.refresh_access_token(creds, proxy=proxy)
                updated.append(creds)
            except Exception as e:
                logger.error(f"[{creds.email}] Refresh failed: {e}")
                # Keep original, mark as needing attention
                creds.status = "token_refresh_failed"
                updated.append(creds)
        
        # Save all updates
        self.save_all_credentials(updated)
        return updated
    
    def get_valid_accounts(self, proxy: str = None) -> List[TokenCredentials]:
        """
        Get all accounts with valid (refreshed) tokens.
        
        Returns:
            List of credentials ready for use
        """
        return self.refresh_all_if_needed(proxy=proxy)


def _export_for_sub2api(credentials_path, include_unreviewed: bool = False) -> str:
    """
    续期后重新导出 Sub2API 导入文件（放在 all_accounts.json 同目录）。
    默认只导出人工核对通过的账号；文件不存在时静默跳过，不打断 token 刷新结果。
    """
    import os
    from sub2api_export import export_sub2api

    out_dir = os.path.dirname(os.path.abspath(str(credentials_path))) or "outputs"
    path = export_sub2api(
        accounts_file=str(credentials_path),
        binding_file=os.path.join(out_dir, "account_ip_map.json"),
        out_file=os.path.join(out_dir, "sub2api_import.json"),
        review_file=os.path.join(out_dir, "review_queue.json"),
        only_approved=not include_unreviewed,
    )
    print(f"Sub2API 导入文件已刷新: {path}")
    return path


# CLI entry point
if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Manage ChatGPT account tokens")
    parser.add_argument("--refresh-all", action="store_true", help="Refresh all accounts")
    parser.add_argument("--validate", action="store_true", help="Validate all accounts")
    parser.add_argument("--email", type=str, help="Specific email to process")
    parser.add_argument("--proxy", type=str, help="Proxy URL")
    parser.add_argument("--export-sub2api", action="store_true",
                        help="刷新后重新导出 outputs/sub2api_import.json（只导出已核对通过的账号）")
    parser.add_argument("--include-unreviewed", action="store_true",
                        help="配合 --export-sub2api：忽略人工核对队列，导出全部账号")
    args = parser.parse_args()
    
    logging.basicConfig(level=logging.INFO)
    
    tm = TokenManager()
    
    if args.refresh_all:
        print("Refreshing all accounts...")
        creds_list = tm.refresh_all_if_needed(proxy=args.proxy)
        for c in creds_list:
            exp = c.access_token_expires_in_seconds()
            print(f"  {c.email}: expires in {exp}s" if exp else f"  {c.email}: EXPIRED")
    
    elif args.validate:
        print("Validating all accounts...")
        creds_list = tm.load_all_credentials()
        for c in creds_list:
            valid = tm.validate_credentials(c, proxy=args.proxy)
            print(f"  {c.email}: {'VALID' if valid else 'INVALID'}")
    
    elif args.email:
        creds = tm.load_credentials(args.email)
        if not creds:
            print(f"Account not found: {args.email}")
        elif tm.needs_refresh(creds):
            print(f"Refreshing {args.email}...")
            creds = tm.refresh_access_token(creds, proxy=args.proxy)
            tm.save_credentials(creds)
            print(f"Done. Expires in {creds.access_token_expires_in_seconds()}s")
        else:
            print(f"{args.email} OK, expires in {creds.access_token_expires_in_seconds()}s")
    
    else:
        print("No action specified. Use --refresh-all, --validate, or --email")

    # 续期后重新导出 Sub2API 导入文件（默认仍只导出人工核对通过的账号）
    if args.export_sub2api:
        _export_for_sub2api(tm.credentials_path, include_unreviewed=args.include_unreviewed)
