import unittest
from unittest.mock import patch

import mongomock
from api import create_app


class PublicTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().vani_public
        self.client = create_app(self.db, dict(
            SITE_HOST="example.org", TURNSTILE_SECRET="test",
            TWILIO_ACCOUNT_SID="test", TWILIO_AUTH_TOKEN="test",
            TWILIO_VERIFY_SERVICE_SID="test")).test_client()
        self.data = dict(phone="+919876543210", challenge="test", code="123456")

    @patch("api.requests.post")
    def test_request(self, post):
        post.return_value.status_code = 200
        post.return_value.json.side_effect = [
            dict(success=True, hostname="example.org"), dict(status="pending"),
            dict(success=True, hostname="example.org"), dict(status="pending"),
            dict(status="approved"), dict(status="approved")]
        def send(path):
            return self.client.post("/api/" + path, json=self.data).status_code
        self.assertEqual(send("code"), 200)
        self.assertEqual(send("code"), 429)
        self.assertEqual(send("request"), 403)
        self.assertEqual(self.db.requests.count_documents({}), 0)
        self.assertEqual(send("request"), 200)
        self.assertEqual(send("request"), 200)
        self.assertEqual(self.db.requests.count_documents({}), 1)

    def test_private(self):
        for path in ("desk", "records", "storage", "staff", "manual", "ask"):
            self.assertEqual(self.client.get("/api/" + path).status_code, 404)
            self.assertEqual(self.client.post("/api/" + path).status_code, 404)
        self.assertEqual(self.client.post("/api/code", json={}).status_code, 400)

