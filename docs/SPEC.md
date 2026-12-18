# Centralized Gaming Platform – User, Auth, Wallet, Game Transactions, Transfers & Referral Microservice

_Revision 2 (2026-12-18). Changes from revision 1: project lives in `playwithxyz/userwalletreferral` with its own GitHub repo; a third **winnings** coin category; **no refunds or chargebacks**; **user-to-user coin transfers** with an admin-set minimum; **no coin expiry**, and all coin categories are equal when spent._

## 1. Project overview

A multi-game platform where a user registers once, keeps one account and one shared wallet, buys virtual coins, and uses them in every game: Lottery (ticket purchases), Ludo, Chess, Racing, and future games.

- Coins are used to buy lottery tickets and to enter Ludo, Chess and other games.
- A **win** credits coins to the player; a **loss** debits the staked amount.
- Users can **transfer coins** to any other user, subject to an admin-configured minimum.
- Coins **never expire**.

Goal: a production-ready, secure, event-driven Django microservice that scales to millions of users.

## 2. Location and repository

- Local path: `playwithxyz/userwalletreferral/` (Django project root).
- GitHub: a new private repository `userwalletreferral` under the owner's account.

## 3. Technology stack

Python 3.14+, Django (latest stable release that supports 3.14), Django REST Framework, PostgreSQL (externally hosted), Redis, Celery, Amazon SQS, JWT (SimpleJWT), Google OAuth 2.0 and Facebook Login, Twilio (OTP), Stripe and bKash (pluggable gateway interface), Amazon S3, Docker and Docker Compose, AWS ECS Fargate, Amazon API Gateway, Terraform. Pin stable, production-compatible versions.

## 4. Architecture

Three Django apps with clear boundaries:

1. **AUTH**: registration, authentication, authorization, profiles.
2. **COINS**: wallet, three coin categories, immutable double-entry ledger, coin packages, payments, game transactions, user-to-user transfers.
3. **REFERRAL**: referral codes and links, tracking, configurable rewards.

Principles: SOLID and clean architecture without overengineering; versioned REST APIs; PostgreSQL is the source of truth for all wallet and payment state; SQS distributes **committed** events through a transactional outbox and never performs a synchronous wallet debit; every financial operation is idempotent; horizontally scalable API and workers.

## 5. AUTH application

### 5.1 Registration
- Register by mobile number (international, E.164) or email.
- Twilio OTP for mobile verification; email verification link or code.
- No duplicate accounts by verified email or mobile.
- Secure password hashing (Argon2).
- Account activation and deactivation.

### 5.2 Authentication
- Login with email + password, mobile + password, Google, or Facebook.
- JWT access and refresh tokens with rotation, blacklist-based revocation, and logout.
- Password reset and recovery.
- Rate limiting and brute-force protection (per IP and per identifier, with lockout).

### 5.3 Profile
First name, last name, date of birth, gender, country, email, mobile, WhatsApp number, Telegram username/ID, avatar (S3 in production, local storage in dev). Email and mobile verification status are tracked separately.

## 6. COINS application

### 6.1 Coin categories
Each wallet has three independently tracked balances:

| Category | Sources |
|---|---|
| **Purchased** | Verified coin-package payments (the package's base coins) |
| **Promotional** | Welcome bonus, referral bonus and commission, package bonus coins, campaigns, admin credits |
| **Winnings** | Coins credited by games for wins (Ludo, Chess, Racing, Lottery prizes, etc.) |

Rules:
- All three categories are **equal in use**: any coin can be spent on any game, ticket or transfer. No expiry.
- Categories exist for source tracking, auditing and reporting.
- When spending, coins are taken across categories in a fixed **spending order** configured in Django Admin (default: promotional → winnings → purchased). The ledger records exactly how much came from each category.
- No direct transfers between a user's own categories.

### 6.2 Wallet
- Created automatically on registration with a **300 promotional coin** welcome bonus (amount configurable in admin).
- APIs return each category balance and the total.
- Full transaction history.

| Category | Initial balance |
|---|---|
| Purchased | 0 |
| Promotional | 300 |
| Winnings | 0 |
| **Total** | **300** |

### 6.3 Immutable double-entry ledger
The ledger is the source of truth for balances.

- Accounts: per user, one account per category (`user:{id}:purchased`, `:promotional`, `:winnings`). System accounts: payment clearing (per gateway), promotional issuance, game pool (per game), transfer clearing.
- Every operation is one journal transaction with balanced entries (sum of debits = sum of credits), enforced by DB constraints and a deferred constraint or trigger check.
- Historical rows are never updated or deleted (DB-level protection). Corrections use compensating entries.
- Cached balances on the wallet row are updated in the same DB transaction with `SELECT … FOR UPDATE` row locks. A reconciliation job compares cached balances with ledger sums and alerts on drift.
- Idempotency keys (unique constraint per caller scope), correlation IDs, and reference IDs.
- Wallet balances cannot go negative (check constraint).

Each ledger transaction records: transaction ID, user ID, category (purchase, bonus, referral, game_debit, game_credit, game_reversal, transfer_out, transfer_in, admin_adjustment), type (credit/debit), coin category, amount, debit account, credit account, reference ID, related game/payment/referral/transfer ID, status, description, created timestamp, correlation ID, idempotency key.

### 6.4 Coin packages
Managed in Django Admin, no code changes needed: create, update, activate/deactivate, price and currency, purchased coin quantity, promotional bonus coins, availability by country/currency, promotional offers.

| Package | Price | Purchased | Bonus (promotional) |
|---|---|---|---|
| A | $10 | 1,000 | 100 |
| B | $20 | 2,500 | 300 |
| C | $50 | 7,000 | 1,000 |

### 6.5 Payments
- Stripe and bKash behind one gateway interface, so new providers plug in.
- Unique payment references; initiation, confirmation, cancellation, failure.
- Server-side verification plus signed webhooks; coins are credited only after verified success.
- Repeated webhooks never double-credit (idempotent on gateway payment ID).
- Payment reconciliation against gateway records.
- **No refunds or chargebacks.** Coin purchases are final. Refund and chargeback flows are out of scope. A disputed payment is logged and flagged for admin review, and the admin can freeze the account. Coins are never clawed back automatically.
- Payment events go to SQS.

### 6.6 User-to-user coin transfers
- An authenticated user can send coins to any other active user (by user ID, username, mobile or referral code).
- Admin settings: **minimum transfer amount** (required), plus optional maximum per transfer, daily limit, and enable/disable switch.
- The sender is debited following the spending order. The recipient is credited **in the same categories** the coins came from, so source tracking is preserved.
- Atomic, idempotent (client idempotency key), locks both wallets in a consistent order to avoid deadlocks.
- No self-transfers. Rate limited. Inactive or frozen accounts cannot send or receive.
- Events: `wallet.transfer.completed`.

## 7. Game Transaction API

Server-to-server only. Game clients never touch balances.

### 7.1 Game registration
Each game has a game ID, name, credentials (API key ID + secret), status, allowed permissions (balance, deduct, credit, reverse), and config. Requests are signed with HMAC (key ID, timestamp, nonce, body hash) and protected against replay. Credentials support rotation and revocation, are per game, and are never exposed to frontends. Activity and transaction logs are kept per game.

### 7.2 Endpoints
- **Balance**: per-category balances and the total.
- **Deduct** (entry fee, lottery ticket, stake, in-game purchase): validates the game, the user and the balance; deducts atomically by spending order; coins go to that game's pool account; requires a unique game transaction reference; duplicates return the original result.
- **Credit** (win or prize): credits the **winnings** category from the game's pool. Promotional events credited by a game go to **promotional** and need a separate permission.
- **Reverse**: references the original transaction, posts compensating entries back to the original categories, and can only happen once.
- **Transactions**: list a game's transactions.

Win/loss model: the stake is deducted when the match starts. On a loss nothing more happens. On a win the game credits the prize to winnings. A cancelled match is reversed.

### 7.3 Game transaction record
Transaction ID, user ID, game ID, game transaction reference, type, category breakdown, amount, balance before, balance after, status, idempotency key, correlation ID, timestamp.

## 8. REFERRAL application

### 8.1 Links
A unique code per user, a shareable link (`https://<domain>/register?ref=ABC123`), referral-based registration, the referrer linked to the referred user, and the referral date and status tracked.

### 8.2 Registration bonus
When a referred user **completes verification**, the referrer gets **100 promotional coins** (configurable). One reward per referred user. No self-referral. Fraud checks: same device or IP fingerprint, disposable emails, velocity limits, and admin review flags. Rewards are written to the ledger and sent as SQS events.

### 8.3 Purchase commission
On each verified purchase by a referred user, the referrer gets a **10%** commission (configurable) on the purchased coin quantity, credited as **promotional** coins. For example, B buys 1,000 coins and A receives 100 promotional coins.

Admin settings: commission %, registration bonus, calculation basis (default: purchased coins; pluggable strategy), eligibility rules, minimum qualifying purchase, maximum commission (per purchase or lifetime), campaign on/off.

Each purchase is processed exactly once. Commission records and reporting are kept, and commission events go to SQS. (No refunds, so there is no commission clawback.)

## 9. Event-driven architecture (SQS)

### 9.1 Events
- **Auth**: `user.registered`, `user.verified`, `user.login`, `user.profile.updated`, `user.account.activated`, `user.account.deactivated`
- **Wallet**: `wallet.created`, `wallet.balance.credited`, `wallet.balance.debited`, `wallet.transaction.completed`, `wallet.transaction.reversed`, `wallet.transfer.completed`
- **Payment**: `payment.initiated`, `payment.completed`, `payment.failed`, `payment.disputed`
- **Referral**: `referral.created`, `referral.user.registered`, `referral.registration.reward.credited`, `referral.commission.earned`
- **Game**: `game.registered`, `game.transaction.initiated`, `game.coins.deducted`, `game.coins.credited`, `game.transaction.reversed`

Event names and schemas are versioned.

### 9.2 Envelope
```json
{
  "event_id": "uuid",
  "event_type": "wallet.balance.credited",
  "event_version": "1.0",
  "occurred_at": "2026-12-18T10:00:00Z",
  "producer": "coins",
  "aggregate_id": "user_uuid",
  "correlation_id": "request_uuid",
  "idempotency_key": "unique_reference",
  "data": { "user_id": "user_uuid", "amount": 100, "coin_type": "winnings", "reference_id": "transaction_uuid" }
}
```
No sensitive personal data in events.

### 9.3 Transactional outbox
Business changes and outbox rows are written in the same DB transaction. A publisher worker (using `SKIP LOCKED`) sends pending rows to SQS with retry and backoff and tracks status. Consumers are idempotent (processed-event table). DLQs, visibility timeout and retry settings are configured. Queue depth, latency and failures are monitored.

### 9.4 Queues
`user-events`, `wallet-events`, `payment-events`, `referral-events`, `game-events`, `notification-events`, each with its own DLQ. Standard queues plus application-level idempotency. FIFO is used only where per-user ordering matters.

### 9.5 Consumers
Referral rewards, wallet background jobs, payment follow-up, notifications, game activity tracking, analytics. Each runs as an independently scalable worker.

## 10. API (DRF, versioned)

- **Auth**: `/users/api/v1/auth/{register,login,social-login,verify-otp,refresh,logout,password-reset}/`
- **Profile**: `/users/api/v1/profile/`, `/users/api/v1/profile/update/`
- **Wallet**: `/users/api/v1/wallet/`, `/users/api/v1/wallet/transactions/`, `/users/api/v1/wallet/transfer/`, `/users/api/v1/wallet/transfers/`
- **Coins**: `/users/api/v1/coins/packages/`, `/users/api/v1/coins/purchase/`, `/users/api/v1/payments/verify/`, `/users/api/v1/payments/webhooks/{gateway}/`
- **Games**: `/users/api/v1/games/`, `/users/api/v1/games/wallet/{balance,deduct,credit,reverse}/`, `/users/api/v1/games/transactions/`
- **Referral**: `/users/api/v1/referrals/{,link/,history/,rewards/}`

All endpoints use a consistent response envelope, standard error codes, cursor pagination, correct HTTP status codes, and OpenAPI/Swagger docs (drf-spectacular).

## 11. Security, performance, scale
Argon2 hashing; JWT rotation and revocation; OTP expiry and attempt limits; rate limiting; OWASP practices; webhook signature verification; HMAC game auth with replay protection; RBAC for admin; AWS Secrets Manager; audit logs; IAM-scoped SQS access; strict authorization on wallet, transfer and game operations. Indexed queries, Redis caching (never for balances used in decisions), connection pooling (pgbouncer-compatible), cursor pagination, stateless API, independently scaled workers, read replicas for reporting.

## 12. Docker and local development
Dockerfile (multi-stage, non-root), `docker-compose.yml` (Django, Celery worker and beat, outbox publisher, SQS consumers, LocalStack for SQS and S3; **no Postgres or Redis**, both external via `.env`), `.dockerignore`, `.env.example`. Postgres comes from env vars (external). Documented commands for migrations, superuser, dev server and workers.

## 13. AWS with Terraform
Client → API Gateway (`/users/*`) → VPC Link → internal ALB → ECS Fargate. ECS cluster, task definitions, separate services for API, outbox publisher, consumers and Celery; ECR; health checks; CPU/memory autoscaling with min/max tasks; rolling deploys; CloudWatch logs and alarms; SQS and DLQs; Secrets Manager; S3; least-privilege IAM; VPC with private subnets. **No RDS** unless requested.

```
terraform/
├── main.tf  variables.tf  outputs.tf  providers.tf  terraform.tfvars.example
└── modules/ networking/ api_gateway/ ecs/ ecr/ iam/ sqs/ autoscaling/ monitoring/ storage/
```

## 14. Testing
Pytest + pytest-django covering: registration, login, social login, OTP; wallet creation and welcome bonus; three-category separation and spending order; ledger balancing and immutability; concurrent debits, credits and transfers (no negative balances, no lost updates); game deduct, credit and reverse; duplicate prevention; transfers (minimum, limits, self-transfer, category preservation, deadlock-free locking); payments and webhook idempotency; referral bonus and commission settings; outbox reliability; SQS publish and consume (moto in unit tests, LocalStack for local integration); duplicate events; DLQ handling; authorization and security.

## 15. Deliverables
Source code; AUTH, COINS and REFERRAL apps; models and migrations; ledger; three-category wallet; transfers; Game Transaction API; Stripe and bKash; configurable referrals; outbox; SQS publishers and consumers; Docker; Terraform; OpenAPI; tests; README; ER, system architecture and event-flow diagrams; game integration guide with examples.

## 16. Instructions for the coding agent
Analyze first, design the schema and ledger before business logic, define the event catalog before SQS work, keep app boundaries clean, make every critical operation atomic, idempotent and concurrency-safe, write tests alongside code, avoid placeholders and TODOs in critical paths, avoid overengineering, build incrementally, and finish with a security, performance and scalability review.
