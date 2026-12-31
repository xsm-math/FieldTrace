"""Exercise the real SDK against a loopback-only OTLP/HTTP capture."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import StatusCode
from durable.otlp import add_processor, destination


class TransportTests(unittest.TestCase):
    def test_endpoint_allowlist(self):
        for origin in ("http://127.0.0.1:4318", "http://[::1]:4318", "http://otel-collector:4318"):
            self.assertEqual(destination(origin + "/v1/traces")[1], 4318)
        for origin in ("https://127.0.0.1:4318", "http://127.0.0.1:0", "http://127.0.0.1:65536",
                       "http://otel-collector:80", "http://other:4318", "http://localhost",
                       "http://127.0.0.1:80?to=", "http://user@127.0.0.1:80",
                       "http://127.0.0.1:80/path", "http://127.0.0.1:80#"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                destination(origin + "/v1/traces")

    def test_sdk_delivery_excludes_unregistered_fields(self):
        captured = []

        class Sink(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                captured.append((self.path, self.headers["Content-Type"], data))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

        with HTTPServer(("127.0.0.1", 0), Sink) as http:
            thread = Thread(target=http.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            thread.start()
            try:
                provider = TracerProvider(resource=Resource({"host.name": "private-host"}),
                                          shutdown_on_exit=False)
                add_processor(provider, f"http://127.0.0.1:{http.server_port}/v1/traces")
                try:
                    tracer = provider.get_tracer("test")
                    with tracer.start_as_current_span("graph.execute") as parent:
                        with tracer.start_as_current_span("model.predict") as child:
                            child.set_attributes(dict(task_id="a", tokens=23, prompt="private-text"))
                            child.set_status(StatusCode.OK)
                    self.assertTrue(provider.force_flush(timeout_millis=3500))
                finally:
                    provider.shutdown()
            finally:
                http.shutdown()
                thread.join(timeout=2)
        received = {}
        for path, content_type, body in captured:
            self.assertEqual(path, "/v1/traces")
            self.assertEqual(content_type, "application/json")
            self.assertNotIn(b"private-", body)
            for entry in json.loads(body)["resourceSpans"]:
                for group in entry["scopeSpans"]:
                    received.update({s["name"]: s for s in group["spans"]})
        model = received["model.predict"]
        self.assertEqual(model["traceId"], f"{parent.get_span_context().trace_id:032x}")
        self.assertEqual(model["parentSpanId"], received["graph.execute"]["spanId"])
        self.assertEqual(model["status"]["code"], 1)
        self.assertIn({"key": "tokens", "value": {"intValue": "23"}}, model["attributes"])
