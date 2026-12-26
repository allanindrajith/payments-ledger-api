# Payments Ledger API

> **Open-Source Project** — Released under the [MIT License](LICENSE). Contributions, issues, and pull requests are welcome.

Double-entry payments ledger backend built from scratch with **FastAPI**, **SQLAlchemy 2.0**, and **PostgreSQL** (with zero-config SQLite fallback for local development and testing).

## Core Guarantees

1. **Double-Entry Bookkeeping**: Every transaction posts balanced `DEBIT` and `CREDIT` ledger entries (`SUM(signed_amount_cents) == 0`). Account balances are derived directly from immutable ledger lines.
2. **Integer Minor Units**: All monetary amounts are stored as `BIGINT` cents — never floating-point numbers.
3. **Atomic Idempotency**: `POST /transfers` and `POST /journal-entries` require an `Idempotency-Key` header. Replaying the same key + payload returns the original transaction (`idempotent_replay: true`, paid once). Reusing a key with a modified payload returns `409 Conflict`.
4. **Overdraft & Concurrency Protection**: Non-treasury accounts reject overdrafts; PostgreSQL acquires deterministic row locks (`SELECT ... FOR UPDATE`).

## Quick Start (Local)

```bash
uv sync --extra dev
uv run pytest
uv run payments-ledger
```

## Run with PostgreSQL (Docker Compose)

```bash
docker compose up --build
```

## Example Flow

```bash
# 1. Create accounts
curl -X POST http://localhost:8000/accounts -H "Content-Type: application/json" \
  -d '{"name":"treasury","currency":"USD","allow_overdraft":true}'

curl -X POST http://localhost:8000/accounts -H "Content-Type: application/json" \
  -d '{"name":"alice","currency":"USD"}'

# 2. Post an idempotent transfer (send twice with the same Idempotency-Key -> paid once)
curl -X POST http://localhost:8000/transfers \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: key-7f3a" \
  -d '{"from_account_id":"<treasury_id>","to_account_id":"<alice_id>","amount_cents":25000,"description":"Deposit"}'

# 3. Verify global zero-sum ledger integrity
curl http://localhost:8000/audit/integrity
```

## Open Source & Contributing

This is an open-source project maintained by [Allan Indrajith](https://itsallan.me) (`hello@itsallan.me`). Feel free to fork, open issues, or submit pull requests under the [MIT License](LICENSE).
