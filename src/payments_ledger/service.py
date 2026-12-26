"""Core double-entry accounting and idempotency service logic."""

from __future__ import annotations

import hashlib
import json
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from payments_ledger.models import Account, IdempotencyRecord, LedgerEntry, Transaction
from payments_ledger.schemas import (
    AccountCreate,
    AccountResponse,
    AuditResponse,
    JournalEntryRequest,
    LedgerEntryResponse,
    TransactionResponse,
    TransferRequest,
)


class LedgerError(Exception):
    status_code: int = 400


class AccountNotFoundError(LedgerError):
    status_code = 404


class AccountAlreadyExistsError(LedgerError):
    status_code = 409


class InsufficientFundsError(LedgerError):
    status_code = 400


class UnbalancedJournalError(LedgerError):
    status_code = 422


class InvalidTransferError(LedgerError):
    status_code = 422


class IdempotencyConflictError(LedgerError):
    status_code = 409


def format_cents(cents: int, currency: str = "USD") -> str:
    sign = "-" if cents < 0 else ""
    abs_cents = abs(cents)
    return f"{sign}{currency} {abs_cents // 100}.{abs_cents % 100:02d}"


def _canonical_hash(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_account_balance_cents(db: Session, account_id: str) -> int:
    total = db.execute(
        select(func.coalesce(func.sum(LedgerEntry.signed_amount_cents), 0)).where(
            LedgerEntry.account_id == account_id
        )
    ).scalar_one()
    return int(total)


def create_account(db: Session, payload: AccountCreate) -> AccountResponse:
    existing = db.execute(select(Account).where(Account.name == payload.name)).scalar_one_or_none()
    if existing is not None:
        raise AccountAlreadyExistsError(f"Account '{payload.name}' already exists.")

    account = Account(
        name=payload.name,
        currency=payload.currency.upper(),
        allow_overdraft=payload.allow_overdraft,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return _to_account_response(account, 0)


def get_account(db: Session, account_id: str) -> AccountResponse:
    account = db.get(Account, account_id)
    if account is None:
        raise AccountNotFoundError(f"Account '{account_id}' not found.")
    balance = get_account_balance_cents(db, account.id)
    return _to_account_response(account, balance)


def list_account_entries(db: Session, account_id: str) -> list[LedgerEntryResponse]:
    account = db.get(Account, account_id)
    if account is None:
        raise AccountNotFoundError(f"Account '{account_id}' not found.")
    entries = (
        db.execute(
            select(LedgerEntry)
            .where(LedgerEntry.account_id == account_id)
            .order_by(LedgerEntry.id.desc())
        )
        .scalars()
        .all()
    )
    return [_to_entry_response(e) for e in entries]


def get_transaction(db: Session, transaction_id: str) -> TransactionResponse:
    txn = db.get(Transaction, transaction_id)
    if txn is None:
        raise AccountNotFoundError(f"Transaction '{transaction_id}' not found.")
    return _to_transaction_response(txn, idempotent_replay=False)


def post_transfer(db: Session, idempotency_key: str, payload: TransferRequest) -> TransactionResponse:
    if payload.from_account_id == payload.to_account_id:
        raise InvalidTransferError("from_account_id and to_account_id must be different.")

    journal_req = JournalEntryRequest(
        description=payload.description or f"Transfer {payload.from_account_id} -> {payload.to_account_id}",
        entries=[
            {"account_id": payload.from_account_id, "direction": "DEBIT", "amount_cents": payload.amount_cents},
            {"account_id": payload.to_account_id, "direction": "CREDIT", "amount_cents": payload.amount_cents},
        ],
    )
    return post_journal_entry(db, idempotency_key=idempotency_key, payload=journal_req)


def post_journal_entry(
    db: Session,
    idempotency_key: str,
    payload: JournalEntryRequest,
) -> TransactionResponse:
    if not idempotency_key or not idempotency_key.strip():
        raise InvalidTransferError("Idempotency-Key header is required.")

    req_hash = _canonical_hash(payload.model_dump())

    # 1. Check idempotency record before mutating anything
    existing_idem = db.get(IdempotencyRecord, idempotency_key)
    if existing_idem is not None:
        if existing_idem.request_hash != req_hash:
            raise IdempotencyConflictError(
                f"Idempotency-Key '{idempotency_key}' was already used with a different request payload."
            )
        cached = json.loads(existing_idem.response_body)
        cached["idempotent_replay"] = True
        return TransactionResponse.model_validate(cached)

    # 2. Enforce double-entry balance invariant: sum(DEBIT) == sum(CREDIT)
    debit_total = sum(line.amount_cents for line in payload.entries if line.direction == "DEBIT")
    credit_total = sum(line.amount_cents for line in payload.entries if line.direction == "CREDIT")
    if debit_total != credit_total or debit_total <= 0:
        raise UnbalancedJournalError(
            f"Unbalanced journal entry: total debits ({debit_total}) != total credits ({credit_total})."
        )

    # 3. Lock involved accounts in deterministic order to avoid deadlocks on PostgreSQL
    account_ids = sorted({line.account_id for line in payload.entries})
    stmt = select(Account).where(Account.id.in_(account_ids)).order_by(Account.id)
    if db.bind is not None and db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    accounts = {acc.id: acc for acc in db.execute(stmt).scalars().all()}

    missing_ids = [aid for aid in account_ids if aid not in accounts]
    if missing_ids:
        raise AccountNotFoundError(f"Accounts not found: {missing_ids}")

    currencies = {acc.currency for acc in accounts.values()}
    if len(currencies) > 1:
        raise InvalidTransferError(f"Cross-currency journal entry not supported: {sorted(currencies)}")

    # 4. Enforce overdraft rules per account
    net_delta: dict[str, int] = {aid: 0 for aid in account_ids}
    for line in payload.entries:
        signed = -line.amount_cents if line.direction == "DEBIT" else line.amount_cents
        net_delta[line.account_id] += signed

    for aid, delta in net_delta.items():
        if delta < 0 and not accounts[aid].allow_overdraft:
            current_bal = get_account_balance_cents(db, aid)
            if current_bal + delta < 0:
                raise InsufficientFundsError(
                    f"Account '{accounts[aid].name}' has insufficient funds: "
                    f"balance={current_bal} cents, required={-delta} cents."
                )

    # 5. Persist transaction, balanced ledger entries, and idempotency record atomically
    txn = Transaction(
        idempotency_key=idempotency_key,
        description=payload.description,
        status="POSTED",
    )
    db.add(txn)
    db.flush()

    created_entries: list[LedgerEntry] = []
    for line in payload.entries:
        signed = -line.amount_cents if line.direction == "DEBIT" else line.amount_cents
        entry = LedgerEntry(
            transaction_id=txn.id,
            account_id=line.account_id,
            direction=line.direction,
            amount_cents=line.amount_cents,
            signed_amount_cents=signed,
        )
        db.add(entry)
        created_entries.append(entry)

    # Double-check zero-sum invariant before committing
    if sum(e.signed_amount_cents for e in created_entries) != 0:
        db.rollback()
        raise UnbalancedJournalError("Internal invariant violation: entries do not sum to zero.")

    db.flush()
    db.refresh(txn)
    response = _to_transaction_response(txn, idempotent_replay=False)

    idem_record = IdempotencyRecord(
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=response.model_dump_json(),
    )
    db.add(idem_record)
    db.commit()
    return response


def verify_ledger_integrity(db: Session) -> AuditResponse:
    global_sum = int(
        db.execute(select(func.coalesce(func.sum(LedgerEntry.signed_amount_cents), 0))).scalar_one()
    )
    total_txns = int(db.execute(select(func.count(Transaction.id))).scalar_one())
    total_entries = int(db.execute(select(func.count(LedgerEntry.id))).scalar_one())

    unbalanced_rows = db.execute(
        select(LedgerEntry.transaction_id)
        .group_by(LedgerEntry.transaction_id)
        .having(func.sum(LedgerEntry.signed_amount_cents) != 0)
    ).scalars().all()

    unbalanced = list(unbalanced_rows)
    return AuditResponse(
        balanced=(global_sum == 0 and len(unbalanced) == 0),
        global_signed_sum_cents=global_sum,
        unbalanced_transaction_ids=unbalanced,
        total_transactions=total_txns,
        total_entries=total_entries,
    )


def _to_account_response(account: Account, balance_cents: int) -> AccountResponse:
    return AccountResponse(
        id=account.id,
        name=account.name,
        currency=account.currency,
        allow_overdraft=account.allow_overdraft,
        balance_cents=balance_cents,
        balance_formatted=format_cents(balance_cents, account.currency),
        created_at=account.created_at,
    )


def _to_entry_response(entry: LedgerEntry) -> LedgerEntryResponse:
    return LedgerEntryResponse(
        id=entry.id,
        transaction_id=entry.transaction_id,
        account_id=entry.account_id,
        direction=entry.direction,  # type: ignore[arg-type]
        amount_cents=entry.amount_cents,
        signed_amount_cents=entry.signed_amount_cents,
        created_at=entry.created_at,
    )


def _to_transaction_response(txn: Transaction, idempotent_replay: bool) -> TransactionResponse:
    return TransactionResponse(
        id=txn.id,
        idempotency_key=txn.idempotency_key,
        description=txn.description,
        status=txn.status,
        created_at=txn.created_at,
        entries=[_to_entry_response(e) for e in txn.entries],
        idempotent_replay=idempotent_replay,
    )
