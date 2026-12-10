import copy
import email.message
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from avy import ApiError, build_fields, call, main
from test_media import SECRET, exif, jpeg

# A different landlord / integration family (Lime) with the same shape as
# other integrations but no Vitec names or UUIDs.
LIME_SCHEMA = {
    "fields": [
        {"uuid": "lime-object-uuid", "source": "lime_object", "label": "Objekt",
         "type": "select", "required": True,
         "options": [{"uuid": "LIME-OBJ-1", "external_id": "obj-1",
                      "option": "Fastighet A"}]},
        {"uuid": "lime-room-uuid", "source": "lime_room", "label": "Utrymme",
         "type": "select", "required": True,
         "parent_field_uuid": "lime-object-uuid",
         "options": [{"uuid": "LIME-RUM-1", "external_id": "rum-1",
                      "option": "Kök", "parent_option_uuid": "LIME-OBJ-1"}]},
        {"uuid": "lime-type-uuid", "source": "lime_helpdesktype2", "label": "Typ",
         "type": "select", "required": True,
         "parent_field_uuid": "lime-room-uuid",
         "options": [{"uuid": "LIME-TYPE-1", "external_id": "typ-1",
                      "option": "Vattenläcka",
                      "parent_option_uuid": "LIME-RUM-1"}]},
        {"uuid": "lime-key-uuid", "source": "lime_key", "label": "Nyckel",
         "type": "select", "required": True,
         "options": [{"uuid": "", "option": "Ja"}, {"uuid": "", "option": "Nej"}]},
        {"uuid": "lime-desc-uuid", "source": "lime_description",
         "label": "Beskrivning", "type": "textarea", "required": True},
        {"uuid": "lime-files-uuid", "source": "lime_files", "type": "file",
         "required": False},
    ]
}

# A required child whose parent field is optional. The ancestor must still be
# resolved (and can be overridden) so the child has a parent option value.
OPTIONAL_ANCESTOR_SCHEMA = {
    "fields": [
        {"uuid": "opt-parent", "source": "demo_object", "label": "Objekt",
         "type": "select", "required": False,
         "options": [{"uuid": "OBJ-A", "option": "House A"},
                     {"uuid": "OBJ-B", "option": "House B"}]},
        {"uuid": "child-room", "source": "demo_room", "label": "Rum",
         "type": "select", "required": True,
         "parent_field_uuid": "opt-parent",
         "options": [{"uuid": "ROOM-A", "external_id": "room-a",
                      "option": "Kitchen", "parent_option_uuid": "OBJ-A"},
                     {"uuid": "ROOM-B", "external_id": "room-b",
                      "option": "Bath", "parent_option_uuid": "OBJ-B"}]},
    ]
}

def payload_from(output):
    """Return the JSON object printed after case-create's label summary."""
    match = re.search(r"^\{", output, re.MULTILINE)
    if not match:
        raise AssertionError(f"No payload in output: {output!r}")
    return json.loads(output[match.start():])


class BuildFieldsTests(unittest.TestCase):
    def test_override_must_name_a_known_field(self):
        with self.assertRaises(SystemExit):
            build_fields(LIME_SCHEMA, "text", overrides={"missing-field": "value"})

    def test_override_must_match_an_option(self):
        with self.assertRaises(SystemExit):
            build_fields(LIME_SCHEMA, "text",
                         overrides={"lime-room-uuid": "does-not-exist"})

    def test_never_guesses_between_options(self):
        with self.assertRaisesRegex(SystemExit, "2 options fit: 'House A', 'House B'"):
            build_fields(OPTIONAL_ANCESTOR_SCHEMA, "text")

    def test_resolves_optional_parent_and_filters_children(self):
        for overrides, expected in [
            ({"opt-parent": "House A"}, {"opt-parent": "OBJ-A", "child-room": "ROOM-A"}),
            ({"opt-parent": "House B", "child-room": "room-b"},
             {"opt-parent": "OBJ-B", "child-room": "ROOM-B"}),
        ]:
            with self.subTest(overrides=overrides):
                self.assertEqual(build_fields(OPTIONAL_ANCESTOR_SCHEMA, "text", overrides=overrides),
                                 expected)

    def test_cycles_fail(self):
        schema = {"fields": [
            {"uuid": "a", "required": True, "parent_field_uuid": "b"},
            {"uuid": "b", "parent_field_uuid": "a"},
        ]}
        with self.assertRaisesRegex(SystemExit, "Circular"):
            build_fields(schema, "text")

    def test_explicit_positive_key_answer(self):
        fields = build_fields(LIME_SCHEMA, "text", key_answer="Ja")
        self.assertEqual(fields["lime-key-uuid"], "Ja")

    def test_invalid_key_answer_fails(self):
        with self.assertRaises(SystemExit):
            build_fields(LIME_SCHEMA, "text", key_answer="Kanske")

    def test_missing_negative_key_option_never_defaults_to_yes(self):
        schema = {"fields": [{"uuid": "key-question", "source": "other", "required": True,
                              "type": "select", "options": [{"option": "Ja"}]}]}
        with self.assertRaises(SystemExit):
            build_fields(schema, "text")

    def test_required_attachment_needs_an_explicit_value(self):
        schema = {"fields": [{"uuid": "attachment", "source": "lime_key_files",
                              "type": "file", "required": True}]}
        with self.assertRaisesRegex(SystemExit, "--set attachment="):
            build_fields(schema, "Sink is leaking")
        self.assertEqual(build_fields(schema, "text", overrides={"attachment": "file-id"}),
                         {"attachment": "file-id"})


class CliTests(unittest.TestCase):
    CASE_ARGS = ("case-create", "Sink is leaking", "--type", "7")

    def run_cli(self, argv, schema=LIME_SCHEMA, response=None):
        calls = []

        def fake_call(method, path, body=None, **kwargs):
            calls.append((method, path, body))
            if method == "GET" and path.startswith("/v2/contact-form/type/"):
                return schema
            return response if response is not None else {"ok": True}

        out, err = io.StringIO(), io.StringIO()
        with mock.patch("avy.call", side_effect=fake_call), \
                mock.patch("sys.argv", ["avy.py", *argv]), \
                redirect_stdout(out), redirect_stderr(err):
            main()
        return out.getvalue(), err.getvalue(), calls

    def test_case_posts_only_after_confirmation(self):
        dry_out, err, calls = self.run_cli(self.CASE_ARGS)
        self.assertEqual(calls, [
            ("GET", "/v2/contact-form/type/7?include_options=true", None),
        ])
        self.assertIn("DRY RUN", dry_out + err)
        expected = payload_from(dry_out)
        self.assertEqual(expected, {
            "form_type_id": 7,
            "fields": {
                "lime-object-uuid": [{"value": "LIME-OBJ-1"}],
                "lime-room-uuid": [{"value": "LIME-RUM-1"}],
                "lime-type-uuid": [{"value": "LIME-TYPE-1"}],
                "lime-key-uuid": [{"value": "Nej"}],
                "lime-desc-uuid": [{"value": "Sink is leaking"}],
            },
        })

        out, _, calls = self.run_cli((*self.CASE_ARGS, "--confirm"),
                                     response={"id": 42})
        self.assertEqual(calls[0][0], "GET")
        self.assertEqual(calls[1], ("POST", "/v2/contact-form", expected))
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(out), {"id": 42})

    def test_case_set_canonicalizes_options_and_includes_optional(self):
        out, _, _ = self.run_cli((*self.CASE_ARGS,
                                  "--set", "lime-object-uuid=Fastighet A",
                                  "--set", "lime-room-uuid=rum-1",
                                  "--set", "lime-type-uuid=LIME-TYPE-1",
                                  "--set", "lime-files-uuid=attachment-1"))
        fields = payload_from(out)["fields"]
        self.assertEqual(fields["lime-object-uuid"], [{"value": "LIME-OBJ-1"}])
        self.assertEqual(fields["lime-room-uuid"], [{"value": "LIME-RUM-1"}])
        self.assertEqual(fields["lime-type-uuid"], [{"value": "LIME-TYPE-1"}])
        self.assertEqual(fields["lime-files-uuid"], [{"value": "attachment-1"}])

    def test_case_set_incompatible_option_fails(self):
        with self.assertRaises(SystemExit):
            self.run_cli((*self.CASE_ARGS,
                          "--set", "opt-parent=House B",
                          "--set", "child-room=Kitchen"),
                         schema=OPTIONAL_ANCESTOR_SCHEMA)

    def test_raw_write_is_dry_run_without_confirm(self):
        out, err, calls = self.run_cli(
            ("raw", "POST", "/v1/auth/example?private=fixture-query",
             "--body", '{"code": "fixture-code"}'))
        self.assertEqual(calls, [])
        self.assertIn("DRY RUN", out + err)
        self.assertNotIn("fixture-query", out + err)
        self.assertNotIn("fixture-code", out + err)

    def test_raw_write_with_confirm_posts(self):
        out, _, calls = self.run_cli(
            ("raw", "POST", "/v2/contact-form", "--body", '{"form_type_id": 7}',
             "--confirm"),
            response={"id": 42})
        self.assertEqual(calls, [
            ("POST", "/v2/contact-form", {"form_type_id": 7}),
        ])
        self.assertEqual(json.loads(out), {"id": 42})

    def test_set_accepts_source_or_label(self):
        out, _, _ = self.run_cli((*self.CASE_ARGS, "--set", "lime_room=Kök", "--set", "typ=Vattenläcka"))
        self.assertIn("Typ: Vattenläcka", out)
        with self.assertRaisesRegex(SystemExit, "Unknown field"):
            self.run_cli((*self.CASE_ARGS, "--set", "nope=1"))

    def test_case_options_filters_by_parent_and_search(self):
        out, _, _ = self.run_cli(("case-options", "--type", "7"), schema=OPTIONAL_ANCESTOR_SCHEMA)
        self.assertEqual(json.loads(out)[1]["choose_first"], "Objekt")
        out, _, _ = self.run_cli(("case-options", "--type", "7", "--set", "Objekt=House B",
                                  "--search", "bat"), schema=OPTIONAL_ANCESTOR_SCHEMA)
        self.assertEqual(json.loads(out)[1]["options"], ["Bath"])

    def test_attach_uploads_only_after_confirmation_and_validation(self):
        with tempfile.NamedTemporaryFile(suffix=".png") as photo:
            photo.write(b"synthetic-bytes")
            photo.flush()
            argv = (*self.CASE_ARGS, "--attach", photo.name)
            out, _, calls = self.run_cli(argv)
            self.assertEqual([c[0] for c in calls], ["GET"])
            self.assertIn("<upload of ", out)
            link = {"file_url": "https://files.invalid/synthetic"}
            _, _, calls = self.run_cli((*argv, "--confirm"), response=link)
            self.assertEqual([c[1] for c in calls][1:], ["/v1/file/upload", "/v2/contact-form"])
            self.assertIn(b'name="file"', calls[1][2])
            self.assertIn(b"synthetic-bytes", calls[1][2])
            self.assertEqual(calls[2][2]["fields"]["lime-files-uuid"], [{"value": link["file_url"]}])
            self.assertEqual(calls[2][2]["fields"]["lime-desc-uuid"],
                             [{"value": f"Sink is leaking\n\nAttachment 1: {link['file_url']}"}])
            with self.assertRaises(SystemExit):
                self.run_cli((*argv, "--set", "typ=missing", "--confirm"))
            with self.assertRaisesRegex(SystemExit, "file field"):
                self.run_cli((*argv, "--confirm"), schema=OPTIONAL_ANCESTOR_SCHEMA)
        with self.assertRaisesRegex(SystemExit, "Cannot read"):
            self.run_cli((*self.CASE_ARGS, "--attach", "/nonexistent/photo.png", "--confirm"))

    def test_upload_and_case_create_strip_photo_metadata(self):
        link = {"file_url": "https://files.invalid/synthetic"}
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            photo.write(jpeg(exif("<", 1)))
            photo.flush()
            for argv in (("upload", photo.name), (*self.CASE_ARGS, "--attach", photo.name)):
                with self.subTest(argv[0]):
                    _, err, calls = self.run_cli((*argv, "--confirm"), response=link)
                    body = next(c[2] for c in calls if c[1] == "/v1/file/upload")
                    self.assertIn(jpeg(), body)
                    self.assertNotIn(SECRET, body)
                    self.assertIn("metadata removed", err)

    def test_upload_and_case_create_refuse_uncleanable_photos(self):
        with tempfile.NamedTemporaryFile(suffix=".avif") as photo:
            photo.write(b"\x00\x00\x00\x18ftypavif" + SECRET)
            photo.flush()
            for argv in (("upload", photo.name), (*self.CASE_ARGS, "--attach", photo.name)):
                for extra in ((), ("--confirm",)):
                    with self.subTest(argv[0], extra=extra), mock.patch("avy.call") as request, \
                            mock.patch("sys.argv", ["avy.py", *argv, *extra]), \
                            self.assertRaisesRegex(SystemExit, "convert it to JPEG"):
                        main()
                    request.assert_not_called()

    def test_lease_switch_saves_the_new_token(self):
        leases = [{"lease_contract_id": 1, "property_object_type": "apartment"},
                  {"lease_contract_id": 2, "property_object_type": "garage"}]
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "token.json"
            store.write_text(json.dumps({"token": "old", "activated": True}))
            calls = []

            def fake_call(method, path, body=None, **kwargs):
                calls.append((method, path, body))
                return leases if method == "GET" else {"token": "new"}

            for extra in ((), ("--confirm",)):
                with mock.patch("avy.call", side_effect=fake_call), mock.patch("avy.TOKEN_FILE", store), \
                        mock.patch("sys.argv", ["avy.py", "lease-switch", "apartment", *extra]), \
                        redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                    main()
                self.assertNotIn('"new"', out.getvalue())
            self.assertEqual([c[0] for c in calls], ["GET", "GET", "POST"])
            self.assertEqual(calls[-1][2], {"lease_contract_id": 1})
            self.assertEqual(json.loads(store.read_text()), {"token": "new", "activated": True})
            self.assertEqual(store.stat().st_mode & 0o777, 0o600)

    def test_raw_lease_switch_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "lease-switch"):
            self.run_cli(("raw", "POST", "/v1/auth/switch-lease-contract", "--confirm"))

    def test_new_writes_are_dry_runs(self):
        with tempfile.NamedTemporaryFile() as photo:
            for argv in (("upload", photo.name), ("email-login", "a@example.invalid"),
                         ("email-login", "a@example.invalid", "--code", "123456")):
                _, err, calls = self.run_cli(argv)
                self.assertEqual(calls, [])
                self.assertIn("DRY RUN", err)

    def test_case_detail_keeps_the_colon(self):
        _, _, calls = self.run_cli(("case", "12:3", "--type", "7"))
        self.assertEqual(calls[0][1], "/v2/contact-form/type/7/external/12:3")

    def test_raw_read_methods_need_no_confirm(self):
        for method in ("GET", "HEAD", "OPTIONS"):
            with self.subTest(method=method):
                out, _, calls = self.run_cli(
                    ("raw", method, "/v1/features"), response={"flags": []})
                self.assertEqual(calls, [(method, "/v1/features", None)])
                self.assertEqual(json.loads(out), {"flags": []})


class FakeChat:
    """A synthetic Avy form chat, shaped like the live replies.

    It asks LIME_SCHEMA in ``order`` and shows a summary. ``change`` edits any
    outgoing question, to model a server that does something unexpected.
    """

    ORDER = ("lime-object-uuid", "lime-room-uuid", "lime-type-uuid",
             "lime-desc-uuid", "lime-key-uuid", "lime-files-uuid")

    def __init__(self, order=ORDER, change=None, submit=None, form_types=None,
                 skip="Skip", button="Submit"):
        self.fields = {f["uuid"]: f for f in LIME_SCHEMA["fields"]}
        self.skip, self.button = skip, button
        self.order, self.change, self.submit = order, change, submit
        self.form_types = form_types
        self.calls, self.sent, self.answers, self.uploads = [], [], [], 0
        self.bodies = []

    def __call__(self, method, path, body=None, **kwargs):
        self.calls.append((method, path))
        if path == "/v2/contact-form/type":
            return self.form_types
        if path.startswith("/v2/contact-form/type/"):
            return LIME_SCHEMA
        if path == "/v1/file/upload":
            self.bodies.append(body)
            self.uploads += 1
            return {"file_url": f"https://files.invalid/{self.uploads}.jpg"}
        if path == "/v1/chatbot/start-conversation":
            return {"conversation_id": "chat-1", "messages": [self.question()]}
        assert path == "/v1/chatbot/message-v2/chat-1", path
        message = json.loads(body)["message"]
        self.sent.append(message)
        if len(self.answers) == len(self.order):
            if isinstance(self.submit, Exception):
                raise self.submit
            return self.submit or [{"messages": [], "conversation_disabled": True}]
        self.answers.append(message)
        placeholder = {"messages": [{"text": "", "message_type": "CHAT_ANSWER"}]}
        return [placeholder, {"messages": [self.question()]}]

    def question(self):
        if len(self.answers) == len(self.order):
            question = self.summary()
        else:
            field = self.fields[self.order[len(self.answers)]]
            label = field.get("label") or field["source"]
            question = {"text": label, "required": field["required"]}
            if field["type"] == "select":
                question["message_type"] = "CHAT_ANSWER_OPTIONS"
                question["options"] = [
                    {"text": o["option"], "data": {"field_uuid": field["uuid"], "value": o["option"],
                                                   "external_id": o.get("external_id", "")}}
                    for o in field["options"]]
            elif field["type"] == "file":
                question["message_type"] = "CHAT_ANSWER_FILE"
                question["options"] = [{"text": self.skip, "option_type": "CHOICE"}]
            else:
                question["message_type"] = "QUESTION"
        question = copy.deepcopy(question)
        if self.change:
            self.change(question)
        return question

    def summary(self):
        text = "Here is a summary.\n\n"
        for uuid, answer in zip(self.order, self.answers):
            field = self.fields[uuid]
            label = field.get("label") or field["source"]
            if field["type"] != "file":
                text += f"**{label}**: {answer}\n\n"
            elif answer == self.skip:
                text += f"**{label}**: -\n\n"
            else:
                images = "".join(f"![Image](<{link}>)\n" for link in answer[1:-1].split(", "))
                text += f"**{label}**: \n\n{images}\n"
        return {"text": text, "message_type": "CHAT_ANSWER_OPTIONS", "confirmation_required": True,
                "options": [{"text": self.button, "data": {"submit_value": "submit"}}]}


def on_summary(edit):
    return lambda q: edit(q) if q.get("confirmation_required") else None


def on_question(text, edit):
    return lambda q: edit(q) if q.get("text") == text else None


def rewrite(old, new):
    return on_summary(lambda q: q.update(text=q["text"].replace(old, new)))


class CaseChatTests(unittest.TestCase):
    ARGS = ("case-chat", "Det läcker under diskbänken.", "--type", "7")

    def chat(self, *extra, server=None, argv=ARGS):
        server = server or FakeChat()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("avy.call", side_effect=server), \
                mock.patch("sys.argv", ["avy.py", *argv, *extra]), \
                redirect_stdout(out), redirect_stderr(err):
            main()
        return out.getvalue(), server

    def test_dry_run_only_reads(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            out, server = self.chat("--attach", photo.name)
        self.assertEqual(server.calls, [("GET", "/v2/contact-form/type/7?include_options=true")])
        self.assertIn("DRY RUN", out)
        self.assertIn("Utrymme: Kök", out)
        self.assertIn("<upload of ", out)

    def test_to_summary_answers_what_is_asked_and_stops(self):
        order = ("lime-key-uuid", "lime-desc-uuid", "lime-object-uuid",
                 "lime-room-uuid", "lime-type-uuid", "lime-files-uuid")
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            out, server = self.chat("--attach", photo.name, "--to-summary",
                                    server=FakeChat(order=order))
        self.assertEqual(server.sent, ["Nej", "Det läcker under diskbänken.", "Fastighet A",
                                       "Kök", "Vattenläcka", "[https://files.invalid/1.jpg]"])
        self.assertFalse(json.loads(out)["submitted"])

    def test_confirm_sends_submit_once_and_last(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            out, server = self.chat("--attach", photo.name, "--attach", photo.name, "--confirm")
        self.assertEqual(server.sent[-2:], ["[https://files.invalid/1.jpg, https://files.invalid/2.jpg]",
                                            "Submit"])
        self.assertEqual(server.sent.count("Submit"), 1)
        self.assertTrue(json.loads(out)["submitted"])

    def test_photos_are_uploaded_without_metadata(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            photo.write(jpeg(exif("<", 1)))
            photo.flush()
            _, server = self.chat("--attach", photo.name, "--to-summary")
        self.assertIn(jpeg(), server.bodies[0])
        self.assertNotIn(SECRET, server.bodies[0])

    def test_video_is_uploaded_compressed_as_mp4(self):
        with tempfile.NamedTemporaryFile(suffix=".MOV") as video:
            video.write(b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  " + SECRET)
            video.flush()
            small = b"\x00\x00\x00\x14ftypisom\x00\x00\x00\x00isom"
            with mock.patch("avy_media.compress_video", return_value=small) as convert:
                _, server = self.chat("--attach", video.name, "--to-summary")
        convert.assert_called_once()
        self.assertIn(b'.mp4"\r\nContent-Type: video/mp4', server.bodies[0])
        self.assertIn(small, server.bodies[0])
        self.assertNotIn(SECRET, server.bodies[0])

    def test_uncleanable_photo_stops_before_any_request(self):
        with tempfile.NamedTemporaryFile(suffix=".avif") as photo:
            photo.write(b"\x00\x00\x00\x18ftypavif" + SECRET)
            photo.flush()
            for extra in ((), ("--to-summary",), ("--confirm",)):
                server = FakeChat()
                with self.assertRaisesRegex(SystemExit, "convert it to JPEG"):
                    self.chat("--attach", photo.name, *extra, server=server)
                self.assertEqual(server.calls, [])

    def test_heic_photo_is_converted_and_uploaded_as_clean_jpeg(self):
        with tempfile.NamedTemporaryFile(suffix=".HEIC") as photo:
            photo.write(b"\x00\x00\x00\x14ftypheic\x00\x00\x00\x00mif1" + SECRET)
            photo.flush()
            with mock.patch("avy_media.heif_to_jpeg", return_value=jpeg(exif("<", 6))) as convert:
                _, server = self.chat("--attach", photo.name, "--to-summary")
        convert.assert_called_once()
        self.assertTrue(server.bodies[0].count(b"\xff\xd8"))
        self.assertNotIn(SECRET, server.bodies[0])
        self.assertIn(b'.jpg"', server.bodies[0])
        self.assertIn(b"Content-Type: image/jpeg", server.bodies[0])

    def test_without_attachment_the_file_question_is_skipped(self):
        _, server = self.chat("--confirm")
        self.assertEqual(server.sent[-2:], ["Skip", "Submit"])
        self.assertEqual(server.uploads, 0)

    def test_skip_and_submit_are_found_by_structure_in_any_language(self):
        for skip, button in (("Hoppa över", "Skicka"), ("Ohita", "Lähetä")):
            with self.subTest(button):
                out, server = self.chat("--confirm", server=FakeChat(skip=skip, button=button))
                self.assertEqual(server.sent[-2:], [skip, button])
                self.assertEqual(server.sent.count(button), 1)
                self.assertTrue(json.loads(out)["submitted"])

    def test_unclear_skip_or_button_stops_before_submit(self):
        two_skips = on_question("lime_files", lambda q: q["options"].append({"text": "Senare"}))
        required = on_question("lime_files", lambda q: q.update(required=True))
        no_value = on_summary(lambda q: q["options"][0].pop("data"))
        blank = on_summary(lambda q: q["options"][0].update(text=" "))
        for change, message in ((two_skips, "no answer"), (required, "no answer"),
                                (no_value, "only button is not Submit"),
                                (blank, "only button is not Submit")):
            with self.subTest(message):
                server = FakeChat(change=change, skip="Hoppa över", button="Skicka")
                with self.assertRaisesRegex(SystemExit, f"(?s){message}.*Submit was not sent"):
                    self.chat("--confirm", server=server)
                self.assertNotIn("Skicka", server.sent)

    def test_only_confirm_ever_sends_submit(self):
        for extra in ((), ("--to-summary",)):
            _, server = self.chat(*extra)
            self.assertFalse([m for m in server.sent if m.casefold() == "submit"])
        with self.assertRaises(SystemExit):
            self.chat("--to-summary", "--confirm")

    def test_anything_unexpected_stops_before_submit(self):
        def option(**changes):
            def edit(q):
                twin = copy.deepcopy(q["options"][0])
                twin["data"].update(changes)
                q["options"].append(twin)
            return edit

        cases = {
            "Unexpected question": on_question("Beskrivning", lambda q: q.update(text="Telefon?")),
            "Unexpected question.*CHAT_ANSWER_OPTIONS": on_question(
                "Utrymme", lambda q: [o["data"].update(field_uuid="other") for o in q["options"]]),
            "2 different options": on_question("Utrymme", option(external_id="rum-2")),
            "0 different options": on_question("Typ", lambda q: q.update(
                options=[{**q["options"][0], "text": "Annat"}])),
            "not the option in the form": on_question(
                "Utrymme", lambda q: q["options"][0]["data"].update(external_id="rum-9")),
            "'Beskrivning' is not what was answered": rewrite("diskbänken", "handfatet"),
            "'Nyckel' is not what was answered": rewrite("**Nyckel**: Nej", "**Nyckel**: Ja"),
            "unexpected entry 'Telefon'": on_summary(
                lambda q: q.update(text=q["text"] + "**Telefon**: 0")),
            "'lime_files' is not what was answered": rewrite("files.invalid/1", "files.invalid/9"),
            "only button is not Submit": on_summary(lambda q: q["options"].append({"text": "Edit"})),
            "Unexpected reply": on_question("Typ", lambda q: q.update(
                text="", options=[], message_type="CHAT_ANSWER")),
        }
        with tempfile.NamedTemporaryFile(suffix=".jpg") as photo:
            for message, change in cases.items():
                with self.subTest(message):
                    server = FakeChat(change=change)
                    with self.assertRaisesRegex(SystemExit, f"(?s){message}.*Submit was not sent"):
                        self.chat("--attach", photo.name, "--confirm", server=server)
                    self.assertNotIn("Submit", server.sent)

    def test_repeated_or_missing_question_stops(self):
        for order, message in ((("lime-object-uuid", "lime-object-uuid"), "Unexpected question"),
                               (("lime-object-uuid",), "never asked")):
            server = FakeChat(order=order)
            with self.assertRaisesRegex(SystemExit, message):
                self.chat("--confirm", server=server)
            self.assertNotIn("Submit", server.sent)

    def test_submit_is_never_an_answer(self):
        server = FakeChat()
        with self.assertRaisesRegex(SystemExit, "cannot be answered"):
            self.chat("--confirm", server=server, argv=("case-chat", " SUBMIT ", "--type", "7"))
        self.assertEqual(server.sent, [])
        skip = on_question("lime_files", lambda q: q.update(options=[{"text": "Submit"}]))
        server = FakeChat(change=skip)
        with self.assertRaisesRegex(SystemExit, "no answer"):
            self.chat("--confirm", server=server)
        self.assertNotIn("Submit", server.sent)

    def test_failed_submit_is_not_retried(self):
        for submit, error in ((ApiError("Avy returned HTTP 500"), "Do not run this again"),
                              ([{"messages": []}], "did not close.*Do not run this again")):
            server = FakeChat(submit=submit)
            with self.assertRaisesRegex(SystemExit, error):
                self.chat("--confirm", server=server)
            self.assertEqual(server.sent.count("Submit"), 1)
            self.assertEqual(server.sent[-1], "Submit")

    def test_several_form_types_need_an_explicit_one(self):
        server = FakeChat(form_types=[{"form_type_id": 7, "name": "A"},
                                      {"form_type_id": 8, "name": "B"}])
        with self.assertRaisesRegex(SystemExit, "--type: 7 \\(A\\), 8"):
            self.chat(server=server, argv=("case-chat", "text"))


class EventStreamTests(unittest.TestCase):
    def test_call_reads_events_up_to_eof(self):
        class Reply(io.BytesIO):
            headers = email.message.Message()

        Reply.headers["Content-Type"] = "text/event-stream; charset=utf-8"
        reply = Reply('event: data\ndata: {"messages": []}\n\nevent: data\n'
                      'data: {"text": "Kök"}\n\nevent: EOF\n\ndata: {"late": 1}\n'.encode())
        opener = mock.Mock()
        opener.open.return_value = reply
        with mock.patch("urllib.request.build_opener", return_value=opener):
            self.assertEqual(call("POST", "/v1/chatbot/message-v2/x", {}, authenticated=False),
                             [{"messages": []}, {"text": "Kök"}])


if __name__ == "__main__":
    unittest.main()
