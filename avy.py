#!/usr/bin/env python3
"""Unofficial Avy resident CLI. Login requires your own BankID approval."""
import argparse
import base64
import datetime
import http.client
import json
import mimetypes
import os
import re
import secrets
import socket
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from avy_photo import MetadataError, heif_to_jpeg, is_heif, strip_metadata

API_BASE = os.environ.get("AVY_API_BASE", "https://api.avy.se/api").rstrip("/")
TOKEN_FILE = Path(os.environ.get("AVY_TOKEN_FILE", "~/.avy/token.json")).expanduser()
CAP_FILE = Path(os.environ.get("AVY_CAPABILITIES_FILE", "~/.avy/capabilities.json")).expanduser()
# Case, chat and upload calls go through the landlord's property system and are slow.
SLOW_PATHS = ("/contact-form", "/chatbot/", "/file/upload")
SWITCH_PATH = "/v1/auth/switch-lease-contract"
CHAT_START = "/v1/chatbot/start-conversation"
CHAT_MESSAGE = "/v1/chatbot/message-v2/"
# The chat files the case when it receives this answer to its summary.
SUBMIT_WORD = "submit"
# Answers the CLI refuses to send mid-chat. Only a guard: the summary's button is found by its
# submit_value, whatever its text, which follows the app's language ("Skicka" in Swedish).
SUBMIT_GUARD = {SUBMIT_WORD, "skicka", "send", "skicka in"}
SUMMARY_FIELD = re.compile(r"^\*\*(.+?)\*\*:", re.M)

KEY_HINTS = re.compile(r"(key|nyckel|access|tilltr[aä]de|(?:\b|_)other\b)", re.I)
READ_COMMANDS = {
    "profile": ("/v1/auth/profile", "current tenant profile"),
    "tenants": ("/v1/tenants", "tenancy / contract details"),
    "cases": ("/v2/contact-form", "list existing cases"),
    "case-types": ("/v2/contact-form/type", "list available case form types"),
    "leases": ("/v1/lease-contract", "list lease contracts (tenancies)"),
    "invoices": ("/v1/invoice", "list invoices"),
}


class ApiError(Exception):
    def __init__(self, message, body=None):
        super().__init__(message)
        self.body = body


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_token():
    try:
        token = json.loads(TOKEN_FILE.read_text())["token"]
        if isinstance(token, str) and token.strip():
            return token
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise SystemExit(f"No usable token in {TOKEN_FILE}. Run avy-login first.")


def _decode(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _events(lines):
    """Data payloads of a server-sent event stream, up to Avy's closing EOF event."""
    events, data = [], []
    for raw in lines:
        line = raw.decode(errors="replace").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
            continue
        if data:
            events.append(_decode("\n".join(data)))
            data = []
        if line.replace(" ", "") == "event:EOF":
            break
    if data:
        events.append(_decode("\n".join(data)))
    return events


def _response_body(response):
    if response.headers and response.headers.get_content_type() == "text/event-stream":
        return _events(response)
    return _decode(response.read().decode(errors="replace"))


def call(method, path, body=None, *, authenticated=True, content_type=None,
         accept="application/json"):
    if not path.startswith("/") or path.startswith("//"):
        raise SystemExit("API path must start with a single '/'")
    data = body if content_type else json.dumps(body).encode() if body is not None else None
    headers = {"Accept": accept}
    if authenticated:
        headers["Authorization"] = "Bearer " + get_token()
    if data is not None:
        headers["Content-Type"] = content_type or "application/json"
    timeout = 90 if any(part in path for part in SLOW_PATHS) else 20
    req = urllib.request.Request(API_BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
            return _response_body(resp)
    except urllib.error.HTTPError as exc:
        with exc:
            raise ApiError(f"Avy returned HTTP {exc.code}", _response_body(exc)) from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if isinstance(exc, socket.timeout) or isinstance(getattr(exc, "reason", None), socket.timeout):
            hint = "" if method in ("GET", "HEAD", "OPTIONS") else \
                " The write may still have happened; check before retrying."
            raise ApiError(f"Avy did not answer within {timeout} s.{hint}") from None
        raise ApiError("Could not reach the Avy API") from None


def emit(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _name(field):
    return field.get("label") or field.get("name") or field.get("source") or field["uuid"]


def _compatible(field, parent):
    return [o for o in field.get("options") or []
            if o.get("parent_option_uuid") in (None, "", parent)]


def _option_value(option):
    return option.get("uuid") or option.get("option") or ""


def _field_value(field, parent, description, key_answer, requested):
    label = _name(field)
    if not field.get("options"):
        kind = (field.get("type") or "").lower()
        if kind == "select":
            raise SystemExit(f"No options returned for {label!r}")
        if requested is None and kind == "file":
            raise SystemExit(f"Set {label!r} explicitly with --attach PATH or --set {field['uuid']}=VALUE")
        return description if requested is None else requested

    key_field = KEY_HINTS.search(" ".join(str(field.get(k, "")) for k in ("source", "label", "name")))
    answer = key_answer.strip().casefold()
    answers = {"nej", "no", "false", "n"} if answer == "nej" else {answer}
    matches = {}
    for option in _compatible(field, parent):
        text = option.get("option") or ""
        if requested is not None:
            if not any(v not in (None, "") and str(v) == requested
                       for v in (option.get("uuid"), option.get("external_id"), text)):
                continue
        elif key_field and text.strip().casefold() not in answers:
            continue
        if _option_value(option):
            matches.setdefault(_option_value(option), text)
    if len(matches) == 1:
        return next(iter(matches))
    if not matches:
        raise SystemExit(f"No matching option for {label!r}")
    listed = ", ".join(repr(t) for t in list(matches.values())[:15])
    more = f" and {len(matches) - 15} more" if len(matches) > 15 else ""
    raise SystemExit(f"Choose {label!r} with --set; {len(matches)} options fit: {listed}{more}. "
                     "See avy case-options.")


def resolve_overrides(schema, items):
    """Map --set FIELD=VALUE, where FIELD is a UUID, source, name or label."""
    resolved = {}
    for key, value in items:
        found = [f for f in schema["fields"] if f["uuid"] == key] or [
            f for f in schema["fields"]
            if key.casefold() in {str(f.get(k) or "").casefold() for k in ("source", "name", "label")}]
        if len(found) != 1:
            raise SystemExit(f"{'Ambiguous' if found else 'Unknown'} field: {key}")
        if found[0]["uuid"] in resolved:
            raise SystemExit(f"Field set twice: {key}")
        resolved[found[0]["uuid"]] = value
    return resolved


def field_options(schema, overrides, search=None):
    """List each select field's options that fit the choices made so far."""
    fields = {f["uuid"]: f for f in schema["fields"]}
    chosen = {}

    def choose(uuid, seen=()):
        if uuid in chosen or uuid in seen or uuid not in fields:
            return chosen.get(uuid)
        field = fields[uuid]
        parent = field.get("parent_field_uuid")
        parent_value = choose(parent, (*seen, uuid)) if parent else None
        if parent and parent_value is None:
            return None
        values = {_option_value(o): o for o in _compatible(field, parent_value)}
        wanted = overrides.get(uuid)
        if wanted is not None:
            values = {v: o for v, o in values.items()
                      if wanted in (o.get("uuid"), o.get("external_id"), o.get("option"))}
            if len(values) != 1:
                raise SystemExit(f"{_name(field)!r}: {wanted!r} does not name exactly one option")
        if len(values) == 1:
            chosen[uuid] = next(iter(values))
        return chosen.get(uuid)

    report = []
    for uuid, field in fields.items():
        if not field.get("options"):
            continue
        choose(uuid)
        parent = field.get("parent_field_uuid")
        entry = {"field": _name(field), "source": field.get("source")}
        if parent and choose(parent) is None:
            entry["choose_first"] = _name(fields[parent]) if parent in fields else parent
        else:
            options = _compatible(field, choose(parent) if parent else None)
            texts = dict.fromkeys(o.get("option") or "" for o in options)
            entry["options"] = [t for t in texts if not search or search.casefold() in t.casefold()]
            if uuid in chosen:
                entry["selected"] = next(o.get("option") for o in options
                                         if _option_value(o) == chosen[uuid])
        report.append(entry)
    return report


def build_fields(schema, description, key_answer="Nej", overrides=None):
    """Select required and explicitly overridden fields after their parents."""
    fields = {f["uuid"]: f for f in schema["fields"]}
    overrides = overrides or {}
    chosen, visiting = {}, set()

    def choose(uuid):
        if uuid in chosen:
            return chosen[uuid]
        if uuid in visiting:
            raise SystemExit("Circular parent fields in form schema")
        if uuid not in fields:
            raise SystemExit(f"Unknown field UUID: {uuid}")
        field = fields[uuid]
        visiting.add(uuid)
        parent = field.get("parent_field_uuid")
        chosen[uuid] = _field_value(field, choose(parent) if parent else None,
                                    description, key_answer, overrides.get(uuid))
        visiting.remove(uuid)
        return chosen[uuid]

    for uuid, field in fields.items():
        if field.get("required") or uuid in overrides:
            choose(uuid)
    for uuid in overrides.keys() - fields.keys():
        raise SystemExit(f"Unknown field UUID: {uuid}")
    return chosen


def select_form_type(explicit=None, *, only=False):
    """The explicit type, else the first visible one; only=True refuses to pick between several."""
    if explicit is not None:
        return explicit
    types = call("GET", "/v2/contact-form/type")
    visible = [t for t in types if t.get("show_in_ui", True)]
    if not visible:
        raise SystemExit("No visible case form types for this tenancy")
    if only and len(visible) > 1:
        listed = ", ".join(f"{t['form_type_id']} ({t.get('name')})" for t in visible)
        raise SystemExit(f"Choose a form with --type: {listed}")
    return visible[0]["form_type_id"]


def upload_file(path, content):
    """Upload an attachment and return its URL (readable by anyone who has it).

    ``content`` comes from prepare_attachments; ``path`` only names the file.
    """
    name = re.sub(r'[\r\n"\\]', "_", Path(path).name)
    if content.startswith(b"\xff\xd8") and Path(name).suffix.lower() not in (".jpg", ".jpeg"):
        name = Path(name).stem + ".jpg"  # a converted HEIC photo
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    boundary = "avy" + secrets.token_hex(16)
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {kind}\r\n\r\n")
    body = head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
    answer = call("POST", "/v1/file/upload", body,
                  content_type=f"multipart/form-data; boundary={boundary}")
    url = answer.get("file_url") if isinstance(answer, dict) else None
    if not url:
        raise SystemExit("Upload returned no file_url; nothing else was sent")
    return url


def prepare_attachments(paths):
    """Read each attachment and strip photo metadata; return {path: bytes to upload}.

    Run this before any request, so a file that cannot be cleaned stops the whole command.
    """
    for path in paths:
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            raise SystemExit(f"Cannot read attachment: {path}")
    files = {}
    for path in paths:
        content = Path(path).read_bytes()
        try:
            if is_heif(content):
                content = heif_to_jpeg(content)
                print(f"{Path(path).name}: HEIC converted to JPEG", file=sys.stderr)
            clean = strip_metadata(content)
        except MetadataError as exc:
            raise SystemExit(f"Cannot attach {path}: {exc}") from None
        files[path] = content if clean is None else clean
        note = ("not a JPEG or PNG, so it is uploaded unchanged, metadata included"
                if clean is None else "photo metadata removed before upload")
        print(f"{Path(path).name}: {note}", file=sys.stderr)
    return files


def switch_lease(selector, confirm):
    leases = call("GET", "/v1/lease-contract")
    if isinstance(leases, dict):
        leases = leases.get("lease_contracts") or []
    found = [l for l in leases if str(l.get("lease_contract_id")) == selector] or [
        l for l in leases if str(l.get("property_object_type", "")).casefold() == selector.casefold()]
    if len(found) != 1:
        raise SystemExit(f"{selector!r} matches {len(found)} leases; see avy leases")
    if not confirm:
        print("DRY RUN - session unchanged. --confirm switches to this lease and "
              "replaces the stored token.", file=sys.stderr)
        emit(found[0])
        return
    stored = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    # Switching revokes the current token, so prove the new one can be saved first.
    write_private_json(TOKEN_FILE, stored)
    answer = call("POST", SWITCH_PATH, {"lease_contract_id": found[0]["lease_contract_id"]})
    _store_session(answer, stored)
    emit({"switched_to": found[0]})


def _store_session(answer, stored=None):
    token = answer.get("token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise SystemExit("Avy returned no token; the stored session was not changed")
    write_private_json(TOKEN_FILE, {**(stored or {}), **answer})


def email_login(email, code, confirm):
    if not confirm:
        step = "check the code and replace the stored session" if code else "mail a login code"
        print(f"DRY RUN - nothing sent. --confirm will {step}.", file=sys.stderr)
    elif code is None:
        call("POST", "/v1/auth/email/auth", {"email": email}, authenticated=False)
        print("Code requested. Finish with: avy email-login EMAIL --code CODE --confirm")
    else:
        _store_session(call("POST", "/v1/auth/email/login",
                            {"email": email, "code": code}, authenticated=False))
        print(f"Logged in; session saved to {TOKEN_FILE}. Pick a tenancy with avy lease-switch.")


def create_case(args):
    attachments = args.attach
    files = prepare_attachments(attachments)
    form_id = select_form_type(args.type)
    schema = call("GET", f"/v2/contact-form/type/{form_id}?include_options=true")
    overrides = resolve_overrides(schema, _pairs(args.set))
    file_field = None
    if attachments:
        file_field = _attachment_field(schema, overrides)
        overrides[file_field] = "<pending upload>"
    fields = build_fields(schema, args.description, args.key, overrides)
    payload = {"form_type_id": form_id,
               "fields": {uuid: [{"value": value}] for uuid, value in fields.items()}}
    if not args.confirm:
        if file_field:
            _attach(schema, payload, args.description, file_field,
                    [f"<upload of {Path(p).name}>" for p in attachments])
        print("DRY RUN - nothing uploaded or submitted. Re-run with --confirm to create the case.\n")
        for field in schema["fields"]:
            uuid = field["uuid"]
            if uuid in payload["fields"]:
                labels = {_option_value(o): o.get("option") for o in field.get("options") or []}
                shown = [labels.get(v["value"], v["value"]) for v in payload["fields"][uuid]]
                print(f"  {_name(field)}: {', '.join(map(str, shown))}")
        print()
        emit(payload)
        return
    if file_field:
        # Check the description can carry links before anything is uploaded.
        _attach(schema, {"fields": dict(payload["fields"])}, args.description, file_field, attachments)
        _attach(schema, payload, args.description, file_field,
                [upload_file(p, files[p]) for p in attachments])
    emit(call("POST", "/v2/contact-form", payload))
    print("Sent. The case can take a while to appear in avy cases, and the reply may carry no "
          "case id. Do not submit it again.", file=sys.stderr)


def _attachment_field(schema, overrides):
    files = [f for f in schema["fields"] if _kind(f) == "file"]
    if len(files) != 1:
        raise SystemExit(f"--attach needs exactly one file field; this form has {len(files)}")
    if files[0]["uuid"] in overrides:
        raise SystemExit("Use either --attach or --set for the file field, not both")
    return files[0]["uuid"]


def _kind(field):
    kind = (field.get("type") or "").lower()
    if field.get("options") or kind == "select":
        return "select"
    return "file" if kind == "file" else "text"


def chat_plan(schema, description, key_answer, overrides, attachments):
    """Decide the answer to every form field before the chat is opened."""
    overrides = dict(overrides)
    fields = schema["fields"]
    file_field = _attachment_field(schema, overrides) if attachments else None
    if file_field:
        overrides[file_field] = "<pending upload>"
    elif any(_kind(f) == "file" and f["uuid"] in overrides for f in fields):
        raise SystemExit("The chat takes files only through --attach")
    text_areas = [f["uuid"] for f in fields
                  if (f.get("type") or "").lower() == "textarea" and f["uuid"] not in overrides]
    if len(text_areas) != 1:
        raise SystemExit(f"The description needs exactly one free textarea; this form has "
                         f"{len(text_areas)}. Fill the others with --set.")
    overrides[text_areas[0]] = description
    values = build_fields(schema, description, key_answer, overrides)

    plan = []
    for field in fields:
        uuid, kind, label = field["uuid"], _kind(field), _name(field)
        entry = {"uuid": uuid, "kind": kind, "label": label, "answer": None,
                 "external_ids": set(), "paths": attachments if uuid == file_field else []}
        plan.append(entry)
        if uuid not in values or kind == "file":
            continue
        if kind == "text":
            if uuid not in overrides:
                raise SystemExit(f"Set {label!r} with --set {uuid}=VALUE")
            entry["answer"] = values[uuid].strip()
        else:
            options = _compatible(field, values.get(field.get("parent_field_uuid")))
            text = next(o.get("option") for o in options if _option_value(o) == values[uuid])
            same = [o for o in options if o.get("option") == text]
            if len({_option_value(o) for o in same}) != 1:
                raise SystemExit(f"{label!r} has different options both labelled {text!r}; "
                                 "the chat cannot tell them apart")
            entry["answer"] = text
            entry["external_ids"] = {str(o["external_id"]) for o in same if o.get("external_id")}
        if not entry["answer"] or _is_submit(entry["answer"]):
            raise SystemExit(f"{label!r} cannot be answered with {entry['answer']!r} in the chat")
    return plan


def _is_submit(message):
    return message.strip().casefold() in SUBMIT_GUARD


def _post_message(conversation_id, message):
    # Headers as the app sends them: a JSON body labelled as text, answered by an event stream.
    return call("POST", CHAT_MESSAGE + urllib.parse.quote(conversation_id, safe=""),
                json.dumps({"message": message}, ensure_ascii=False).encode(),
                content_type="text/plain; charset=utf-8", accept="text/event-stream")


def _answer(conversation_id, message):
    """Send one answer to a question. This route can never file the case."""
    if _is_submit(message):
        raise SystemExit("Refusing to send Submit as an answer")
    return _post_message(conversation_id, message)


def _question(events):
    """The one thing Avy asks in a reply; anything else stops the chat."""
    asked = []
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        if event.get("conversation_disabled"):
            raise SystemExit("Avy closed the conversation unexpectedly; check avy cases")
        asked += [m for m in event.get("messages") or []
                  if m.get("text") or m.get("options") or m.get("message_type") != "CHAT_ANSWER"]
    if len(asked) != 1:
        raise SystemExit("Unexpected reply from the chat: "
                         + json.dumps(asked or events, ensure_ascii=False)[:600])
    return asked[0]


def _option_data(option):
    return option.get("data") or {}


def _asked_field(plan, question, done):
    """Identify the form field a question is about."""
    uuids = {_option_data(o).get("field_uuid") for o in question.get("options") or []} - {None, ""}
    kind = question.get("message_type")
    if uuids:
        found = [f for f in plan if kind == "CHAT_ANSWER_OPTIONS" and f["kind"] == "select"
                 and uuids == {f["uuid"]}]
    else:
        expected = {"QUESTION": "text", "CHAT_ANSWER_FILE": "file"}.get(kind)
        found = [f for f in plan if f["kind"] == expected and f["label"] == question.get("text")
                 and f["uuid"] not in done]
    if len(found) != 1 or found[0]["uuid"] in done:
        raise SystemExit(f"Unexpected question from the chat: {question.get('text')!r} ({kind})")
    return found[0]


def _reply_to(field, question):
    """Return the message for a question without attachments, and what the summary should show."""
    label, answer = field["label"], field["answer"]
    options = question.get("options") or []
    if answer is None:
        # An optional question's skip choice is its one option tied to no field; its text
        # follows the app's language ("Skip", "Hoppa över").
        skips = [str(o.get("text") or "") for o in options
                 if not _option_data(o).get("field_uuid")]
        if question.get("required") is False and len(skips) == 1 \
                and skips[0].strip() and not _is_submit(skips[0]):
            return skips[0], None
        raise SystemExit(f"The chat asks {label!r} and there is no answer; use --set or --attach")
    if field["kind"] == "select":
        offered = {(str(_option_data(o).get("external_id") or ""), _option_data(o).get("value"))
                   for o in options
                   if o.get("text") == answer and _option_data(o).get("field_uuid") == field["uuid"]}
        if len(offered) != 1:
            raise SystemExit(f"The chat offers {len(offered)} different options {answer!r} "
                             f"for {label!r}")
        external_id = next(iter(offered))[0]
        if external_id and field["external_ids"] and external_id not in field["external_ids"]:
            raise SystemExit(f"The chat's {answer!r} for {label!r} is not the option in the form")
    return answer, answer


def _section_matches(value, expected):
    if expected is None:
        return value == "-"  # how the summary shows a skipped question
    if isinstance(expected, str):
        return value == expected.strip()
    for link in expected:
        value, count = re.subn(r"!?\[[^\]]*\]\(<?" + re.escape(link) + r">?\)", "", value)
        if count != 1:
            return False
    return not value.strip()


def _check_summary(question, plan, asked):
    """Compare Avy's summary with what was answered; return the label of its submit button."""
    text = (question.get("text") or "").replace("\r\n", "\n")
    options = question.get("options") or []

    def differs(why):
        raise SystemExit(f"The summary differs from the answers: {why}\n\n{text}")

    missing = [f["label"] for f in plan
               if (f["answer"] is not None or f["paths"]) and f["uuid"] not in {a[0] for a in asked}]
    if missing:
        differs(f"never asked: {', '.join(missing)}")
    marks = list(SUMMARY_FIELD.finditer(text))
    ends = [m.start() for m in marks[1:]] + [len(text)]
    sections = [(m.group(1).strip(), text[m.end():end].strip()) for m, end in zip(marks, ends)]
    labels = {f["uuid"]: f["label"].strip() for f in plan}
    for uuid, expected in asked:
        if sections and sections[0][0] == labels[uuid]:
            if not _section_matches(sections.pop(0)[1], expected):
                differs(f"{labels[uuid]!r} is not what was answered")
        elif expected is not None:
            differs(f"{labels[uuid]!r} is missing or out of order")
    if sections:
        differs(f"unexpected entry {sections[0][0]!r}")
    if len(options) != 1 or not str(options[0].get("text") or "").strip() \
            or str(_option_data(options[0]).get("submit_value")).casefold() != SUBMIT_WORD:
        differs("its only button is not Submit: " + json.dumps(options, ensure_ascii=False))
    return options[0]["text"]


def _chat_to_summary(form_id, plan, files):
    """Answer the chat's questions until it shows a summary that matches the plan."""
    start = call("POST", CHAT_START, {"entry_point": "dynamic_form_agent", "entry_point_id": form_id})
    conversation_id = start.get("conversation_id") if isinstance(start, dict) else None
    if not conversation_id:
        raise SystemExit("Avy started no conversation")
    asked = []
    question = _question([start])
    while not question.get("confirmation_required"):
        field = _asked_field(plan, question, {uuid for uuid, _ in asked})
        if field["paths"]:
            expected = [upload_file(path, files[path]) for path in field["paths"]]
            message = f"[{', '.join(expected)}]"
        else:
            message, expected = _reply_to(field, question)
        asked.append((field["uuid"], expected))
        question = _question(_answer(conversation_id, message))
        print(f"Answered {field['label']!r}", file=sys.stderr)
    submit = _check_summary(question, plan, asked)
    return conversation_id, question["text"], submit


def case_chat(args):
    """File a case through Avy's chat, as the app does."""
    attachments = args.attach
    files = prepare_attachments(attachments)
    form_id = select_form_type(args.type, only=True)
    schema = call("GET", f"/v2/contact-form/type/{form_id}?include_options=true")
    plan = chat_plan(schema, args.description.strip(), args.key,
                     resolve_overrides(schema, _pairs(args.set)), attachments)
    if not (args.to_summary or args.confirm):
        print("DRY RUN - no chat opened, nothing uploaded or sent. --to-summary answers the chat "
              "and stops at its summary; --confirm also sends Submit, which files the case.\n")
        for field in plan:
            uploads = ", ".join(f"<upload of {Path(p).name}>" for p in field["paths"])
            print(f"  {field['label']}: {uploads or field['answer'] or '(skip)'}")
        return

    stopped = "Submit was not sent."
    try:
        conversation_id, summary, submit = _chat_to_summary(form_id, plan, files)
    except ApiError as exc:
        raise ApiError(f"{exc}. {stopped}", exc.body) from None
    except SystemExit as exc:
        raise SystemExit(f"{exc}\n{stopped}") from None
    result = {"form_type_id": form_id, "conversation_id": conversation_id,
              "submitted": False, "summary": summary}
    if not args.confirm:
        emit(result)
        print(f"Stopped at the summary. {stopped}", file=sys.stderr)
        return

    unsure = "Submit was sent once and the case may be filed. Do not run this again; check avy cases."
    print("Sending Submit once", file=sys.stderr)
    try:
        events = _post_message(conversation_id, submit)
    except ApiError as exc:
        raise ApiError(f"{exc}. {unsure}", exc.body) from None
    if not any(isinstance(e, dict) and e.get("conversation_disabled") is True
               for e in (events if isinstance(events, list) else [])):
        emit(events)
        raise SystemExit(f"Avy did not close the conversation. {unsure}")
    emit({**result, "submitted": True, "reply": events})
    print("Filed. Check it with avy cases and avy case ID. Do not run this again.", file=sys.stderr)


def _attach(schema, payload, description, file_field, links):
    """Put links in the file field and, like the app's cases, in the description.

    A case filed with the file field alone showed no attachment afterwards.
    """
    payload["fields"][file_field] = [{"value": link} for link in links]
    text = [f["uuid"] for f in schema["fields"] if (f.get("type") or "").lower() == "textarea"
            and payload["fields"].get(f["uuid"]) == [{"value": description}]]
    if len(text) != 1:
        raise SystemExit("--attach needs one description field to carry the links")
    lines = "\n".join(f"Attachment {n}: {link}" for n, link in enumerate(links, 1))
    payload["fields"][text[0]] = [{"value": f"{description}\n\n{lines}"}]


def _pairs(items):
    for item in items:
        if "=" not in item:
            raise SystemExit(f"--set expects FIELD=VALUE, got {item!r}")
        yield item.split("=", 1)


def write_private_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with temp:
            json.dump(data, temp, indent=2, ensure_ascii=False)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def token_expiry(token):
    try:
        segment = token.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))["exp"]
        return datetime.datetime.fromtimestamp(exp, datetime.timezone.utc).isoformat()
    except (IndexError, KeyError, OSError, OverflowError, TypeError, ValueError):
        return None


def refresh_capabilities():
    data = {
        "captured_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "token_expires_at": token_expiry(get_token()),
    }
    try:
        features = call("GET", "/v1/features")
        data["flags"] = sorted(features.get("flags", []))
        data["config_keys"] = sorted((features.get("config") or {}).keys())
    except (ApiError, AttributeError, TypeError) as exc:
        data["flags_error"] = str(exc) if isinstance(exc, ApiError) else "Unexpected features response"
    try:
        data["form_types"] = [
            {"form_type_id": t.get("form_type_id"), "name": t.get("name")}
            for t in call("GET", "/v2/contact-form/type")
        ]
    except (ApiError, AttributeError, TypeError) as exc:
        data["form_types_error"] = str(exc) if isinstance(exc, ApiError) else "Unexpected form types response"
    write_private_json(CAP_FILE, data)
    return data


def _cached_capabilities():
    try:
        return json.loads(CAP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"No capability map at {CAP_FILE}. Run avy capabilities --refresh.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name, (_, help_text) in READ_COMMANDS.items():
        sub.add_parser(name, help=help_text)
    caps = sub.add_parser("capabilities", help="show locally cached enabled features")
    caps.add_argument("--refresh", action="store_true", help="rebuild from the API")

    form = sub.add_parser("form", help="show a case form schema")
    form.add_argument("--type", type=int, help="form type id (default: first visible)")
    form.add_argument("--options", action="store_true", help="include select options")

    raw = sub.add_parser("raw", help="call any API path")
    raw.add_argument("method")
    raw.add_argument("path")
    raw.add_argument("--body", help="JSON request body")
    raw.add_argument("--confirm", action="store_true", help="send a non-read request")

    create = sub.add_parser("case-create", help="report an issue through the form route")
    create.add_argument("description")
    create.add_argument("--type", type=int, help="form type id")
    create.add_argument("--key", default="Nej", help="answer to key/access questions")
    create.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE",
                        help="choose a field value; FIELD is a UUID, source or label (repeatable)")
    create.add_argument("--attach", action="append", default=[], metavar="PATH",
                        help="attach a file (repeatable)")
    create.add_argument("--confirm", action="store_true", help="actually submit")

    chat = sub.add_parser("case-chat", help="report an issue through the app's chat (preferred)")
    chat.add_argument("description")
    chat.add_argument("--type", type=int, help="form type id")
    chat.add_argument("--key", default="Nej", help="answer to key/access questions")
    chat.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE",
                      help="choose a field value; FIELD is a UUID, source or label (repeatable)")
    chat.add_argument("--attach", action="append", default=[], metavar="PATH",
                      help="attach a file (repeatable)")
    send = chat.add_mutually_exclusive_group()
    send.add_argument("--to-summary", action="store_true",
                      help="answer the chat and stop at its summary, without filing")
    send.add_argument("--confirm", action="store_true", help="also send Submit, filing the case")

    options = sub.add_parser("case-options", help="list the options that fit your choices")
    options.add_argument("--type", type=int, help="form type id")
    options.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE")
    options.add_argument("--search", help="filter option labels")

    case = sub.add_parser("case", help="show one case")
    case.add_argument("id", help="external_form_id from avy cases")
    case.add_argument("--type", type=int, help="form type id")
    case.add_argument("--internal", action="store_true", help="id is a non-zero form_id")

    switch = sub.add_parser("lease-switch", help="act for another tenancy")
    switch.add_argument("lease", help="lease_contract_id, or property type if unique")
    switch.add_argument("--confirm", action="store_true", help="replace the stored session")

    upload = sub.add_parser("upload", help="upload an attachment")
    upload.add_argument("path")
    upload.add_argument("--confirm", action="store_true", help="actually upload")

    mail = sub.add_parser("email-login", help="log in with a mailed code")
    mail.add_argument("email")
    mail.add_argument("--code", help="the mailed code")
    mail.add_argument("--confirm", action="store_true", help="send the request")

    args = parser.parse_args()

    try:
        _run(args)
    except ApiError as exc:
        if exc.body is not None:
            emit(exc.body)
        raise SystemExit(str(exc)) from None
    except OSError as exc:
        raise SystemExit(str(exc)) from None


def _run(args):
    if args.cmd in READ_COMMANDS:
        emit(call("GET", READ_COMMANDS[args.cmd][0]))
    elif args.cmd == "capabilities":
        emit(refresh_capabilities() if args.refresh else _cached_capabilities())
    elif args.cmd == "form":
        suffix = "?include_options=true" if args.options else ""
        emit(call("GET", f"/v2/contact-form/type/{select_form_type(args.type)}{suffix}"))
    elif args.cmd == "raw":
        method = args.method.upper()
        try:
            body = json.loads(args.body) if args.body is not None else None
        except ValueError as exc:
            raise SystemExit(f"Invalid JSON for --body: {exc}") from None
        if args.path.split("?")[0].rstrip("/") == SWITCH_PATH:
            raise SystemExit("Use avy lease-switch: this call revokes the stored token")
        if method not in {"GET", "HEAD", "OPTIONS"} and not args.confirm:
            print("DRY RUN - nothing sent. Re-run with --confirm to send the request.", file=sys.stderr)
        else:
            emit(call(method, args.path, body))
    elif args.cmd == "case-create":
        create_case(args)
    elif args.cmd == "case-chat":
        case_chat(args)
    elif args.cmd == "case-options":
        form_id = select_form_type(args.type)
        schema = call("GET", f"/v2/contact-form/type/{form_id}?include_options=true")
        emit(field_options(schema, resolve_overrides(schema, _pairs(args.set)), args.search))
    elif args.cmd == "case":
        if args.internal:
            path = f"/v2/contact-form/{urllib.parse.quote(args.id, safe='')}"
        else:
            # Avy answers 500 when the ':' in an external id is percent-encoded.
            path = (f"/v2/contact-form/type/{select_form_type(args.type)}/external/"
                    f"{urllib.parse.quote(args.id, safe=':')}")
        emit(call("GET", path))
    elif args.cmd == "lease-switch":
        switch_lease(args.lease, args.confirm)
    elif args.cmd == "upload":
        files = prepare_attachments([args.path])
        if args.confirm:
            emit({"file_url": upload_file(args.path, files[args.path])})
        else:
            print("DRY RUN - nothing uploaded. Anyone with the resulting link can read the file.",
                  file=sys.stderr)
    elif args.cmd == "email-login":
        email_login(args.email, args.code, args.confirm)


if __name__ == "__main__":
    main()
