"""Local-only reverse link for one pinned llama.cpp server, no general URL relay.

In the pod, the frontend receives authenticated non-streaming votes. The backend
is reachable only over kubectl port-forward. The Windows runner initiates every
connection and never binds a socket. An unanswered vote expires without replay.
"""
from contextlib import closing
from dataclasses import dataclass, field
import hmac
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import sys
from threading import Condition, Event, Thread
from time import monotonic


LOOPBACK = "127.0.0.1"
FORWARD = 18378
MODEL = 18376
CHAT = "/v1/chat/completions"
MAX_BYTES = 65536
POLL_S = 1.0
TIMEOUT_S = 108


def worker_key(master_hex: str) -> str:
    if not re.fullmatch("[0-9a-f]{64}", master_hex):
        raise ValueError("expected a 32-byte model link token")
    return hmac.digest(bytes.fromhex(master_hex), b"fieldtrace/cloud38/worker", "sha256").hex()


def valid(body):
    """Text-only OpenAI-compatible votes. No tool or multimodal requests."""
    try:
        d = json.loads(body)
        if type(d) is not dict or not set(d) <= {
            "model", "messages", "temperature", "seed", "max_tokens", "max_completion_tokens",
            "cache_prompt", "response_format", "stream", "n",
        }:
            return False
        limits = [d[k] for k in ("max_tokens", "max_completion_tokens") if k in d]
        return (d["model"] == "fieldtrace-qwen" and d.get("stream", False) is False
                and d.get("n", 1) == 1 and len(limits) == 1
                and type(limits[0]) is int and 1 <= limits[0] <= 128
                and d["response_format"]["type"] == "json_schema"
                and type(d["messages"]) is list and 1 <= len(d["messages"]) <= 4
                and all(type(m) is dict and set(m) == {"role","content"}
                        and m["role"] in ("system","user") and type(m["content"]) is str
                        for m in d["messages"]))
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


@dataclass
class Vote:
    body: bytes
    done: Event = field(default_factory=Event)
    taken: bool = False
    answer: bytes = b""


class Mailbox:
    """Two admitted requests at most. A runner can take a request only once."""
    def __init__(self):
        self.cv = Condition()
        self.jobs = {}
        self.last = float("-inf")

    def submit(self, body):
        with self.cv:
            if len(self.jobs) >= 2:
                return 429, b""
            if not self.online():
                return 503, b""
            token = secrets.token_hex(16)
            job = self.jobs[token] = Vote(body)
            self.cv.notify()
        ok = job.done.wait(TIMEOUT_S)
        with self.cv:
            del self.jobs[token]
        if not ok:
            return 504, b""
        return (200, job.answer) if job.answer else (502, b"")

    def online(self):
        with self.cv:
            return monotonic() - self.last < 5 or any(j.taken for j in self.jobs.values())

    def take(self):
        with self.cv:
            self.last = monotonic()
            self.cv.wait_for(lambda:any(not j.taken for j in self.jobs.values()), POLL_S)
            for key, job in self.jobs.items():
                if not job.taken:
                    job.taken = True
                    return key, job.body
            return None, b""

    def finish(self, token, body):
        with self.cv:
            job = self.jobs.get(token)
            if not job or not job.taken or job.done.is_set():
                return 409
            job.answer = body
            job.done.set()
            return 204


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def send(self, code, data=b"", token=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if token:
            self.send_header("X-FT-Job", token)
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        sent = self.headers.get("Authorization", "")
        return sent.isascii() and hmac.compare_digest(sent, "Bearer " + self.server.key)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, b'{"ok":true}')
        if self.path == "/ready":
            return self.send(200 if self.server.box.online() else 503)
        if self.server.backend and self.path == "/next":
            if not self.authorized():
                return self.send(401)
            token, data = self.server.box.take()
            return self.send(200 if token else 204, data, token)
        self.send(404)

    def do_POST(self):
        if not self.authorized():
            return self.send(401)
        lengths = self.headers.get_all("Content-Length") or []
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not re.fullmatch("[0-9]{1,6}", lengths[0]) or int(lengths[0]) > MAX_BYTES):
            return self.send(413)
        size = int(lengths[0])
        data = self.rfile.read(size)
        if len(data) != size:
            return self.send(400)
        if self.server.backend:
            if not re.fullmatch("/done/[a-f0-9]{32}", self.path):
                return self.send(404)
            return self.send(self.server.box.finish(self.path[6:], data))
        if self.path != CHAT:
            return self.send(404)
        if not valid(data):
            return self.send(400)
        self.send(*self.server.box.submit(data))


class Server(ThreadingHTTPServer):
    def __init__(self, address, box, secret, backend):
        self.key = secret if backend else worker_key(secret)
        self.backend = backend
        self.box = box
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        # Do not include request headers, prompts, output or temporary capabilities.
        print("ft38 link connection closed", file=sys.stderr, flush=True)


def hub():
    key = os.environ["FT38_LINK_KEY"]
    box = Mailbox()
    with Server(("0.0.0.0", MODEL), box, key, False) as front, \
            Server(("0.0.0.0" if os.getenv("FT_BRIDGE")=="compose" else LOOPBACK, 18377), box, key, True) as back:
        Thread(target=back.serve_forever, daemon=True).start()
        front.serve_forever()


def exchange(port, path, data, secret, seconds):
    # No proxy environment or redirects. The worker credential never reaches llama.cpp.
    headers = {"Content-Type":"application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    with closing(HTTPConnection(LOOPBACK, port, timeout=seconds)) as conn:
        conn.request("GET" if data is None else "POST", path, data, headers)
        result = conn.getresponse()
        body = result.read(MAX_BYTES+1)
        if len(body) > MAX_BYTES:
            raise ValueError("oversize model frame")
        return result.status, result.getheader("X-FT-Job"), body


def runner(stop: Event):
    secret = os.environ["FT38_LINK_KEY"]
    worker_key(secret)
    while not stop.is_set():
        try:
            code, token, data = exchange(FORWARD, "/next", None, secret, 6)
            if code == 204:
                continue
            if code != 200 or not re.fullmatch("[0-9a-f]{32}", token or ""):
                stop.wait(.5)
                continue
            answer = b""
            if valid(data):
                try:
                    code, _, result = exchange(MODEL, CHAT, data, None, 100)
                    if code == 200:
                        answer = result
                except (OSError, HTTPException, ValueError):
                    pass
            exchange(FORWARD, "/done/" + token, answer, secret, 6)
        except (OSError, HTTPException, ValueError):
            stop.wait(.25)


if __name__ == "__main__":
    if sys.argv[1:] == ["hub"]:
        hub()
    elif sys.argv[1:] == ["runner"]:
        runner(Event())
    else:
        raise SystemExit("usage: python -m cloud38.model_link hub|runner")
