# API contract (v1)

Base path: `/users/api/v1/`. JSON only. Live OpenAPI is at `/users/api/v1/docs/`.

## Conventions

- **Auth:** user endpoints use `Authorization: Bearer <access JWT>`. Game endpoints use HMAC
  (below). Webhooks use the gateway's own signature.
- **Idempotency:** every POST that moves coins or money needs an `Idempotency-Key` header
  (8–64 characters). Repeating a call returns the stored response. The same key with a different
  body returns `409`.
- **Correlation:** send `X-Correlation-ID` to trace a call. It is echoed back and generated if
  missing.
- **Success:** the resource or result object. **List:** `{"next": url|null, "previous": url|null,
  "results": [...]}` (cursor pagination).
- **Error:** `{"error": {"code", "message", "details"}, "correlation_id"}` with codes such as
  `validation_error`, `not_authenticated`, `permission_denied`, `not_found`,
  `insufficient_balance`, `wallet_frozen`, `transfer_below_minimum`,
  `transfer_limit_exceeded`, `idempotency_conflict`, `duplicate_reference`,
  `already_reversed`, `invalid_signature`, `throttled`.

## Endpoints

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `auth/register/` | public | `{email?, mobile?, password, referral_code?}`. Sends OTP or email code |
| POST | `auth/verify-otp/` | public | `{target, code, purpose}` → tokens on register |
| POST | `auth/resend-otp/` | public | throttled |
| POST | `auth/login/` | public | `{identifier, password}` → `{access, refresh}` |
| POST | `auth/social-login/` | public | `{provider: google|facebook, access_token|id_token}` |
| POST | `auth/refresh/` | public | rotates the refresh token |
| POST | `auth/logout/` | user | blacklists the refresh token |
| POST | `auth/password-reset/` | public | request a code |
| POST | `auth/password-reset/confirm/` | public | `{target, code, new_password}` |
| GET | `profile/` | user | |
| PATCH | `profile/update/` | user | changing email or mobile triggers re-verification |
| POST | `profile/avatar/` | user | multipart; JPEG/PNG/WebP up to 2 MB, re-encoded |
| GET | `wallet/` | user | `{purchased, promotional, winnings, total, status}` |
| GET | `wallet/transactions/` | user | filters: `kind`, `from`, `to` |
| POST | `wallet/transfer/` | user | `{recipient, amount, note?}`; `recipient` = user ID, mobile or referral code |
| GET | `wallet/transfers/` | user | sent and received |
| GET | `coins/packages/` | user | filtered by the user's country |
| POST | `coins/purchase/` | user | `{package_id, gateway}` → `{payment_id, reference, checkout}` |
| POST | `payments/verify/` | user | `{payment_id}`: server-side status check (e.g. after redirect) |
| POST | `payments/webhooks/{gateway}/` | gateway | signature-verified, deduplicated |
| GET | `referrals/` | user | summary: code, counts, coins earned |
| GET | `referrals/link/` | user | `{code, url}` |
| GET | `referrals/history/` | user | referred users (masked) and status |
| GET | `referrals/rewards/` | user | reward records |
| GET | `games/` | user | active games |
| GET | `games/wallet/balance/?user_id=` | game | |
| POST | `games/wallet/deduct/` | game | `{user_id, amount, game_reference, reason}` |
| POST | `games/wallet/credit/` | game | `{user_id, amount, game_reference, reason, category?: winnings|promotional}` |
| POST | `games/wallet/reverse/` | game | `{original_game_reference, original_type, reason}` |
| GET | `games/transactions/` | game | the calling game's own transactions |

## Implementation notes

- Game calls are documented in [game-integration.md](game-integration.md). `game_reference` is the
  idempotency key for game calls (no `Idempotency-Key` header needed).
- Buying coins: `POST coins/purchase/` returns a `checkout_url`. Coins are credited only after the
  provider confirms: by its webhook (`payments/webhooks/stripe/`), by bKash's return call
  (`payments/bkash/callback/`), by `POST payments/verify/`, or by the 10-minute reconciliation job.
  A repeated notification never credits twice.
- Add a payment provider: subclass `PaymentGateway` (`apps/coins/payments/base.py`) and list it in
  `PAYMENT_GATEWAYS`.
- Reconciliation: `python manage.py reconcile [payments|wallets|all]` (Celery beat runs it too).

## Game authentication (HMAC)

Headers:
```
X-Game-Key: <key_id>
X-Game-Timestamp: <unix seconds>
X-Game-Nonce: <uuid>
X-Game-Signature: hex(HMAC_SHA256(secret, METHOD\nPATH\nTIMESTAMP\nNONCE\nSHA256(body)))
Idempotency-Key: <unique per operation>
```
The request is rejected if the timestamp is more than 300 s off, the nonce was seen before
(Redis, 10-minute TTL), the key is revoked or expired, the game is suspended, or the game
lacks the permission. Signatures are compared in constant time.

### Example: deduct a Ludo entry fee

```http
POST /users/api/v1/games/wallet/deduct/
X-Game-Key: gk_ludo_01
X-Game-Timestamp: 1797588000
X-Game-Nonce: 2f1d…
X-Game-Signature: 9a7c…
Idempotency-Key: ludo-match-88123-entry-u42

{"user_id": "0b6e…", "amount": 400, "game_reference": "match-88123", "reason": "entry_fee"}
```
```json
{
  "transaction_id": "c7d1…",
  "game_reference": "match-88123",
  "type": "deduct",
  "amount": 400,
  "breakdown": {"promotional": 300, "winnings": 50, "purchased": 50},
  "balance_before": 1250,
  "balance_after": 850,
  "balances": {"purchased": 750, "promotional": 0, "winnings": 100},
  "status": "completed"
}
```
