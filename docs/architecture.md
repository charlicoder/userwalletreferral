# Architecture

This service owns **identity, the coin wallet and referrals** for the whole platform. Games
(Lottery, Ludo, Chess, Racing, …) never hold balances: they call this service server-to-server.

## Principles

1. **PostgreSQL is the source of truth** for users, wallets, payments and the ledger. Every money
   operation is one short database transaction: lock, validate, write ledger, update cached
   balance, write outbox row, commit. The caller gets a definite yes/no immediately.
2. **SQS carries facts, not commands.** Events are written to an outbox table in the same
   transaction as the change, and a publisher sends them after commit. Consumers (referral
   rewards, notifications, analytics) are idempotent and can lag without affecting wallets.
3. **The ledger is append-only.** Mistakes are fixed with compensating transactions, never by
   editing rows. Postgres triggers enforce this.
4. **Idempotency everywhere.** Every write API takes a key. Retries return the original result.
5. **Stateless API, independently scaled workers.** API, outbox publisher, SQS consumers and
   Celery run from one image as separate ECS services.

## App boundaries

| App | Owns | May call |
|---|---|---|
| `apps.users` (AUTH) | User, Profile, verification, JWT, social login, OTP | – |
| `apps.coins` (COINS) | Wallet, ledger, spending policy, packages, payments, games, game transactions, transfers | `users` (read user) |
| `apps.referrals` (REFERRAL) | Codes, referrals, reward settings, reward records | `coins.services.ledger` (to post rewards) |
| `apps.core` | Correlation IDs, error envelope, pagination, outbox, SQS client | – |

Rules: apps talk through **service functions** (`apps/<app>/services/…`), never by writing each
other's tables. `users` does not import `coins` or `referrals`. It publishes `user.registered`
and `user.verified`, and the others react. Wallet creation and the welcome bonus are the one
synchronous exception (wallet created in the same transaction as the user, via a service call
wired in `coins`), so a new user can never be seen without a wallet.

## Request flow (game deduct, the hottest path)

```mermaid
sequenceDiagram
    participant G as Game server
    participant API as API Gateway → ALB → Django
    participant PG as PostgreSQL
    participant P as Outbox publisher
    participant Q as SQS
    G->>API: POST /games/wallet/deduct (HMAC signed, idempotency key)
    API->>API: verify signature, timestamp, nonce, permission
    API->>PG: BEGIN; SELECT wallet FOR UPDATE
    API->>PG: insert journal tx + entries, update balances, insert game tx + outbox row
    API->>PG: COMMIT
    API-->>G: 200 {balance_before, balance_after, breakdown}
    P->>PG: SELECT … FOR UPDATE SKIP LOCKED (pending outbox)
    P->>Q: SendMessageBatch
    P->>PG: mark published
```

## Deployment

```mermaid
flowchart LR
    C[Web / mobile clients] --> AG[Amazon API Gateway<br/>/users/*]
    GS[Game servers] --> AG
    AG -- VPC link --> ALB[Internal ALB]
    ALB --> API[ECS: api<br/>gunicorn, autoscaled]
    API --> PG[(External PostgreSQL)]
    API --> R[(Redis: cache, throttles, nonces)]
    PUB[ECS: outbox-publisher] --> PG
    PUB --> SQS[[SQS queues + DLQs]]
    SQS --> CON[ECS: consumers<br/>referral, notification, analytics]
    CON --> PG
    CEL[ECS: celery worker/beat<br/>reconciliation, cleanup] --> PG
    API --> S3[(S3 avatars)]
    API --> SM[Secrets Manager]
```

## Local development

`docker compose up` runs only the API. Celery worker and beat run on the host (`uv run celery …`). Postgres, Redis and AWS (SQS, S3) are
external and configured in `.env`. `docker/init-aws.sh` creates the queues, DLQs and bucket
in a dev AWS account (or any SQS/S3-compatible endpoint set in `AWS_ENDPOINT_URL`).

## Key technical decisions

| Decision | Choice | Why |
|---|---|---|
| Coin amounts | Integer (`BIGINT`) coins | No fractional coins; no float or rounding drift |
| Commission rounding | Round **down** to whole coins | Never over-pays; documented and configurable later |
| Balance reads for decisions | Cached columns on the locked wallet row | O(1) and consistent under the row lock; ledger sum checked by reconciliation |
| Concurrency | `SELECT … FOR UPDATE` on wallet rows, locked in ascending user-id order | Prevents lost updates and deadlocks (transfers lock two wallets) |
| Game auth | Per-game HMAC-SHA256 keys, timestamp ±300 s, nonce stored in Redis | Simple for game teams, replay-safe, rotatable |
| User auth | SimpleJWT, 15 min access / 14 day refresh, rotation + blacklist | Standard and revocable |
| OTP | Twilio Verify | Twilio stores and checks codes; we keep attempt counters and rate limits |
| Event transport | SQS Standard queues + idempotent consumers | Throughput. Ordering is not needed because consumers are commutative |
| Outbox publisher | Dedicated process using `SKIP LOCKED` | Several publishers can run in parallel safely |
| Django version | 6.1 on Python 3.14 | Latest stable release that supports 3.14 |
