from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

ServiceId = Literal["upload", "auth", "search"]


class Account(BaseModel):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class ServiceStatus(BaseModel):
    service_id: ServiceId
    region: str
    status: str
    incident_id: str | None
    description: str


class Ticket(BaseModel):
    ticket_id: str
    user_id: str
    tenant_id: str
    service_id: str
    subject: str
    description: str
    priority: str
    status: str


class TicketDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: ServiceId
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]
    priority: Literal["P1", "P2", "P3"]


class ProposalRequest(TicketDraft):
    replaces: UUID | None = None


class Proposal(TicketDraft):
    proposal_id: UUID


class ConfirmProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: UUID
