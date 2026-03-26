# ABCard - ChatGPT Auto-Registration & Payment System

Protocol-mode automation for creating ChatGPT accounts with Plus/Team subscription.

## Quick Start for AI Agents

```bash
cd /home/trap/dev/ABCard

# Create new account with Plus subscription
python3 main.py --config config.json

# Validate/refresh all tokens
python3 token_manager.py --refresh-all

# Payment only (existing account)
python3 main.py --config config.json --skip-register
```

## System Overview

| Component | Purpose |
|-----------|---------|
| `auth_flow.py` | 10-step OAuth registration (CSRF → OTP → session) |
| `payment_flow.py` | 5-step Stripe checkout (checkout → tokenize → confirm) |
| `token_manager.py` | Automatic JWT refresh, validation, persistence |
| `mail_provider.py` | CF Worker temp email integration |
| `http_client.py` | curl_cffi with TLS fingerprint simulation |

## Token Lifecycle

```
session_token (long-lived, 30+ days)
      │
      ▼
access_token (short-lived JWT, ~10 days)
      │
      ▼ refresh via /api/auth/session
[refreshed access_token]
```

**Auto-refresh**: `token_manager.py` handles this automatically.

## Configuration Required

**File**: `config.json`

Required fields:
- `mail.worker_domain`: CF Worker URL for temp email
- `mail.admin_token`: Admin password for email API
- `card.number/cvc/exp_month/exp_year`: Payment card
- `billing.name/address/country/postal_code`: Billing info
- `team_plan.plan_name`: `chatgptplusplan` or `chatgptteamplan`

## Known Issues & Fixes

### Issue: "Card declined" on first attempt
- **Cause**: Stripe rate limiting
- **Fix**: Retry payment flow

### Issue: "Invoice amount mismatch"
- **Cause**: Team plan different billing
- **Fix**: Use `chatgptplusplan` (Plus)

### Issue: TLS handshake failure
- **Cause**: Network blocked
- **Fix**: Set `proxy` in config.json

## Output Files

- `outputs/all_accounts.json`: Master credentials file
- `outputs/credentials_*.json`: Individual accounts
- `outputs/accounts.csv`: Summary CSV

## Token Refresh Workflow

```bash
# Before using accounts, always refresh tokens
python3 token_manager.py --refresh-all

# Output shows expiry for each account:
#   user@domain.com: expires in 857368s
```

## Batch Creation Pattern

```bash
# Create 10 accounts
for i in {1..10}; do
  python3 main.py --config config.json
  sleep 30  # Rate limit buffer
done

# Refresh all tokens after batch
python3 token_manager.py --refresh-all
```

## Skill Reference

Full documentation: `~/.agents/skills/abcard-chatgpt-registration/SKILL.md`

Load skill:
```
Use the abcard-chatgpt-registration skill for ChatGPT account automation
```

## Current Accounts (10 Active)

All accounts have:
- Plan: ChatGPT Plus with 1-month free trial
- Status: active_trial
- Next billing: April 26, 2026
- Card: Visa •••• 7059

Emails:
1. myfzb755o@trapmoney.dpdns.org
2. nlrsn2kki@trapmoney.dpdns.org
3. zztjx4nt@trapmoney.dpdns.org
4. mikrz84c@trapmoney.dpdns.org
5. pwbgx47aam@trapmoney.dpdns.org
6. ozhzk11w@trapmoney.dpdns.org
7. qlsxm37w@trapmoney.dpdns.org
8. xfdga1g@trapmoney.dpdns.org
9. scdwe42q@trapmoney.dpdns.org
10. eqfrr864scp@trapmoney.dpdns.org

## Dependencies

```bash
pip install curl_cffi PyJWT requests
```

## Security

- `outputs/` directory is gitignored
- Tokens stored in `all_accounts.json`
- Card info in `config.json`
- Session tokens valid 30+ days
