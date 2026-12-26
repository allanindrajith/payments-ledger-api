"""Pydantic v2 request and response schemas for the Payments Ledger API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


class AccountCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    allow_overdraft: bool = Field(
        default=False,
        description="Set True for system treasury/funding accounts; False for customer wallets.",
    )


class AccountResponse(BaseModel):
    id: str
    name: str
    currency: str
    allow_overdraft: bool
    balance_cents: int
    balance_formatted: str
    created_at: datetime


class TransferRequest(BaseModel):
    from_account_id: str
    to_account_id: str
    amount_cents: int = Field(..., gt=0, description="Positive integer amount in minor currency units (cents).")
    description: str = Field(default="", max_length=255)


class JournalEntryLine(BaseModel):
    account_id: str
    direction: Literal["DEBIT", "CREDIT"]
    amount_cents: int = Field(..., gt=0)


class JournalEntryRequest(BaseModel):
    description: str = Field(default="", max_length=255)
    entries: list[JournalEntryLine] = Field(..., min_length=2)


class LedgerEntryResponse(BaseModel):
    id: int
    transaction_id: str
    account_id: str
    direction: Literal["DEBIT", "CREDIT"]
    amount_cents: int
    signed_amount_cents: int
    created_at: datetime


class TransactionResponse(BaseModel):
    id: str
    idempotency_key: str
    description: str
    status: str
    created_at: datetime
    entries: list[LedgerEntryResponse]
    idempotent_replay: bool = False


class AuditResponse(BaseModel):
    balanced: bool
    global_signed_sum_cents: int
    unbalanced_transaction_ids: list[str]
    total_transactions: int
    total_entries: int
