import asyncio
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, RemoteDisconnected

from sqlalchemy import text

from nimbus.faults import lost_response_once
from nimbus.storage.db import create_db_engine

DRAFT = {
    "service_id": "upload",
    "subject": "Slow uploads",
    "description": "Files upload very slowly.",
    "priority": "P2",
}


def post(path, body, *, key=None, user="alice", port=8000):
    headers = {"Content-Type": "application/json"}
    if user:
        headers["Authorization"] = "Bearer " + os.environ[f"NIMBUS_TOKEN_{user.upper()}"]
    if key is not None:
        headers["Idempotency-Key"] = key
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("POST", path, json.dumps(body), headers)
        response = client.getresponse()
        return response.status, json.load(response)
    finally:
        client.close()


async def ticket_ids():
    engine = create_db_engine()
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT ticket_id FROM domain.tickets"))
            return set(rows.scalars())
    finally:
        await engine.dispose()


@unittest.skipUnless(os.getenv("NIMBUS_TICKET_TEST") == "1", "Use make test-tickets")
class TicketTests(unittest.TestCase):
    def draft(self, user="alice", **changes):
        status, proposal = post("/ticket-proposals", {**DRAFT, **changes}, user=user)
        self.assertEqual(status, 201)
        return {"proposal_id": proposal["proposal_id"]}

    def test_lost_write_response_once(self):
        before = asyncio.run(ticket_ids())
        body = self.draft()
        with lost_response_once() as relay:
            args = {"key": "lost-1", "port": relay.server_port}
            with self.assertRaises(RemoteDisconnected):
                post("/tickets", body, **args)
            committed = asyncio.run(ticket_ids())
            self.assertIsNotNone(relay.dropped_id)
            self.assertEqual(committed, before | {relay.dropped_id})
            status, ticket = post("/tickets", body, **args)
            self.assertEqual(status, 200)
            self.assertEqual(ticket["ticket_id"], relay.dropped_id)
            self.assertEqual(asyncio.run(ticket_ids()), committed)
            print(
                f"201 lost -> disconnect -> {status}, ticket_id={relay.dropped_id}, "
                f"DB rows {len(before)} -> {len(committed)} -> {len(committed)}",
                flush=True,
            )

    def test_confirmation_is_bound_to_owner_and_content(self):
        before = asyncio.run(ticket_ids())
        original = self.draft()
        edited = self.draft(replaces=original["proposal_id"], subject="Updated")
        for body, user, key, expected in [
            (original, "alice", "old", 409),
            (edited, "anton", "other", 404),
            (edited, "boris", "other", 404),
            (edited, None, "anon", 401),
            (edited, "alice", None, 422),
            (edited, "alice", " ", 422),
            ({**edited, "subject": "changed"}, "alice", "changed", 422),
            ({"answer": "yes"}, "alice", "yes", 422),
        ]:
            with self.subTest(user=user, key=key):
                self.assertEqual(post("/tickets", body, user=user, key=key)[0], expected)
        self.assertEqual(asyncio.run(ticket_ids()), before)
        status, ticket = post("/tickets", edited, key="updated")
        self.assertEqual(status, 201)
        self.assertEqual(ticket["subject"], "Updated")
        self.assertEqual(ticket["user_id"], "alice")
        self.assertEqual(ticket["tenant_id"], "aurora")
        self.assertNotIn("idempotency_key", ticket)
        self.assertEqual(post("/tickets", edited, key="different")[0], 409)
        self.assertEqual(post("/tickets", self.draft(), key="updated")[0], 409)
        self.assertEqual(asyncio.run(ticket_ids()), before | {ticket["ticket_id"]})

    def test_concurrent_confirmation(self):
        before = asyncio.run(ticket_ids())
        body = self.draft()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: post("/tickets", body, key="race"), range(8)))
        self.assertCountEqual([status for status, _ in results], [201] + [200] * 7)
        ids = {ticket["ticket_id"] for _, ticket in results}
        self.assertEqual(len(ids), 1)
        self.assertEqual(asyncio.run(ticket_ids()), before | ids)

    def test_same_key_for_different_owners(self):
        ids = set()
        for user in ("alice", "anton"):
            status, ticket = post("/tickets", self.draft(user), user=user, key="shared")
            self.assertEqual(status, 201)
            self.assertEqual(ticket["user_id"], user)
            ids.add(ticket["ticket_id"])
        self.assertEqual(len(ids), 2)

    def test_invalid_draft(self):
        for changes in (
            {"service_id": "unknown"},
            {"priority": "P9"},
            {"subject": " "},
            {"tenant_id": "borealis"},
            {"user_id": "boris"},
        ):
            self.assertEqual(post("/ticket-proposals", {**DRAFT, **changes})[0], 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
