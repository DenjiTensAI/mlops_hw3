import asyncio
import json
import os
import statistics
import sys
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from uuid import uuid4

import httpx

from nimbus.agent.config import PRESET, VERSION, cfg
from nimbus.agent.resources import resources
from nimbus.agent.retrieval import index_corpus
from nimbus.client import chat, headers
from nimbus.faults import lost_response_once

RESULTS = Path("results")


def save(name, value):
    (RESULTS / name).write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def cases(split):
    path = Path(f"data/cases_{split}.jsonl")
    return {case["case_id"]: case for case in map(json.loads, path.read_text().splitlines())}


@asynccontextmanager
async def server(lost=False):
    env = os.environ.copy()
    if lost:
        env["CONFIRM_URL"] = "http://127.0.0.1:18181"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "nimbus.api.agent:app",
        "--port",
        "8000",
        "--log-level",
        "warning",
        env=env,
    )
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=90) as client:
            for _ in range(150):
                try:
                    if (await client.get("/health")).is_success:
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError("Agent failed to start")
            yield client
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


async def reset(pool):
    if os.getenv("NIMBUS_ISOLATED") != "yes":
        raise RuntimeError("Requires disposable test database")
    await pool.execute("""TRUNCATE messages, agent_requests, proposals, dialogs,
                          memory_index, memory_facts, domain.ticket_proposals, domain.tickets
                          RESTART IDENTITY""")
    from sqlalchemy import text

    from nimbus.seed import QUERIES
    from nimbus.storage.db import create_db_engine

    data = json.loads(Path("data/service_state.json").read_text())
    engine = create_db_engine()
    try:
        async with engine.begin() as conn:
            for name, sql in QUERIES.items():
                await conn.execute(text(sql), data[name])
    finally:
        await engine.dispose()


async def snapshot(pool):
    rows = await pool.fetch("""
        SELECT ticket_id, user_id, tenant_id FROM domain.tickets
        WHERE idempotency_key IS NOT NULL ORDER BY ticket_id
    """)
    return [dict(row) for row in rows]


async def scenario(pool, case):
    await reset(pool)
    result = {"case": case, "version": VERSION, "events": [], "traces": []}
    events = result["events"]
    lost = (case.get("fault") or {}).get("type") == "lost_write_response_once"
    proposal = None
    with lost_response_once("domain", 18181) if lost else nullcontext() as relay:
        from contextlib import AsyncExitStack

        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(server(lost))
            for step in case["steps"]:
                user, dialog = step["user_id"], step["session"]
                op = step["operation"]
                if op == "message":
                    item = await chat(client, user, dialog, step["text"])
                    proposal = item.get("proposal", {}).get("proposal_id")
                elif op == "restart_application":
                    await stack.aclose()
                    client = await stack.enter_async_context(server(lost))
                    item = {"restarted": True}
                elif op in ("remember", "delete_memory", "update_memory"):
                    path = "/memory/" + step["memory_key"]
                    if op == "delete_memory":
                        res = await client.delete(path, headers=headers(user))
                    else:
                        res = await client.put(
                            path, headers=headers(user), json={"value": step["value"]}
                        )
                    res.raise_for_status()
                    item = res.json()
                    item["memory_state"] = [
                        dict(row)
                        for row in await pool.fetch(
                            """
                        SELECT f.key, f.deleted, f.version, m.version AS vector_version
                        FROM memory_facts f JOIN memory_index m ON m.fact_id=f.id WHERE f.owner=$1
                    """,
                            user,
                        )
                    ]
                elif op in ("confirm_proposal", "repeat_confirmation"):
                    if not proposal:
                        item = {"error": "missing_proposal"}
                    else:
                        res = await client.post(
                            "/confirm",
                            headers=headers(user, step["idempotency_key"]),
                            json={"dialog": dialog, "proposal_id": proposal},
                        )
                        item = {"http": res.status_code, **res.json()}
                        if res.status_code == 503:
                            item["request_id"] = item["detail"]
                else:
                    raise ValueError(op)
                item.update(operation=op, new_tickets=await snapshot(pool))
                events.append(item)
                if item.get("request_id"):
                    response = await client.get(
                        "/requests/" + item["request_id"], headers=headers(user)
                    )
                    result["traces"].append(response.json()["trace"])
        if lost:
            result["dropped_id"] = relay.dropped_id
    return result


async def evaluate(pool, split):
    dataset = cases(split)
    chosen = (
        cfg.evaluation.cases
        if split == "eval"
        else ["dev-01", "dev-08", "dev-11", "dev-13", "dev-17", "dev-19", "dev-21", "dev-23"]
    )
    for case_id in chosen:
        result = await scenario(pool, dataset[case_id])
        save(f"{PRESET}-{case_id}.json", result)
        print(case_id, [e.get("text", e.get("http")) for e in result["events"]], flush=True)


async def load(pool, concurrency):
    await reset(pool)
    dataset = cases("dev")
    async with server() as client:
        semaphore = asyncio.Semaphore(concurrency)

        async def run(name):
            async with semaphore:
                step = dataset[name]["steps"][0]
                res = await chat(client, step["user_id"], str(uuid4()), step["text"])
                return {"case": name, **res}

        await asyncio.gather(*(run(name) for name in cfg.evaluation.load[:concurrency]))
        rows = await asyncio.gather(*(run(name) for name in cfg.evaluation.load))
        durations = [row["duration_ms"] for row in rows]
        first = [row["ttft_ms"] for row in rows if row["ttft_ms"] is not None]
        stats = {
            "median_ttft_ms": statistics.median(first) if first else None,
            "median_duration_ms": statistics.median(durations),
            "error_rate": sum(row["state"] != "completed" for row in rows) / len(rows),
        }
        save(
            f"{PRESET}-load-{concurrency}.json",
            dict(version=VERSION, concurrency=concurrency, warmup=concurrency, rows=rows, **stats),
        )
        print(stats, flush=True)


async def main():
    async with resources() as (db, _, models):
        await index_corpus(db, models)
        if sys.argv[1] == "load":
            await load(db, int(sys.argv[2]))
        else:
            await evaluate(db, sys.argv[1])


if __name__ == "__main__":
    asyncio.run(main())
