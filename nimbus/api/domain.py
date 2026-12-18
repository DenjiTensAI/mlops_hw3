import asyncio
from contextlib import asynccontextmanager
from typing import Annotated

from asyncpg import PostgresError
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError

from nimbus.api import tickets
from nimbus.api.auth import current_user_id, load_tokens, unauthorized
from nimbus.api.schemas import (
    Account,
    ConfirmProposal,
    Proposal,
    ProposalRequest,
    ServiceId,
    ServiceStatus,
    Ticket,
)
from nimbus.storage.db import create_db_engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.tokens = load_tokens()
    engine = create_db_engine()
    app.state.engine = engine

    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(
    title="NimbusDesk API",
    version="0.1.0",
    lifespan=lifespan,
)


@asynccontextmanager
async def transaction(request: Request):
    try:
        async with asyncio.timeout(2):
            async with request.app.state.engine.begin() as conn:
                yield conn
    except (OSError, SQLAlchemyError, PostgresError) as exc:
        raise HTTPException(503, "Database unavailable") from exc


async def fetch_one(request: Request, sql: str, **params: str) -> RowMapping | None:
    async with transaction(request) as conn:
        result = await conn.execute(text(sql), params)
        return result.mappings().one_or_none()


UserId = Annotated[str, Depends(current_user_id)]


async def current_account(request: Request, user_id: UserId) -> Account:
    row = await fetch_one(
        request,
        """
        SELECT a.tenant_id, a.name, a.plan, a.region,
               a.storage_used_gib, a.storage_limit_gib
        FROM domain.identities AS i
        JOIN domain.accounts AS a ON a.tenant_id = i.tenant_id
        WHERE i.user_id = :user_id
        """,
        user_id=user_id,
    )
    if row is None:
        raise unauthorized()
    return Account.model_validate(row)


CurrentAccount = Annotated[Account, Depends(current_account)]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
async def info() -> dict[str, str]:
    return {
        "service": "NimbusDesk",
        "version": app.version,
    }


@app.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    await fetch_one(request, "SELECT 1")
    return {"database": "ok"}


@app.get("/db-info")
async def db_info(request: Request) -> dict[str, str]:
    row = await fetch_one(request, 'SELECT current_database() AS database, current_user AS "user"')
    return dict(row)


@app.get("/account")
async def get_account(account: CurrentAccount) -> Account:
    return account


@app.get("/services/{service_id}/status")
async def get_service_status(
    service_id: ServiceId, request: Request, account: CurrentAccount
) -> ServiceStatus:
    row = await fetch_one(
        request,
        """
        SELECT service_id, region, status, incident_id, description
        FROM domain.service_statuses
        WHERE service_id = :service_id AND region = :region
        """,
        service_id=service_id,
        region=account.region,
    )
    if row is None:
        raise HTTPException(404, "Service status not found")
    return ServiceStatus.model_validate(row)


@app.get("/tickets/{ticket_id}")
async def get_ticket(
    ticket_id: str, request: Request, user_id: UserId, account: CurrentAccount
) -> Ticket:
    row = await fetch_one(
        request,
        """
        SELECT ticket_id, user_id, tenant_id, service_id, subject,
               description, priority, status
        FROM domain.tickets
        WHERE ticket_id = :ticket_id AND user_id = :user_id AND tenant_id = :tenant_id
        """,
        ticket_id=ticket_id,
        user_id=user_id,
        tenant_id=account.tenant_id,
    )
    if row is None:
        raise HTTPException(404, "Ticket not found")
    return Ticket.model_validate(row)


@app.post("/ticket-proposals", status_code=201)
async def propose_ticket(
    draft: ProposalRequest, request: Request, user_id: UserId, account: CurrentAccount
) -> Proposal:
    async with transaction(request) as conn:
        return await tickets.propose(conn, draft, user_id, account.tenant_id)


@app.post(
    "/tickets",
    status_code=201,
    responses={
        200: {"model": Ticket, "description": "Replayed confirmation"},
        404: {"description": "Proposal not found"},
        409: {"description": "Stale proposal or conflicting idempotency key"},
    },
)
async def create_ticket(
    confirmation: ConfirmProposal,
    request: Request,
    response: Response,
    user_id: UserId,
    account: CurrentAccount,
    idempotency_key: Annotated[
        str, Header(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")
    ],
) -> Ticket:
    async with transaction(request) as conn:
        ticket, created = await tickets.confirm(
            conn, confirmation.proposal_id, idempotency_key, user_id, account.tenant_id
        )
    if not created:
        response.status_code = 200
    return ticket
