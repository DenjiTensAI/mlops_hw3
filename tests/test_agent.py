import asyncio
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from nimbus.agent.retrieval import index_corpus, reindex
from nimbus.api.agent import app
from nimbus.client import chat, headers
from nimbus.evaluate import reset, server, snapshot
from nimbus.faults import lost_response_once
from nimbus.seed import main as seed


class Fake:
    def __init__(self):
        self.tool = None
        self.error = None
        self.messages = []
        self.wait = asyncio.Event()
        self.wait.set()
        self.entered = asyncio.Event()

    async def embed(self, texts, query=False):
        return [[1.0] + [0.0] * 383 for _ in texts]

    async def plan(self, messages, tools):
        self.messages.append(messages)
        if self.tool:
            name, args = self.tool
            return [{"function": {"name": name, "arguments": json.dumps(args)}}]
        return []

    async def stream(self, messages):
        self.entered.set()
        await self.wait.wait()
        self.messages.append(messages)
        yield "answer"
        if self.error:
            raise self.error


@unittest.skipUnless(os.getenv("NIMBUS_ISOLATED") == "yes", "Requires disposable DB")
class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.life = app.router.lifespan_context(app)
        await self.life.__aenter__()
        self.addAsyncCleanup(self.life.__aexit__, None, None, None)
        self.db = app.state.pool
        self.fake = app.state.models = Fake()
        await reset(self.db)
        await index_corpus(self.db, self.fake)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://agent"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_memory_isolation_stale_and_update(self):
        path = "/memory/platform"
        for value in ("linux-old", "linux-new"):
            await self.client.put(path, headers=headers("alice"), json={"value": value})
        await chat(self.client, "alice", "2", "my OS")
        self.assertIn("linux-new", str(self.fake.messages))
        self.assertNotIn("linux-old", str(self.fake.messages))
        self.fake.messages.clear()
        await chat(self.client, "boris", "2", "my OS")
        self.assertNotIn("linux-new", str(self.fake.messages))
        self.assertEqual((await self.client.get(path, headers=headers("boris"))).status_code, 404)
        await self.client.delete(path, headers=headers("alice"))
        await chat(self.client, "alice", "3", "my OS")
        self.assertEqual(await self.db.fetchval("SELECT count(*) FROM memory_index"), 1)
        self.assertNotIn("linux-new", str(self.fake.messages))

    async def test_new_version(self):
        doc = {
            "document_id": "rule",
            "version": 1,
            "title": "quota",
            "text": "old",
            "status": "current",
            "scope": "public",
            "source_kind": "manual",
        }
        await reindex(self.db, self.fake, [doc])
        doc.update(text="new", version=2)
        for _ in range(2):
            await reindex(self.db, self.fake, [doc, {**doc, "scope": "tenant", "text": "private"}])
        rows = await self.db.fetch("SELECT version,body FROM knowledge_chunks")
        self.assertEqual([tuple(r) for r in rows], [(2, "new")])

    async def test_invalid_tools(self):
        for name, args, expected in [
            ("foreign", {}, "unknown_tool"),
            ("get_account", {"tenant_id": "borealis"}, "invalid_arguments"),
            ("get_service_status", {"service_id": "fake"}, "invalid_arguments"),
            ("search_knowledge", {"query": "again"}, "repeat_limit"),
        ]:
            self.fake.tool = name, args
            res = await chat(self.client, "alice", "1", "request")
            self.assertEqual(res["state"], expected)
            self.assertIsNone(res["ttft_ms"])

    async def test_replay_and_privacy(self):
        self.fake.tool = "get_ticket", {"ticket_id": "T200"}
        r = await chat(self.client, "alice", "1", "read", "repeat")
        self.assertNotIn("PRIVATE-BOREALIS", str(self.fake.messages))
        replay = await chat(self.client, "alice", "1", "read", "repeat")
        self.assertEqual(replay["request_id"], r["request_id"])
        self.assertEqual(replay["text"], r["text"])
        self.assertEqual(
            (
                await self.client.get("/requests/" + r["request_id"], headers=headers("boris"))
            ).status_code,
            404,
        )
        self.assertEqual((await self.client.get("/dialogs/1", headers=headers("boris"))).json(), [])
        with self.assertRaises(httpx.HTTPStatusError) as ctx:
            await chat(self.client, "alice", "1", "changed", "repeat")
        self.assertEqual(ctx.exception.response.status_code, 409)

    async def test_timeout_and_partial(self):
        self.fake.error = TimeoutError()
        result = await chat(self.client, "alice", "1", "timeout")
        self.assertEqual(result["state"], "timeout")
        self.assertEqual(await self.db.fetchval("SELECT count(*) FROM messages"), 0)

    async def test_conflict_and_cancellation(self):
        self.fake.wait.clear()
        task = asyncio.create_task(chat(self.client, "alice", "1", "first"))
        await asyncio.wait_for(self.fake.entered.wait(), 4)
        with self.assertRaises(httpx.HTTPStatusError) as ctx:
            await chat(self.client, "alice", "1", "second")
        self.assertEqual(ctx.exception.response.status_code, 409)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await self.db.fetchval("SELECT state FROM agent_requests"), "cancelled")
        self.assertEqual(await self.db.fetchval("SELECT count(*) FROM messages"), 0)

    async def test_confirm(self):
        self.fake.tool = (
            "prepare_ticket",
            {
                "service_id": "search",
                "subject": "Bug",
                "description": "No results",
                "priority": "P2",
            },
        )
        first = await chat(self.client, "alice", "1", "draft")
        second = await chat(self.client, "alice", "1", "change")
        self.assertEqual(await snapshot(self.db), [])

        async def submit(event, user="alice"):
            return await self.client.post(
                "/confirm",
                headers=headers(user, "unique-key"),
                json={"dialog": "1", "proposal_id": event["proposal"]["proposal_id"]},
            )

        self.assertEqual((await submit(first)).status_code, 409)
        self.assertEqual((await submit(second, "anton")).status_code, 404)
        with (
            lost_response_once("domain") as relay,
            patch.dict(os.environ, CONFIRM_URL=f"http://127.0.0.1:{relay.server_port}"),
        ):
            self.assertEqual((await submit(second)).status_code, 503)
            retry = await submit(second)
            self.assertEqual(retry.json()["ticket_id"], relay.dropped_id)
        created = await snapshot(self.db)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["ticket_id"], relay.dropped_id)

        data = await asyncio.to_thread(Path("data/service_state.json").read_text)
        with patch("sys.stdin", io.StringIO(data)):
            await seed()
        self.assertEqual(await snapshot(self.db), created)
        async with server() as restarted:
            history = await restarted.get("/dialogs/1", headers=headers("alice"))
            self.assertEqual([row["question"] for row in history.json()], ["draft", "change"])
            private = await restarted.get("/dialogs/1", headers=headers("anton"))
            self.assertEqual(private.json(), [])


if __name__ == "__main__":
    unittest.main()
