"""mitmproxy addon that records the *shape* of Avy API traffic.

Values are redacted in memory, so tokens and personal data never reach disk.
Repeated values share a number (``<uuid#3>``), which keeps the links between an
upload response and the request that references it. Type a test text containing
the marker ``AVYMAP`` in the app to have that text recorded verbatim.
"""
import json
import os
import re
import time
from urllib.parse import parse_qsl, unquote, urlsplit

MARKER = "AVYMAP"
HOSTS = re.compile(r"(^|\.)(avy\.(se|io|link)|storage\.googleapis\.com)$", re.I)
# Values under these keys are schema vocabulary, not personal data.
SAFE_KEYS = {"type", "source", "signing_mode", "content_type", "mime_type",
             "message_type", "entry_point", "event"}
SAFE_HEADERS = {"accept", "content-type", "user-agent"}
ENUM = re.compile(r"[A-Za-z][A-Za-z0-9_\-/+.]{0,39}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
DATE = re.compile(r"\d{4}-\d\d-\d\d([T ][\d:.+\-Z]+)?")
SUBMIT = re.compile(r"/v[12]/contact-form/?(\?|$)")
# Route words: lowercase letters with separators, or a short version marker.
WORD = re.compile(r"[A-Za-z_\-]{1,40}|v\d")


class Redactor:
    def __init__(self):
        self._seen = {}
        self._originals = {}

    def tag(self, kind, value):
        number = self._seen.setdefault(str(value), len(self._seen) + 1)
        label = f"<{kind}#{number}>"
        self._originals[label] = str(value)
        return label

    def text(self, value):
        if MARKER in value or value == "":
            return value
        if JWT.fullmatch(value):
            return "<jwt>"
        if UUID.fullmatch(value):
            return self.tag("uuid", value)
        if DATE.fullmatch(value):
            return "<date>"
        if value.startswith(("http://", "https://")):
            return self.url(value)
        if value.isdigit():
            return self.tag(f"digits:{len(value)}", value)
        return self.tag(f"str:{len(value)}", value)

    def segment(self, value):
        plain = unquote(value)
        if plain == "" or WORD.fullmatch(plain) or (plain.isdigit() and len(plain) < 8):
            return value
        return self.text(plain)

    def url(self, value):
        parts = urlsplit(value)
        path = "/".join(self.segment(s) for s in parts.path.split("/"))
        query = "&".join(f"{k}={self.query_value(v)}"
                         for k, v in parse_qsl(parts.query, keep_blank_values=True))
        prefix = f"{parts.scheme}://{parts.hostname}" if parts.hostname else ""
        return prefix + path + (f"?{query}" if query else "")

    def query_value(self, value):
        if value in ("true", "false") or (value.isdigit() and len(value) < 5):
            return value
        return self.text(value)

    def value(self, data, key=None):
        if isinstance(data, dict):
            return {(k if ENUM.fullmatch(k) and not UUID.fullmatch(k) else self.text(k)):
                    self.value(v, k) for k, v in data.items()}
        if isinstance(data, list):
            return [self.value(v, key) for v in data]
        if data is None or isinstance(data, bool):
            return data
        if isinstance(data, int):
            return data if abs(data) < 10_000_000 else self.tag("int", data)
        if isinstance(data, float):
            return "<float>"
        if key in SAFE_KEYS and ENUM.fullmatch(data):
            return data
        return self.text(data)

    def body(self, content, content_type):
        if not content:
            return None
        kind = content_type.split(";")[0].strip().lower()
        if kind == "application/x-www-form-urlencoded":
            return {k: self.text(v) for k, v in
                    parse_qsl(content.decode(errors="replace"), keep_blank_values=True)}
        if kind.startswith("multipart/"):
            return self.multipart(content, content_type)
        try:
            return self.value(json.loads(content))
        except ValueError:
            return self.stream(content) or {"opaque": kind or "unknown", "bytes": len(content)}

    def stream(self, content):
        """Redact server-sent events or newline-delimited JSON, line by line."""
        events, parsed = [], False
        for line in content.decode(errors="replace").splitlines():
            field, colon, rest = line.partition(":")
            if colon and field == "event":
                events.append(self.value(rest.strip(), "event"))
                continue
            data = rest.strip() if colon and field == "data" else line.strip()
            if not data:
                continue
            try:
                value = json.loads(data)
                parsed = parsed or isinstance(value, dict)
                events.append(self.value(value))
            except ValueError:
                events.append(self.text(data))
        return {"stream": events} if parsed else None

    def multipart(self, content, content_type):
        match = re.search(r'boundary="?([^";]+)', content_type)
        if not match:
            return {"opaque": "multipart", "bytes": len(content)}
        parts = []
        for chunk in content.split(b"--" + match.group(1).encode()):
            head, found, data = chunk.partition(b"\r\n\r\n")
            if not found:
                continue
            head = head.decode(errors="replace")
            data = data[:-2] if data.endswith(b"\r\n") else data
            name = re.search(r'\bname="([^"]*)"', head)
            filename = re.search(r'\bfilename="([^"]*)"', head)
            mime = re.search(r"(?im)^content-type:\s*(\S+)", head)
            part = {"name": name.group(1) if name else None,
                    "content_type": mime.group(1) if mime else None, "bytes": len(data)}
            if filename:
                part["filename_ext"] = os.path.splitext(filename.group(1))[1]
            else:
                part["value"] = self.text(data.decode(errors="replace"))
            parts.append(part)
        return {"multipart": parts}

    def error(self, body):
        """Keep API validation messages, which name the required fields."""
        if not isinstance(body, dict):
            return body
        for key in ("error", "field", "status", "message"):
            if isinstance(body.get(key), str):
                original = self._originals.get(body[key])
                if original is not None:
                    body[key] = re.sub(r"\S+@\S+|\d{3,}(%3A\d+|:\d+)?", "#", original)
        return body

    def headers(self, headers):
        return {k.lower(): (v if k.lower() in SAFE_HEADERS else "<redacted>")
                for k, v in headers.items()}


class Recorder:
    def __init__(self):
        self.redactor = Redactor()
        self.path = os.environ.get("AVY_CAPTURE_FILE")
        self.other_hosts = set()

    def write(self, record):
        if not self.path:
            return
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as out:
            out.write(json.dumps(record, ensure_ascii=False) + "\n")

    def tls_clienthello(self, data):
        host = data.client_hello.sni
        if host and HOSTS.search(host):
            return
        # Other apps' traffic is passed through undecrypted.
        data.ignore_connection = True
        if host and host not in self.other_hosts:
            self.other_hosts.add(host)
            self.write({"passthrough_host": host})

    def response(self, flow):
        request, response = flow.request, flow.response
        host = request.pretty_host
        if not HOSTS.search(host):
            return
        r = self.redactor
        answer = r.body(response.content, response.headers.get("content-type", ""))
        if response.status_code >= 400:
            answer = r.error(answer)
        self.write({
            "time": time.strftime("%H:%M:%S"),
            "method": request.method,
            "url": r.url(f"https://{host}{request.path}"),
            "request_headers": r.headers(request.headers),
            "request_body": r.body(request.content, request.headers.get("content-type", "")),
            "status": response.status_code,
            "response_type": response.headers.get("content-type"),
            "response_body": answer,
        })


def is_submit(method, host, path, body=b""):
    """True for a request that files a case: the form route or the chat's Submit."""
    if method != "POST" or not HOSTS.search(host):
        return False
    if SUBMIT.search(path):
        return True
    if "/chatbot/message" not in path:
        return False
    try:
        # The summary's button reads "Submit" and carries submit_value "submit".
        return json.loads(body).get("message").strip().casefold() == "submit"
    except (ValueError, AttributeError):
        return False


class SubmitGuard:
    """Answer case submissions locally unless AVY_ALLOW_SUBMIT=1."""

    def request(self, flow):
        request = flow.request
        if os.environ.get("AVY_ALLOW_SUBMIT") == "1":
            return
        if is_submit(request.method, request.pretty_host, request.path, request.content):
            from mitmproxy import http
            flow.response = http.Response.make(
                503, b'{"status": "blocked by capture"}', {"Content-Type": "application/json"})


addons = [SubmitGuard(), Recorder()]
