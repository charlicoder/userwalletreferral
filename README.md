# userwalletreferral

The platform's central **auth, wallet, game-transaction, transfer and referral** service
(Django 6.1 · Python 3.14 · DRF · PostgreSQL · Redis · Celery · Amazon SQS).

One account and one wallet for every game. Coins come in three tracked categories
(purchased, promotional, winnings), all spendable everywhere, with no expiry. Every coin movement
goes through an append-only double-entry ledger.

> **Status:** steps 1 and 2 of 4 done: design, models, admin, wallet ledger, auth, profile,
> transfers, referrals, game wallet API and coin purchases (Stripe, bKash). Next: SQS events
> with the outbox (step 3) and Terraform (step 4).
> See [docs/SPEC.md](docs/SPEC.md) for the requirements.

## Docs

| Doc | What |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | Requirements (revision 2) |
| [docs/architecture.md](docs/architecture.md) | Boundaries, flows, deployment, key decisions |
| [docs/data-model.md](docs/data-model.md) | Tables and ER diagram |
| [docs/ledger.md](docs/ledger.md) | Double-entry design, postings, guarantees |
| [docs/events.md](docs/events.md) | Event catalog, queues, outbox, consumers |
| [docs/api.md](docs/api.md) | Endpoint contract, error format, game HMAC auth |

## Layout

```
config/            settings (base/dev/test/prod), urls, celery
apps/core/         correlation IDs, error envelope, pagination, health; outbox + SQS (step 3)
apps/users/        AUTH
apps/coins/        COINS: wallet, ledger, packages, payments, games, transfers
apps/referrals/    REFERRAL
docker/            scripts/init-aws.sh: creates the SQS queues + DLQs and S3 bucket
terraform/         AWS infrastructure (step 4)
tests/
```

## Local development

Requirements: Docker, plus PostgreSQL 15+, Redis 7+ and AWS access (SQS, S3) that you provide
yourself. None of them are in compose; their settings are read from `.env`.

```bash
cp .env.example .env          # set database, Redis, AWS and other secrets
docker compose up --build     # api :8000, celery worker, celery beat
docker compose exec api python manage.py migrate
docker compose exec api python manage.py createsuperuser
```

- API docs: http://localhost:8000/users/api/v1/docs/
- Admin: http://localhost:8000/users/admin/
- Health: `/users/health/` (liveness), `/users/ready/` (DB + cache)

Without Docker (uses [uv](https://docs.astral.sh/uv/)):

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py runserver
uv run celery -A config worker -l info
```

## Tests and lint

```bash
uv run pytest            # needs DATABASE_URL pointing at a Postgres the user can create DBs on
uv run ruff check .
```

CI (GitHub Actions) runs lint, a migrations check and the tests against Postgres 17.
