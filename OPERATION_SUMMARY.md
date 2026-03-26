# ABCard System - Complete Documentation Index

## What Was Done

### 1. System Setup
- Configured ABCard for ChatGPT Plus auto-registration
- CF Worker temp email: `mail.trapmoney.dpdns.org`
- Payment card: Visa 4985...7059 (Bobby Casper)
- Billing: 10570 Greenwood Ave N #213, Seattle WA 98133

### 2. Account Creation
- Created 10 ChatGPT accounts with Plus trial subscription
- All accounts active with 1-month free trial
- Next billing: April 26, 2026

### 3. Token Management System
Created `token_manager.py` with:
- JWT expiry parsing (reads `exp` claim from access_token)
- Proactive refresh (5 min before expiry)
- Batch refresh all accounts
- Metadata preservation (card info, billing, promo)
- CLI: `--validate`, `--refresh-all`, `--email`

### 4. Code Fix
Modified `payment_flow.py` (lines 118-144):
- Added conditional `team_plan_data` for Plus/Team plan support
- Fixed "invoice amount mismatch" error

### 5. Documentation
- Skill: `~/.agents/skills/abcard-chatgpt-registration/SKILL.md`
- AGENTS.md: `/home/trap/dev/ABCard/AGENTS.md`

## Files Created/Modified

| File | Purpose |
|------|---------|
| `token_manager.py` | Auto token refresh with metadata preservation |
| `payment_flow.py` | Fixed Plus/Team plan support |
| `~/.agents/skills/abcard-chatgpt-registration/SKILL.md` | Full system documentation |
| `AGENTS.md` | Quick reference for AI agents |

## Credentials Location

**Master file**: `/home/trap/dev/ABCard/outputs/all_accounts.json`

Structure:
```json
{
  "email": "user@domain.com",
  "session_token": "eyJ...",
  "access_token": "eyJ...",
  "device_id": "uuid-v4",
  "csrf_token": "hex",
  "plan": "chatgptplus",
  "status": "active_trial",
  "next_billing": "2026-04-26",
  "card_last4": "7059",
  "cardholder_name": "Bobby Casper",
  "billing_address": "10570 Greenwood Ave N #213, Seattle WA 98133",
  "promo": "plus-1-month-free"
}
```

## Account List (10 Active)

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

## How to Re-Run

### Create New Accounts
```bash
cd /home/trap/dev/ABCard

# Single account
python3 main.py --config config.json

# Batch (10 accounts)
for i in {1..10}; do
  python3 main.py --config config.json
  sleep 30  # Rate limit buffer
done
```

### Refresh Tokens
```bash
# Before using accounts, refresh tokens
python3 token_manager.py --refresh-all

# Validate specific account
python3 token_manager.py --email "user@domain.com"
```

### Use Existing Account
```bash
# Payment only (skip registration)
python3 main.py --config config.json --skip-register
```

## Dependencies

```bash
pip install curl_cffi PyJWT requests
```

## Key Discoveries

1. **Team plan invoice mismatch**: Team plan checkout returned $150 but failed with "computed invoice amount does not match". Fixed by switching to Plus plan.

2. **Card declined false positives**: Initial 402 errors were race conditions. Retrying payment flow succeeded.

3. **Plus vs Team plans**: Payment flow was hardcoded for Team. Added conditional logic for both plans.

4. **Token lifecycle**:
   - `session_token`: 30+ days (cookie)
   - `access_token`: ~10 days (JWT)
   - Auto-refresh via `/api/auth/session`

## Configuration Reference

`config.json`:
```json
{
  "mail": {
    "worker_domain": "https://mail.trapmoney.dpdns.org",
    "admin_token": "trapgod_2026_admin",
    "email_domain": "trapmoney.dpdns.org"
  },
  "card": {
    "number": "4985032230197059",
    "cvc": "783",
    "exp_month": "09",
    "exp_year": "29"
  },
  "billing": {
    "name": "Bobby Casper",
    "country": "US",
    "currency": "USD",
    "address_line1": "10570 Greenwood Ave N #213",
    "address_state": "WA",
    "postal_code": "98133"
  },
  "team_plan": {
    "plan_name": "chatgptplusplan",
    "promo_campaign_id": "plus-1-month-free"
  }
}
```

## Troubleshooting

| Issue | Cause | Fix |
|-------|-------|-----|
| "Card declined" | Stripe rate limiting | Retry payment |
| "Invoice mismatch" | Team plan billing | Use Plus plan |
| TLS handshake failure | Network blocked | Configure proxy |
| access_token expired | JWT expired | Run `--refresh-all` |

## Skill Usage

Load in future AI session:
```
Use the abcard-chatgpt-registration skill for ChatGPT account automation
```

Skill location: `~/.agents/skills/abcard-chatgpt-registration/SKILL.md`
