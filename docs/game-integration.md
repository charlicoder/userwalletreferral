# Game integration guide

Games talk to this service **server to server** only. Never put a game key in a web page or
a mobile app: players' devices must never be able to change a balance.

## 1. Get credentials

A staff member registers the game in the admin (**Coins → Games**), sets its permissions, then
runs the action **Issue a new API key**. You receive a `key_id` (`gk_…`) and a `secret`.
The secret is shown once. Rotate with **Rotate API key** (the old key keeps working for 24
hours), or end all keys with **Revoke all API keys**.

| Permission | Allows |
|---|---|
| `balance` | read a player's balances |
| `deduct` | take coins (entry fee, ticket, in-game purchase) |
| `credit` | pay winnings and rewards |
| `reverse` | undo a deduct or credit |
| `promo_credit` | pay *promotional* coins (events); winnings need only `credit` |

## 2. Sign every request

Send these headers:

| Header | Value |
|---|---|
| `X-Game-Key` | your `key_id` |
| `X-Game-Timestamp` | current unix time in seconds (must be within 5 minutes of ours) |
| `X-Game-Nonce` | a new random string for every request (up to 64 characters) |
| `X-Game-Signature` | `hex(HMAC_SHA256(secret, METHOD + "\n" + PATH_WITH_QUERY + "\n" + TIMESTAMP + "\n" + NONCE + "\n" + SHA256_HEX(body)))` |

`PATH_WITH_QUERY` is exactly what you request, for example
`/users/api/v1/games/wallet/balance/?user_id=…`. For requests without a body, hash the empty
string. A nonce can be used once, so a captured request cannot be replayed.

```python
import hashlib, hmac, json, time, uuid
import requests

BASE = "https://api.example.com"
KEY_ID, SECRET = "gk_0123456789abcdef", "…your secret…"

def call(method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    ts, nonce = str(int(time.time())), uuid.uuid4().hex
    message = f"{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
    signature = hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()
    return requests.request(
        method, BASE + path, data=body, timeout=5,
        headers={"Content-Type": "application/json", "X-Game-Key": KEY_ID,
                 "X-Game-Timestamp": ts, "X-Game-Nonce": nonce, "X-Game-Signature": signature})
```

## 3. The calls

All paths are under `/users/api/v1/games/wallet/`. Amounts are whole coins.

### Balance: `GET balance/?user_id=<uuid>`
```json
{"user_id": "…", "purchased": 750, "promotional": 0, "winnings": 100, "total": 850,
 "wallet_status": "active"}
```

### Deduct: `POST deduct/`
```json
{"user_id": "…", "amount": 400, "game_reference": "match-88123-entry", "reason": "entry fee"}
```
Coins are taken following the admin spending order. `201` with the transaction:
```json
{"transaction_id": "…", "user_id": "…", "game_id": "…", "game_reference": "match-88123-entry",
 "type": "deduct", "amount": 400, "breakdown": {"promotional": 300, "winnings": 50, "purchased": 50},
 "balance_before": 1250, "balance_after": 850, "status": "completed", "original_id": null,
 "idempotency_key": "match-88123-entry", "correlation_id": "…", "timestamp": "…"}
```

### Credit: `POST credit/`
```json
{"user_id": "…", "amount": 800, "game_reference": "match-88123-win", "reason": "first place"}
```
Goes to the player's **winnings** balance. Add `"category": "promotional"` for event rewards
(needs `promo_credit`).

### Reverse: `POST reverse/`
```json
{"original_type": "deduct", "original_game_reference": "match-88123-entry", "reason": "match cancelled"}
```
Restores the coins to the balances they came from. Reversing a *credit* fails with
`insufficient_balance` if the player already spent those coins.

### List: `GET ../transactions/?user_id=&type=&game_reference=`
Your own game's transactions, newest first, cursor paginated.

## 4. Match flow

1. Match starts: `deduct` each player's entry fee (`<match>-entry-<player>`).
   If any deduct fails, `reverse` the ones that succeeded and cancel the match.
2. Match ends: `credit` the winner's prize (`<match>-win`). Losers need no call, because
   their stake was taken at the start.
3. Match cancelled: `reverse` every entry fee.

## 5. Safe retries

`game_reference` is your idempotency key, unique per game and per type (deduct, credit,
reverse). If a call times out, **repeat it with the same reference**: you get `200` and the
original result, and coins never move twice. The same reference with a different amount or
player returns `409 idempotency_conflict`. Use a *new* reference for a genuinely new
operation.

## 6. Errors

`{"error": {"code": "...", "message": "...", "details": {...}}, "correlation_id": "..."}`

| HTTP | `code` | Meaning |
|---|---|---|
| 400 | `insufficient_balance` | not enough coins (`details` has `available`, `needed`) |
| 400 | `validation_error` | bad input |
| 401 | `invalid_signature`, `stale_timestamp`, `replay_detected`, `key_revoked` | authentication |
| 403 | `permission_denied`, `game_suspended`, `wallet_frozen` | not allowed |
| 404 | `user_not_found`, `original_not_found` | unknown player or transaction |
| 409 | `idempotency_conflict` | reference reused with a different request |
| 429 | `throttled` | slow down |

Log the `correlation_id` and send it to us when you ask for help.
