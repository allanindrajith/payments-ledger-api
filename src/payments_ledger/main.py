"""FastAPI application for the Double-Entry Payments Ledger API."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Response, status
from sqlalchemy.orm import Session
import uvicorn

from payments_ledger.db import build_engine, build_session_factory, init_db, session_dependency
from payments_ledger.schemas import (
    AccountCreate,
    AccountResponse,
    AuditResponse,
    JournalEntryRequest,
    LedgerEntryResponse,
    TransactionResponse,
    TransferRequest,
)
from payments_ledger.service import (
    LedgerError,
    create_account,
    get_account,
    get_transaction,
    list_account_entries,
    post_journal_entry,
    post_transfer,
    verify_ledger_integrity,
)


def create_app(database_url: str | None = None) -> FastAPI:
    engine = build_engine(database_url)
    init_db(engine)
    session_factory = build_session_factory(engine)
    get_db = session_dependency(session_factory)

    application = FastAPI(
        title="Payments Ledger API",
        version="0.1.0",
        description="Double-entry accounting ledger with atomic idempotency keys.",
    )

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/accounts", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
    def api_create_account(payload: AccountCreate, db: Session = Depends(get_db)) -> AccountResponse:
        try:
            return create_account(db, payload)
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.get("/accounts/{account_id}", response_model=AccountResponse)
    def api_get_account(account_id: str, db: Session = Depends(get_db)) -> AccountResponse:
        try:
            return get_account(db, account_id)
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.get("/accounts/{account_id}/entries", response_model=list[LedgerEntryResponse])
    def api_list_entries(account_id: str, db: Session = Depends(get_db)) -> list[LedgerEntryResponse]:
        try:
            return list_account_entries(db, account_id)
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.post("/transfers", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
    def api_post_transfer(
        payload: TransferRequest,
        response: Response,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        db: Session = Depends(get_db),
    ) -> TransactionResponse:
        try:
            result = post_transfer(db, idempotency_key=idempotency_key, payload=payload)
            if result.idempotent_replay:
                response.status_code = status.HTTP_200_OK
            return result
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.post("/journal-entries", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
    def api_post_journal_entry(
        payload: JournalEntryRequest,
        response: Response,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        db: Session = Depends(get_db),
    ) -> TransactionResponse:
        try:
            result = post_journal_entry(db, idempotency_key=idempotency_key, payload=payload)
            if result.idempotent_replay:
                response.status_code = status.HTTP_200_OK
            return result
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.get("/transactions/{transaction_id}", response_model=TransactionResponse)
    def api_get_transaction(transaction_id: str, db: Session = Depends(get_db)) -> TransactionResponse:
        try:
            return get_transaction(db, transaction_id)
        except LedgerError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.get("/audit/integrity", response_model=AuditResponse)
    def api_audit_integrity(db: Session = Depends(get_db)) -> AuditResponse:
        return verify_ledger_integrity(db)

    return application


app = create_app()


def run() -> None:
    uvicorn.run("payments_ledger.main:app", host="0.0.0.0", port=8000, reload=True)
