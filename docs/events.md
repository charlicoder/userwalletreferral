# Event catalog (v1)

## Envelope

```json
{
  "event_id": "8f0c…",              // = outbox row id; consumers dedupe on it
  "event_type": "wallet.balance.credited",
  "event_version": "1.0",
  "occurred_at": "2026-12-18T10:00:00Z",
  "producer": "coins",
  "aggregate_id": "<user uuid>",
  "correlation_id": "<request id>",
  "idempotency_key": "<business key>",
  "data": { }
}
```

Rules:
- `event_type` is `<area>.<entity>.<verb-past>`. A breaking change bumps the major version, and
  both versions are published during the migration.
- No PII in events: no emails, phone numbers, names or IPs. Consumers that need contact details
  (notifications) fetch them by `user_id` through an internal API.
- Coin amounts are integers. Breakdowns are `{"purchased": n, "promotional": n, "winnings": n}`.

## Queues

All queues are SQS **Standard** queues. Each has a DLQ with `maxReceiveCount = 5` and 14-day
retention on the DLQ. Ordering is not needed because every consumer is idempotent and
commutative. Payments use a 60 s visibility timeout and the other queues use 30 s.

| Queue | Events routed |
|---|---|
| `uwr-user-events` | `user.*` |
| `uwr-wallet-events` | `wallet.*` |
| `uwr-payment-events` | `payment.*` |
| `uwr-referral-events` | `referral.*`, plus `user.verified` and `payment.completed` (fan-out copy) |
| `uwr-game-events` | `game.*` |
| `uwr-notification-events` | Events the user should hear about: `user.registered`, `payment.completed`, `payment.failed`, `wallet.transfer.completed`, `referral.*.credited/earned` |

The outbox writes one row per (event, queue), so a fan-out is just multiple rows. SNS is not
needed for this.

## Events

| Event | Producer | `data` |
|---|---|---|
| `user.registered` | users | `user_id`, `signup_method` (`email`, `mobile`, `google`, `facebook`), `referral_code_used` (bool), `country` |
| `user.verified` | users | `user_id`, `channel` (`email`, `mobile`) |
| `user.login` | users | `user_id`, `method` |
| `user.profile.updated` | users | `user_id`, `fields` (names only) |
| `user.account.activated` / `.deactivated` | users | `user_id`, `reason` |
| `wallet.created` | coins | `user_id`, `balances` |
| `wallet.balance.credited` | coins | `user_id`, `transaction_id`, `kind`, `amount`, `breakdown`, `balances_after` |
| `wallet.balance.debited` | coins | same as credited |
| `wallet.transaction.completed` | coins | `transaction_id`, `kind`, `user_id`, `amount` |
| `wallet.transaction.reversed` | coins | `transaction_id`, `reverses_transaction_id`, `user_id`, `amount` |
| `wallet.transfer.completed` | coins | `transfer_id`, `sender_id`, `recipient_id`, `amount`, `breakdown` |
| `payment.initiated` | coins | `payment_id`, `user_id`, `package_id`, `gateway`, `amount`, `currency` |
| `payment.completed` | coins | the above plus `purchased_coins`, `bonus_coins`, `transaction_id` |
| `payment.failed` | coins | `payment_id`, `user_id`, `gateway`, `reason_code` |
| `payment.disputed` | coins | `payment_id`, `user_id`, `gateway` (admin review only; no clawback) |
| `referral.created` | referrals | `referrer_id`, `referred_id` |
| `referral.user.registered` | referrals | `referral_id`, `referrer_id`, `referred_id` |
| `referral.registration.reward.credited` | referrals | `referral_id`, `referrer_id`, `amount`, `transaction_id` |
| `referral.commission.earned` | referrals | `referral_id`, `referrer_id`, `payment_id`, `amount`, `basis_amount`, `percent` |
| `game.registered` | coins | `game_id`, `slug` |
| `game.transaction.initiated` | coins | `game_transaction_id`, `game_id`, `user_id`, `type`, `amount` (only emitted for operations that are not immediately final) |
| `game.coins.deducted` | coins | `game_transaction_id`, `game_id`, `game_reference`, `user_id`, `amount`, `breakdown` |
| `game.coins.credited` | coins | same as deducted |
| `game.transaction.reversed` | coins | `game_transaction_id`, `original_id`, `game_id`, `user_id`, `amount` |

## Consumers

| Consumer | Queue | Does |
|---|---|---|
| referral-rewards | referral | On `user.verified`: pay the registration bonus. On `payment.completed`: pay the commission. Idempotent through `ProcessedEvent` and unique reward rows |
| notifications | notification | SMS, email or push messages (provider pluggable) |
| game-activity | game | Per-game and per-user activity aggregates |
| analytics | wallet, payment | Daily totals for reporting |

Consumer loop: long-poll (20 s) → in one DB transaction, insert `ProcessedEvent` (skip if it
already exists) and do the work → delete the message. On error the message is left to become
visible again, and after 5 receives it moves to the DLQ. A CloudWatch alarm fires on DLQ depth > 0.

## Outbox publisher

Loop: `SELECT … WHERE status='pending' AND next_attempt_at <= now() ORDER BY created_at
LIMIT 100 FOR UPDATE SKIP LOCKED`, then `SendMessageBatch` per queue, then mark rows
`published`. Failed rows get exponential backoff (max 1 h). After 20 attempts a row is marked
`failed` and an alert fires. Published rows are purged after 7 days. Metrics: pending count,
oldest pending age, publish latency.
