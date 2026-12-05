import importlib.util
import json
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "redact", Path(__file__).resolve().parent.parent / "scripts" / "capture" / "redact.py")
redact = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(redact)

FIELD = "abcdef01-2222-3333-4444-5555aaaa5555"


class RedactTest(unittest.TestCase):
    def setUp(self):
        self.r = redact.Redactor()

    def test_values_are_hidden_and_links_survive(self):
        upload = self.r.value({"file_url": "https://files.avy.se/u/abc123def456?sig=s3cr3t"})
        create = self.r.value({"form_type_id": 24, "fields": {FIELD: [
            {"value": "https://files.avy.se/u/abc123def456?sig=s3cr3t"},
            {"value": "AVYMAP leaking tap"},
            {"value": "Synthetic Person"}]}})
        out = json.dumps([upload, create])
        for secret in ("abc123def456", "s3cr3t", "Synthetic Person", FIELD):
            self.assertNotIn(secret, out)
        self.assertEqual(create["form_type_id"], 24)
        values = [v["value"] for v in next(iter(create["fields"].values()))]
        self.assertEqual(values[0], upload["file_url"])
        self.assertEqual(values[1], "AVYMAP leaking tap")

    def test_tokens_headers_and_ids(self):
        self.assertEqual(self.r.value({"token": "eyJa.eyJb.c2ln"}), {"token": "<jwt>"})
        headers = self.r.headers({"Authorization": "Bearer x", "X-API-KEY": "k",
                                  "Content-Type": "application/json"})
        self.assertEqual(headers["authorization"], "<redacted>")
        self.assertEqual(headers["x-api-key"], "<redacted>")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertNotIn(str(10 ** 11), json.dumps(self.r.value({"n": 10 ** 11})))
        url = self.r.url("https://api.avy.se/api/v2/contact-form/type/24/external/123456%3A7")
        self.assertIn("/api/v2/contact-form/type/24/external/<str", url)

    def test_safe_vocabulary_is_kept(self):
        got = self.r.value({"type": "textarea", "source": "x_description", "title": "Synthetic"})
        self.assertEqual((got["type"], got["source"]), ("textarea", "x_description"))
        self.assertNotEqual(got["title"], "Synthetic")

    def test_error_messages_stay_readable_without_ids(self):
        got = self.r.error(self.r.value({"error": "required", "field": "FormTypeID",
                                         "status": "case not found for id: 123456%3A7 a@b.se"}))
        self.assertEqual((got["error"], got["field"]), ("required", "FormTypeID"))
        self.assertEqual(got["status"], "case not found for id: # #")

    def test_only_case_submission_is_blocked(self):
        self.assertTrue(redact.is_submit("POST", "api.avy.se", "/api/v2/contact-form"))
        self.assertTrue(redact.is_submit("POST", "api.avy.se", "/api/v1/contact-form?x=1"))
        for method, path in (("GET", "/api/v2/contact-form"), ("POST", "/api/v1/file/upload"),
                             ("POST", "/api/v1/auth/switch-lease-contract")):
            self.assertFalse(redact.is_submit(method, "api.avy.se", path))

    def test_the_chat_submit_message_is_blocked_too(self):
        path = "/api/v1/chatbot/message-v2/abc"
        for body in (b'{"message": "Submit"}', b'{"message": "submit"}'):
            self.assertTrue(redact.is_submit("POST", "api.avy.se", path, body))
        for body in (b'{"message": "Nej"}', b'{"message": 1}', b"not json", b"[]", b""):
            self.assertFalse(redact.is_submit("POST", "api.avy.se", path, body))

    def test_streamed_replies_keep_structure(self):
        body = (b'event: message\ndata: {"message_type": "DISPATCH", "text": "Synthetic reply"}\n\n'
                b'data: {"message_type": "CHAT_ANSWER", "n": 1}\n')
        got = self.r.body(body, "text/event-stream")["stream"]
        self.assertEqual(got[0], "message")
        self.assertEqual([e["message_type"] for e in got[1:]], ["DISPATCH", "CHAT_ANSWER"])
        self.assertNotIn("Synthetic", json.dumps(got))
        self.assertEqual(self.r.body(b"plain words", "text/plain")["opaque"], "text/plain")

    def test_multipart_keeps_part_names_only(self):
        body = (b'--B\r\nContent-Disposition: form-data; name="file"; filename="home.jpg"\r\n'
                b"Content-Type: image/jpeg\r\n\r\nBINARY\r\n"
                b'--B\r\nContent-Disposition: form-data; name="owner"\r\n\r\nSynthetic\r\n--B--\r\n')
        got = self.r.body(body, "multipart/form-data; boundary=B")["multipart"]
        self.assertEqual([p["name"] for p in got], ["file", "owner"])
        self.assertEqual((got[0]["filename_ext"], got[0]["bytes"]), (".jpg", 6))
        self.assertNotIn("Synthetic", json.dumps(got))


if __name__ == "__main__":
    unittest.main()
