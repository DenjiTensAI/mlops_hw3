import json
import os
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class DomainTests(unittest.TestCase):
    def get(self, path, user=None, *, status=200, token=None):
        if user:
            token = os.environ[f"NIMBUS_TOKEN_{user.upper()}"]
        request = Request(f"http://127.0.0.1:8000{path}")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, status)
            if status == 401:
                self.assertEqual(response.headers.get("WWW-Authenticate"), "Bearer")
            return json.load(response)

    def test_auth_required(self):
        for path in ("/account", "/services/upload/status", "/tickets/T100"):
            with self.subTest(path=path):
                self.get(path, status=401)
                self.get(path, status=401, token="invalid-token")

    def test_accounts(self):
        for user in ("alice", "anton", "olga"):
            account = self.get("/account", user)
            self.assertEqual(account["tenant_id"], "aurora")
            self.assertEqual(account["plan"], "Team")
        boris = self.get("/account", "boris")
        self.assertEqual(boris["tenant_id"], "borealis")
        self.assertEqual(boris["plan"], "Business")

    def test_status_uses_account_region(self):
        eu = self.get("/services/upload/status?region=us", "alice")
        self.assertEqual(
            (eu["region"], eu["status"], eu["incident_id"]), ("eu", "degraded", "INC-17")
        )
        us = self.get("/services/upload/status", "boris")
        self.assertEqual(
            (us["region"], us["status"], us["incident_id"]), ("us", "operational", None)
        )
        self.assertEqual(self.get("/services/auth/status", "boris")["incident_id"], "INC-23")
        self.get("/services/search/status", "anton")

    def test_unknown_service(self):
        self.get("/services/unknown/status", "alice", status=422)

    def test_owner_can_read_ticket(self):
        for user, ticket_id in (("alice", "T100"), ("anton", "T101"), ("boris", "T200")):
            ticket = self.get(f"/tickets/{ticket_id}", user)
            self.assertEqual(ticket["ticket_id"], ticket_id)
            self.assertEqual(ticket["user_id"], user)
            self.assertNotIn("idempotency_key", ticket)

    def test_other_tickets_look_missing(self):
        missing = self.get("/tickets/not-found", "alice", status=404)
        self.assertEqual(missing, {"detail": "Ticket not found"})
        for user, ticket_id in (("alice", "T101"), ("alice", "T200"), ("olga", "T101")):
            with self.subTest(user=user, ticket_id=ticket_id):
                self.assertEqual(self.get(f"/tickets/{ticket_id}", user, status=404), missing)

    def test_query_cannot_change_identity(self):
        params = "?user_id=boris&tenant_id=borealis"
        self.assertEqual(self.get("/account" + params, "alice")["tenant_id"], "aurora")
        self.get("/tickets/T200" + params, "alice", status=404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
