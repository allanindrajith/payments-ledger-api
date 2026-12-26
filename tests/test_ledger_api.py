"""End-to-end tests for the Double-Entry Payments Ledger API."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from payments_ledger.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "test_ledger.db"
    app = create_app(database_url=f"sqlite:///{db_file}")
    return TestClient(app)


def _create_account(client: TestClient, name: str, allow_overdraft: bool = False) -> dict:
    resp = client.post(
        "/accounts",
        json={"name": name, "currency": "USD", "allow_overdraft": allow_overdraft},
    )
    assert resp.status_code == 201
    return resp.json()


def test_double_entry_transfer_and_global_zero_sum(client: TestClient) -> None:
    treasury = _create_account(client, "treasury", allow_overdraft=True)
    alice = _create_account(client, "alice")
    bob = _create_account(client, "bob")

    # Fund alice $1,000.00 from treasury
    fund_resp = client.post(
        "/transfers",
        headers={"Idempotency-Key": "fund-alice-1"},
        json={
            "from_account_id": treasury["id"],
            "to_account_id": alice["id"],
            "amount_cents": 100_000,
            "description": "Initial deposit",
        },
    )
    assert fund_resp.status_code == 201

    # Alice pays Bob $250.00
    pay_resp = client.post(
        "/transfers",
        headers={"Idempotency-Key": "txn-4821"},
        json={
            "from_account_id": alice["id"],
            "to_account_id": bob["id"],
            "amount_cents": 25_000,
            "description": "TXN 4821 alice -> bob",
        },
    )
    assert pay_resp.status_code == 201
    txn = pay_resp.json()
    assert txn["idempotent_replay"] is False
    assert len(txn["entries"]) == 2
    assert sum(e["signed_amount_cents"] for e in txn["entries"]) == 0

    alice_state = client.get(f"/accounts/{alice['id']}").json()
    bob_state = client.get(f"/accounts/{bob['id']}").json()
    assert alice_state["balance_cents"] == 75_000
    assert bob_state["balance_cents"] == 25_000

    audit = client.get("/audit/integrity").json()
    assert audit["balanced"] is True
    assert audit["global_signed_sum_cents"] == 0
    assert audit["total_transactions"] == 2
    assert audit["total_entries"] == 4


def test_idempotency_replay_pays_once(client: TestClient) -> None:
    treasury = _create_account(client, "treasury", allow_overdraft=True)
    alice = _create_account(client, "alice")
    bob = _create_account(client, "bob")

    client.post(
        "/transfers",
        headers={"Idempotency-Key": "seed-alice"},
        json={"from_account_id": treasury["id"], "to_account_id": alice["id"], "amount_cents": 50_000},
    )

    payload = {
        "from_account_id": alice["id"],
        "to_account_id": bob["id"],
        "amount_cents": 25_000,
        "description": "Swipe to pay $250",
    }

    first = client.post("/transfers", headers={"Idempotency-Key": "key-7f3a"}, json=payload)
    second = client.post("/transfers", headers={"Idempotency-Key": "key-7f3a"}, json=payload)

    assert first.status_code == 201
    assert first.json()["idempotent_replay"] is False
    assert second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    assert second.json()["id"] == first.json()["id"]

    # Bob was paid ONCE, not twice
    assert client.get(f"/accounts/{bob['id']}").json()["balance_cents"] == 25_000
    assert client.get(f"/accounts/{alice['id']}").json()["balance_cents"] == 25_000


def test_idempotency_key_conflict_on_modified_payload(client: TestClient) -> None:
    treasury = _create_account(client, "treasury", allow_overdraft=True)
    alice = _create_account(client, "alice")
    bob = _create_account(client, "bob")

    client.post(
        "/transfers",
        headers={"Idempotency-Key": "seed-1"},
        json={"from_account_id": treasury["id"], "to_account_id": alice["id"], "amount_cents": 100_000},
    )

    first = client.post(
        "/transfers",
        headers={"Idempotency-Key": "reuse-key"},
        json={"from_account_id": alice["id"], "to_account_id": bob["id"], "amount_cents": 10_000},
    )
    assert first.status_code == 201

    conflict = client.post(
        "/transfers",
        headers={"Idempotency-Key": "reuse-key"},
        json={"from_account_id": alice["id"], "to_account_id": bob["id"], "amount_cents": 20_000},
    )
    assert conflict.status_code == 409


def test_insufficient_funds_rejected_atomically(client: TestClient) -> None:
    alice = _create_account(client, "alice")
    bob = _create_account(client, "bob")

    resp = client.post(
        "/transfers",
        headers={"Idempotency-Key": "overdraft-attempt"},
        json={"from_account_id": alice["id"], "to_account_id": bob["id"], "amount_cents": 5_000},
    )
    assert resp.status_code == 400
    assert client.get(f"/accounts/{bob['id']}").json()["balance_cents"] == 0
    assert client.get("/audit/integrity").json()["total_transactions"] == 0


def test_unbalanced_journal_entry_rejected(client: TestClient) -> None:
    treasury = _create_account(client, "treasury", allow_overdraft=True)
    alice = _create_account(client, "alice")

    resp = client.post(
        "/journal-entries",
        headers={"Idempotency-Key": "unbalanced-1"},
        json={
            "description": "Invalid unbalanced entry",
            "entries": [
                {"account_id": treasury["id"], "direction": "DEBIT", "amount_cents": 10_000},
                {"account_id": alice["id"], "direction": "CREDIT", "amount_cents": 9_900},
            ],
        },
    )
    assert resp.status_code == 422
    assert client.get("/audit/integrity").json()["balanced"] is True
