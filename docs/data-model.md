# Data model and ER diagram

All primary keys are UUIDs unless noted. Coin amounts are `BIGINT` whole coins.
`created_at` exists on every table and is omitted below for brevity.

```mermaid
erDiagram
    USER ||--|| PROFILE : has
    USER ||--|| WALLET : owns
    USER ||--o{ VERIFICATION_ATTEMPT : verifies
    WALLET ||--|{ LEDGER_ACCOUNT : "3 accounts (purchased, promotional, winnings)"
    LEDGER_ACCOUNT ||--o{ LEDGER_ENTRY : posts
    JOURNAL_TRANSACTION ||--|{ LEDGER_ENTRY : "balanced set"
    JOURNAL_TRANSACTION |o--o| JOURNAL_TRANSACTION : reverses
    COIN_PACKAGE ||--o{ PAYMENT : purchased_as
    USER ||--o{ PAYMENT : pays
    PAYMENT |o--o| JOURNAL_TRANSACTION : credited_by
    GAME ||--|{ GAME_CREDENTIAL : authenticates
    GAME ||--|| LEDGER_ACCOUNT : "pool account"
    GAME ||--o{ GAME_TRANSACTION : records
    USER ||--o{ GAME_TRANSACTION : plays
    GAME_TRANSACTION ||--|| JOURNAL_TRANSACTION : posted_as
    USER ||--o{ TRANSFER : sends
    USER ||--o{ TRANSFER : receives
    TRANSFER ||--|| JOURNAL_TRANSACTION : posted_as
    USER ||--|| REFERRAL_CODE : owns
    USER ||--o{ REFERRAL : "refers (referrer)"
    USER |o--|| REFERRAL : "is referred"
    REFERRAL ||--o{ REFERRAL_REWARD : earns
    REFERRAL_REWARD ||--|| JOURNAL_TRANSACTION : posted_as
    OUTBOX_EVENT }o--|| JOURNAL_TRANSACTION : "written in same db tx"
```

## AUTH (`users`)

**User** (`AbstractBaseUser`): `id`, `email` (citext, unique where not null), `mobile` (E.164,
unique where not null), `password`, `is_email_verified`, `is_mobile_verified`, `is_active`
(false until verified; staff can deactivate), `is_staff`, `date_joined`, `last_login`.
Check: email or mobile must be present. Login by either identifier.

**Profile**: `user` (1:1), `first_name`, `last_name`, `date_of_birth`, `gender`, `country`
(ISO-3166), `whatsapp_number`, `telegram_handle`, `avatar` (S3 key), `updated_at`.

**VerificationAttempt**: `user`, `channel` (`sms`, `email`), `target`, `purpose` (`register`,
`login`, `password_reset`, `change_contact`), `attempts`, `max_attempts`, `expires_at`,
`status`. SMS codes are generated and checked by Twilio Verify. Email codes are stored hashed.

Social accounts use `social_django`'s `UserSocialAuth`. JWT refresh tokens use SimpleJWT's
blacklist tables.

## COINS (`coins`)

**Wallet**: `user` (1:1, PK), `purchased_balance`, `promotional_balance`, `winnings_balance`
(each `CHECK >= 0`), `status` (`active`, `frozen`), `version`, `updated_at`. This row is the
**lock target** for every operation on the user's money. The balances are a cache of the ledger.

**LedgerAccount**: `id` (bigint), `code` (unique, for example `user:{uuid}:winnings`,
`system:payments:stripe`, `system:promo:welcome`, `system:game:{game_id}`), `kind` (`user`,
`system`), `user` (nullable), `category` (`purchased`, `promotional`, `winnings`, null for system).

**JournalTransaction** (append-only): `id`, `kind` (`purchase`, `package_bonus`,
`welcome_bonus`, `referral_bonus`, `referral_commission`, `campaign`, `admin_credit`,
`admin_debit`, `game_debit`, `game_credit`, `game_reversal`, `transfer`), `status` (always
`posted`; see ledger.md), `user` (primary user, nullable), `reference_type`, `reference_id`,
`idempotency_scope` + `idempotency_key` (unique together), `request_hash`, `correlation_id`,
`reverses` (FK self, **unique**, so a transaction can be reversed at most once), `description`,
`metadata` (jsonb).

**LedgerEntry** (append-only): `id` (bigint), `transaction`, `account`, `direction` (`debit`,
`credit`), `amount` (`CHECK > 0`), `balance_after` (for user accounts), `coin_category`.
Index `(account_id, id)`.

**SpendingPolicy** (singleton, admin): `order` (for example
`["promotional","winnings","purchased"]`).

**CoinPackage** (admin): `id`, `name`, `price_amount` (decimal), `currency`, `purchased_coins`,
`bonus_coins`, `countries` (array, empty = all), `is_active`, `valid_from`, `valid_until`,
`sort_order`, `badge`.

**Payment**: `id`, `reference` (unique, ours), `user`, `package` (with a snapshot of price,
coins and bonus at purchase time), `gateway` (`stripe`, `bkash`), `gateway_payment_id`
(unique with gateway), `amount`, `currency`, `status` (`initiated` → `pending` → `succeeded`,
`failed`, `cancelled`, `disputed`), `journal_transaction` (nullable, unique), `raw_last_event`
(jsonb), `succeeded_at`.

**PaymentWebhookEvent**: `gateway`, `gateway_event_id` (unique with gateway), `payload`,
`processed_at`. Lets us drop duplicate webhooks before doing any work.

**Game**: `id`, `slug` (unique), `name`, `status` (`active`, `suspended`), `permissions` (array:
`balance`, `deduct`, `credit`, `reverse`, `promo_credit`), `config` (jsonb), `pool_account`.

**GameCredential**: `key_id` (public, unique), `game`, `secret_encrypted` (encrypted with the
Secrets Manager master key), `status` (`active`, `revoked`), `expires_at`, `last_used_at`. Two
active keys per game are allowed during rotation.

**GameTransaction**: `id`, `game`, `user`, `game_reference` (unique with `game` and `type`),
`type` (`deduct`, `credit`, `reverse`), `amount`, `breakdown` (jsonb per category),
`balance_before`, `balance_after`, `status`, `original` (for reversals), `journal_transaction`,
`idempotency_key`, `correlation_id`.

**TransferSettings** (singleton, admin): `enabled`, `min_amount`, `max_amount` (nullable),
`daily_limit` (nullable), `daily_count_limit` (nullable).

**Transfer**: `id`, `sender`, `recipient`, `amount`, `breakdown`, `journal_transaction`,
`idempotency_key` (unique with sender), `note`. Check: sender ≠ recipient.

## REFERRAL (`referrals`)

**ReferralCode**: `user` (1:1), `code` (unique, 8 chars, no ambiguous characters).

**Referral**: `referrer`, `referred` (unique), `status` (`registered`, `qualified`, `rejected`),
`registered_at`, `qualified_at`, `signup_ip`, `device_fingerprint`, `fraud_flags` (jsonb),
`review_status`.

**ReferralSettings** (singleton, admin): `is_active`, `registration_bonus` (100),
`commission_percent` (10.00), `commission_basis` (`purchased_coins` | `price_amount`),
`min_qualifying_purchase`, `max_commission_per_purchase`, `max_lifetime_commission_per_referral`,
`require_verification` (true).

**ReferralReward**: `referral`, `kind` (`registration`, `commission`), `payment` (nullable,
**unique with kind**, so each purchase pays out once), `amount`, `basis_amount`,
`percent_applied`, `journal_transaction`.

## Events (`core`)

**OutboxEvent**: `id` (= `event_id`), `event_type`, `event_version`, `queue`, `aggregate_id`,
`payload` (jsonb), `correlation_id`, `idempotency_key`, `status` (`pending`, `published`,
`failed`), `attempts`, `next_attempt_at`, `published_at`, `last_error`. Partial index on
`(next_attempt_at) WHERE status = 'pending'`.

**ProcessedEvent**: `consumer`, `event_id` (unique together), `processed_at`.
