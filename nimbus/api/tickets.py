from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection

from nimbus.api.schemas import Proposal, ProposalRequest, Ticket


async def lock_proposal(
    conn: AsyncConnection, proposal_id: UUID, user_id: str, tenant_id: str
) -> RowMapping:
    result = await conn.execute(
        text("""
            SELECT service_id, subject, description, priority, superseded, ticket_id
            FROM domain.ticket_proposals
            WHERE proposal_id = :proposal_id AND user_id = :user_id AND tenant_id = :tenant_id
            FOR UPDATE
        """),
        {"proposal_id": proposal_id, "user_id": user_id, "tenant_id": tenant_id},
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Proposal not found")
    if row["superseded"]:
        raise HTTPException(409, "Proposal has been replaced")
    return row


async def propose(
    conn: AsyncConnection, draft: ProposalRequest, user_id: str, tenant_id: str
) -> Proposal:
    if draft.replaces is not None:
        old = await lock_proposal(conn, draft.replaces, user_id, tenant_id)
        if old["ticket_id"] is not None:
            raise HTTPException(409, "Proposal already confirmed")
        await conn.execute(
            text("UPDATE domain.ticket_proposals SET superseded = TRUE WHERE proposal_id = :id"),
            {"id": draft.replaces},
        )

    fields = draft.model_dump(exclude={"replaces"})
    result = await conn.execute(
        text("""
            INSERT INTO domain.ticket_proposals
                (user_id, tenant_id, service_id, subject, description, priority)
            VALUES
                (:user_id, :tenant_id, :service_id, :subject, :description, :priority)
            RETURNING proposal_id
        """),
        {**fields, "user_id": user_id, "tenant_id": tenant_id},
    )
    return Proposal(proposal_id=result.scalar_one(), **fields)


async def confirm(
    conn: AsyncConnection, proposal_id: UUID, key: str, user_id: str, tenant_id: str
) -> tuple[Ticket, bool]:
    draft = await lock_proposal(conn, proposal_id, user_id, tenant_id)
    owner = {"user_id": user_id, "tenant_id": tenant_id, "key": key}
    if draft["ticket_id"] is not None:
        result = await conn.execute(
            text("""
                SELECT * FROM domain.tickets
                WHERE ticket_id = :ticket_id AND user_id = :user_id
                  AND tenant_id = :tenant_id AND idempotency_key = :key
            """),
            {**owner, "ticket_id": draft["ticket_id"]},
        )
        existing = result.mappings().one_or_none()
        if existing is None:
            raise HTTPException(409, "Proposal already confirmed with another key")
        return Ticket.model_validate(existing), False

    result = await conn.execute(
        text("""
            INSERT INTO domain.tickets
                (ticket_id, user_id, tenant_id, service_id, subject, description,
                 priority, status, idempotency_key)
            VALUES
                (:ticket_id, :user_id, :tenant_id, :service_id, :subject, :description,
                 :priority, 'open', :key)
            ON CONFLICT (user_id, idempotency_key) DO NOTHING
            RETURNING *
        """),
        {**draft, **owner, "ticket_id": f"T{uuid4().hex}"},
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise HTTPException(409, "Idempotency key already used for another proposal")
    ticket = Ticket.model_validate(row)
    await conn.execute(
        text("UPDATE domain.ticket_proposals SET ticket_id = :ticket_id WHERE proposal_id = :id"),
        {"id": proposal_id, "ticket_id": ticket.ticket_id},
    )
    return ticket, True
