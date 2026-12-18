CREATE SCHEMA IF NOT EXISTS domain;

CREATE TABLE IF NOT EXISTS domain.accounts (
    tenant_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    region TEXT NOT NULL,
    storage_used_gib INTEGER NOT NULL CHECK (storage_used_gib >= 0),
    storage_limit_gib INTEGER NOT NULL CHECK (storage_limit_gib >= 0)
);

CREATE TABLE IF NOT EXISTS domain.identities (
    user_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES domain.accounts (tenant_id),
    role TEXT NOT NULL CHECK (role IN ('user', 'operator')),

    UNIQUE (user_id, tenant_id)
);

CREATE TABLE IF NOT EXISTS domain.service_statuses (
    service_id TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    incident_id TEXT,
    description TEXT NOT NULL,

    PRIMARY KEY (service_id, region)
);

CREATE TABLE IF NOT EXISTS domain.tickets (
    ticket_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    idempotency_key TEXT,

    FOREIGN KEY (user_id, tenant_id)
        REFERENCES domain.identities (user_id, tenant_id),

    UNIQUE (user_id, idempotency_key)
);

-- A proposal's content is immutable. Editing supersedes it and issues a new ID.
CREATE TABLE IF NOT EXISTS domain.ticket_proposals (
    proposal_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    superseded BOOLEAN NOT NULL DEFAULT FALSE,
    ticket_id TEXT UNIQUE REFERENCES domain.tickets (ticket_id),
    FOREIGN KEY (user_id, tenant_id)
        REFERENCES domain.identities (user_id, tenant_id),
    CHECK (NOT superseded OR ticket_id IS NULL)
);

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    document_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    offset_chars INTEGER NOT NULL,
    scope TEXT NOT NULL CHECK (scope = 'public'),
    source_kind TEXT NOT NULL,
    embedding vector(384) NOT NULL,
    PRIMARY KEY (document_id, version, chunk_id)
);

CREATE TABLE IF NOT EXISTS dialogs (
    owner TEXT NOT NULL,
    dialog TEXT NOT NULL,
    created TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, dialog)
);

CREATE TABLE IF NOT EXISTS agent_requests (
    id UUID PRIMARY KEY,
    owner TEXT NOT NULL,
    dialog TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'running',
    trace JSONB NOT NULL,
    created TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(owner, dialog, key),
    FOREIGN KEY (owner, dialog) REFERENCES dialogs
);

CREATE TABLE IF NOT EXISTS messages (
    seq BIGSERIAL PRIMARY KEY,
    owner TEXT NOT NULL,
    dialog TEXT NOT NULL,
    request_id UUID UNIQUE NOT NULL REFERENCES agent_requests,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    FOREIGN KEY (owner, dialog) REFERENCES dialogs
);

CREATE TABLE IF NOT EXISTS memory_facts (
    id BIGSERIAL PRIMARY KEY,
    owner TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    deleted BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (owner, key)
);

CREATE TABLE IF NOT EXISTS memory_index (
    fact_id BIGINT PRIMARY KEY REFERENCES memory_facts ON DELETE CASCADE,
    version INTEGER NOT NULL,
    embedding vector(384) NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
    id UUID PRIMARY KEY,
    owner TEXT NOT NULL,
    dialog TEXT NOT NULL,
    draft JSONB NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    confirmation_key TEXT,
    ticket_id TEXT,
    created TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner, confirmation_key),
    FOREIGN KEY (owner, dialog) REFERENCES dialogs
);
