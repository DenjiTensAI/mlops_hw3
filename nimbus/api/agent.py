import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

import anyio
import asyncpg
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from nimbus.agent.config import VERSION, cfg, digest
from nimbus.agent.engine import TOOL_VERSION, Run, Stop, stringify
from nimbus.agent.resources import resources
from nimbus.agent.retrieval import remember
from nimbus.api.auth import current_user_id, load_tokens


@asynccontextmanager
async def lifespan(app):
    app.state.tokens = load_tokens()
    app.state.admission = asyncio.Semaphore(8)
    app.state.slots = asyncio.Semaphore(cfg.runtime.concurrency)
    async with resources() as (pool, http, models):
        app.state.pool, app.state.http, app.state.models = pool, http, models
        await pool.execute("UPDATE agent_requests SET state='interrupted' WHERE state='running'")
        yield


app = FastAPI(title="NimbusDesk Agent", lifespan=lifespan)
Owner = Annotated[str, Depends(current_user_id)]
Key = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$"),
]


class Dialog(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dialog: str = Field(min_length=1, max_length=100)


class Message(Dialog):
    text: str = Field(min_length=1, max_length=3000, pattern=r"\S")


class Confirmation(Dialog):
    proposal_id: UUID


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(min_length=1, max_length=700, pattern=r"\S")


@app.get("/health")
async def health(request: Request):
    db = request.app.state.pool
    size = await db.fetchval("SELECT count(*) FROM knowledge_chunks")
    return {"documents": size, "version": VERSION}


@app.put("/memory/{key}")
async def save(key: str, fact: Fact, request: Request, owner: Owner):
    state = request.app.state
    await remember(state.pool, state.models, owner, key, fact.value)
    return {"saved": key}


@app.get("/memory/{key}")
async def read_fact(key: str, request: Request, owner: Owner):
    fact = await request.app.state.pool.fetchrow(
        "SELECT key,value,version FROM memory_facts WHERE owner=$1 AND key=$2 AND NOT deleted",
        owner,
        key,
    )
    if not fact:
        raise HTTPException(404)
    return dict(fact)


@app.delete("/memory/{key}")
async def forget(key: str, request: Request, owner: Owner):
    await request.app.state.pool.execute(
        """
        UPDATE memory_facts SET deleted=true, version=version+1, value=''
        WHERE owner=$1 AND key=$2 AND NOT deleted
    """,
        owner,
        key,
    )
    return {"deleted": key}


@app.get("/requests/{request_id}")
async def status(request_id: UUID, owner: Owner, request: Request):
    row = await request.app.state.pool.fetchrow(
        """
        SELECT id,state,trace FROM agent_requests WHERE id=$1 AND owner=$2
    """,
        request_id,
        owner,
    )
    if not row:
        raise HTTPException(404)
    return dict(row)


@app.get("/dialogs/{dialog}")
async def history(dialog: str, request: Request, owner: Owner):
    rows = await request.app.state.pool.fetch(
        """
        SELECT question,answer FROM messages WHERE owner=$1 AND dialog=$2 ORDER BY seq
    """,
        owner,
        dialog,
    )
    return [dict(row) for row in rows]


def event(name, value):
    return f"event: {name}\ndata: {stringify(value)}\n\n"


@asynccontextmanager
async def exclusive(state, owner, dialog):
    if state.admission.locked():
        raise HTTPException(503, "Too many active requests")
    async with state.admission, state.pool.acquire() as db:
        locked = await db.fetchval(
            "SELECT pg_try_advisory_lock(hashtextextended($1, 0))", stringify([owner, dialog])
        )
        if not locked:
            raise HTTPException(409, "Dialog busy")
        yield db


def scrub(state, trace):
    raw = stringify(trace)
    for token in [
        *state.tokens.values(),
        os.environ["MODEL_GATEWAY_KEY"],
        os.environ["POSTGRES_PASSWORD"],
    ]:
        if token:
            raw = raw.replace(token, "[redacted]")
    return json.loads(raw)


async def start(db, owner, dialog, key, body):
    rid = uuid4()
    trace = {
        "request_id": str(rid),
        "version": VERSION,
        "tool_version": TOOL_VERSION,
        "tools": [],
        "filtered": [],
        "sources": [],
        "ttft_ms": None,
    }
    await db.execute(
        "INSERT INTO dialogs(owner,dialog) VALUES($1,$2) ON CONFLICT DO NOTHING", owner, dialog
    )
    await db.execute(
        """INSERT INTO agent_requests(id,owner,dialog,key,fingerprint,trace)
                        VALUES($1,$2,$3,$4,$5,$6)""",
        rid,
        owner,
        dialog,
        key,
        digest(body.model_dump_json().encode()),
        trace,
    )
    return rid, trace


async def finish(db, state, rid, trace, outcome, begin):
    trace.update(state=outcome, duration_ms=round((time.perf_counter() - begin) * 1000, 2))
    await db.execute(
        "UPDATE agent_requests SET state=$2,trace=$3 WHERE id=$1", rid, outcome, scrub(state, trace)
    )


async def stream_answer(request, body, owner, key, db, begin):
    state = request.app.state
    rid, trace = await start(db, owner, body.dialog, key, body)
    run = Run(state, owner, body.dialog, trace)
    outcome = "cancelled"
    answer = ""
    try:
        yield event("start", {"request_id": str(rid)})
        async with asyncio.timeout(cfg.runtime.deadline), state.slots:
            async for kind, part in run.answer(body.text):
                if await request.is_disconnected():
                    return
                if kind == "text":
                    answer += part
                    if trace["ttft_ms"] is None and part.strip():
                        trace["ttft_ms"] = round((time.perf_counter() - begin) * 1000, 2)
                if kind == "proposal":
                    trace["proposal"] = part
                yield event(kind, part)
            if await request.is_disconnected():
                return
            async with db.transaction():
                await db.execute(
                    """INSERT INTO messages(owner,dialog,request_id,question,answer)
                                    VALUES($1,$2,$3,$4,$5)""",
                    owner,
                    body.dialog,
                    rid,
                    body.text,
                    answer,
                )
                await finish(db, state, rid, trace, "completed", begin)
            outcome = "completed"
    except Stop as exc:
        outcome = str(exc)
    except (TimeoutError, httpx.TimeoutException):
        outcome = "timeout"
    except (
        httpx.HTTPError,
        asyncpg.PostgresError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
    ) as exc:
        trace["error"] = type(exc).__name__
        outcome = "dependency_error"
    finally:
        if outcome != "completed":
            with anyio.CancelScope(shield=True):
                await finish(db, state, rid, trace, outcome, begin)
    yield event("finish", {"state": outcome})


async def replay(row):
    yield event("start", {"request_id": str(row["id"]), "replay": True})
    if row["trace"].get("proposal"):
        yield event("proposal", row["trace"]["proposal"])
    if row["answer"]:
        yield event("text", row["answer"])
    yield event("finish", {"state": row["state"]})


async def dialog_lock(body: Message, request: Request, owner: Owner):
    async with exclusive(request.app.state, owner, body.dialog) as db:
        yield db


@app.post("/chat")
async def chat(
    body: Message,
    request: Request,
    owner: Owner,
    key: Key,
    db: Annotated[asyncpg.Connection, Depends(dialog_lock)],
):
    row = await db.fetchrow(
        """
        SELECT r.*, m.answer FROM agent_requests r LEFT JOIN messages m ON m.request_id=r.id
        WHERE r.owner=$1 AND r.dialog=$2 AND r.key=$3
    """,
        owner,
        body.dialog,
        key,
    )
    if row and row["fingerprint"] != digest(body.model_dump_json().encode()):
        raise HTTPException(409, "Key conflict")
    stream = (
        replay(row) if row else stream_answer(request, body, owner, key, db, time.perf_counter())
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/confirm")
async def confirm(body: Confirmation, request: Request, owner: Owner, key: Key):
    state = request.app.state
    begin = time.perf_counter()
    async with exclusive(state, owner, body.dialog) as db:
        rid, trace = await start(db, owner, body.dialog, str(uuid4()), body)
        run = Run(state, owner, body.dialog, trace)
        trace["proposal_id"] = str(body.proposal_id)
        outcome = "cancelled"
        try:
            ticket_id = await run.confirm(body.proposal_id, key)
            outcome = "completed"
            return {"request_id": str(rid), "ticket_id": ticket_id}
        except (Stop, asyncpg.UniqueViolationError) as exc:
            outcome = "not_found" if str(exc) == "not_found" else "conflict"
            raise HTTPException(404 if outcome == "not_found" else 409, str(rid)) from exc
        except httpx.HTTPError as exc:
            outcome = "dependency_error"
            raise HTTPException(503, str(rid)) from exc
        finally:
            with anyio.CancelScope(shield=True):
                await finish(db, state, rid, trace, outcome, begin)
