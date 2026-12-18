# Wallet ledger design

## Model

Double-entry. Every operation is one **JournalTransaction** with two or more **LedgerEntries**,
where total debits equal total credits. User accounts are liabilities (credit-normal): a
*credit* increases a user's coins and a *debit* decreases them.

Each user has three accounts: `purchased`, `promotional` and `winnings`. System accounts are the
other side of every movement:

| System account | Meaning |
|---|---|
| `system:payments:{gateway}` | Coins issued against real money |
| `system:promo:{source}` | Coins given away: welcome, package_bonus, referral, campaign, admin |
| `system:game:{game_id}` | Each game's pool: stakes in, prizes out (may go negative) |

## Postings

| Operation | Debit | Credit |
|---|---|---|
| Welcome bonus 300 | `system:promo:welcome` 300 | `user:promotional` 300 |
| Buy package B (2,500 + 300 bonus) | `system:payments:stripe` 2,500 · `system:promo:package_bonus` 300 | `user:purchased` 2,500 · `user:promotional` 300 |
| Game deduct 400 (policy promo → winnings → purchased; user has promo 300, winnings 50) | `user:promotional` 300 · `user:winnings` 50 · `user:purchased` 50 | `system:game:ludo` 400 |
| Game credit (win) 800 | `system:game:ludo` 800 | `user:winnings` 800 |
| Game reversal of the deduct above | `system:game:ludo` 400 | the same user accounts and amounts as the original (300 / 50 / 50) |
| Transfer 200 from A (A has promo 120, winnings 500) to B | `A:promotional` 120 · `A:winnings` 80 | `B:promotional` 120 · `B:winnings` 80 |
| Referral bonus 100 | `system:promo:referral` 100 | `referrer:promotional` 100 |
| Referral commission (10% of 1,000) | `system:promo:referral` 100 | `referrer:promotional` 100 |

All three categories spend the same way and never expire. The spending order only decides which
account a debit hits, so source tracking and reporting stay accurate.

## Guarantees and how they are enforced

| Guarantee | Enforcement |
|---|---|
| Balanced | Deferred constraint trigger on `ledger_entry`: at commit, Σdebit = Σcredit per transaction |
| Immutable | Triggers raise on `UPDATE` / `DELETE` of `journal_transaction` and `ledger_entry` (the app DB role also has no such grants in prod) |
| No negative user balance | `CHECK (balance >= 0)` on the wallet columns, plus a service-level check that returns `insufficient_balance` |
| No lost updates | `SELECT … FOR UPDATE` on wallet rows. Transfers lock both rows in ascending user-id order |
| No duplicates | Unique `(idempotency_scope, idempotency_key)`. A retry with the same key and same request returns the stored result. The same key with a different payload returns `409 idempotency_conflict` |
| One reversal max | Unique `reverses_id` |
| Payment credited once | Unique `payment.journal_transaction_id` and unique `(gateway, gateway_payment_id)`, with the payment row locked while it changes state |
| Cache = ledger | Nightly (and on-demand) reconciliation: Σentries per user account vs wallet columns. Any drift raises an alert and is reported, never auto-fixed |

## "Transaction status"

Ledger rows are only written once an operation has succeeded, so every journal transaction is
`posted`. In-flight states live elsewhere: payments in `Payment.status`, and game operations in
`GameTransaction.status`. A reversal is a new transaction linked by `reverses`, and the original
shows as *reversed* through that link without being modified.

## Admin adjustments

Staff can credit or debit any category through an admin action. It is posted against
`system:promo:admin`, needs a reason, and is audit-logged with the staff user ID.

## Service API (inside COINS)

```python
ledger.post(kind, legs=[Leg(account, direction, amount)], *, user, reference, idempotency,
            correlation_id, metadata) -> JournalTransaction
wallet.spend(user, amount, *, counter_account, kind, reference, idempotency) -> SpendResult
wallet.credit(user, category, amount, *, source_account, kind, reference, idempotency)
wallet.transfer(sender, recipient, amount, *, idempotency) -> Transfer
wallet.reverse(original_tx, *, reason, idempotency) -> JournalTransaction
```
Each runs in `transaction.atomic()` and writes its outbox events before commit.
